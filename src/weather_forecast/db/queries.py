"""Database query functions for the weather forecast trading bot (sync).

All functions accept plain dictionaries and use parameterized SQL to
prevent injection. Connections are obtained via
:func:`weather_forecast.db.connection.get_connection` and should be
managed by the caller with a context manager.

Schema (T-059)
==============
The persisted state consists of:

- ``runs`` — one row per pipeline execution
- ``forecasts`` — raw and ensemble forecasts fetched per run
- ``markets`` — Polymarket weather markets discovered via Gamma
- ``bias_factors`` — per-city, per-model calibration offsets
- ``positions`` — the risk-management unit (one or more legs)
- ``position_legs`` — per-token atomic exposure

There is no ``trades`` table — orders are transient events handled
in memory by the trading service. The order result feeds a single
insert into ``positions`` + ``position_legs`` (one leg today, N legs
for future multi-leg strategies).

Cross-driver portability (T-029 audit)
======================================

The query layer is written in a portable dialect that works on both
SQLite (test path) and PostgreSQL (production path). Specifically:

1. **Placeholder style.** SQL uses ``?`` (qmark), translated to ``%s``
   (pyformat) for psycopg via the internal :func:`_execute` helper.
   psycopg also treats a literal ``%`` as its placeholder prefix when
   params are passed, so a ``%`` inside a string literal is escaped
   to ``%%`` first.
2. **Auto-increment id.** ``INSERT ... RETURNING id`` is supported by
   both SQLite 3.35+ (Python 3.12 ships 3.40+) and PostgreSQL 16.
3. **Other constructs.** No use of ``executescript``, ``PRAGMA``, or
   sqlite-only types in the query layer. ``CURRENT_TIMESTAMP`` is
   standard SQL and resolves in both backends.
"""

from __future__ import annotations

import json
import sqlite3
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from weather_forecast.models.market import Market

from weather_forecast.db._sql_translation import translate_sql
from weather_forecast.db.connection import get_connection

if TYPE_CHECKING:
    import psycopg


# ---------------------------------------------------------------------------
# Internal helper
# ---------------------------------------------------------------------------


def _execute(
    conn: sqlite3.Connection | psycopg.Connection[Any],
    sql: str,
    params: Any = None,
) -> sqlite3.Cursor | psycopg.Cursor[Any]:
    """Execute *sql* with *params* on either sqlite3 or psycopg."""
    if isinstance(conn, sqlite3.Connection):
        if params is None:
            return conn.execute(sql)
        return conn.execute(sql, params)
    # psycopg (pyformat). Translation is shared with the async path.
    pg_sql = translate_sql(sql, params_provided=params is not None)
    if params is None:
        return conn.execute(pg_sql)
    return conn.execute(pg_sql, params)


# ---------------------------------------------------------------------------
# Runs
# ---------------------------------------------------------------------------


def insert_run(run: dict[str, Any]) -> str:
    """Insert a new pipeline run and return its *run_id*.

    Args:
        run: Dictionary with at minimum an ``"id"`` key (UUID string).
            Optional keys: ``"started_at"``, ``"status"``,
            ``"error_message"``.

    Returns:
        The run ID (taken from ``run["id"]``).
    """
    run_id: str = run["id"]
    started_at = run.get("started_at")
    status = run.get("status", "running")
    error_message = run.get("error_message")

    with get_connection() as conn:
        if started_at is not None:
            _execute(
                conn,
                """
                INSERT INTO runs (id, started_at, status, error_message)
                VALUES (?, ?, ?, ?)
                """,
                (run_id, started_at, status, error_message),
            )
        else:
            _execute(
                conn,
                """
                INSERT INTO runs (id, status, error_message)
                VALUES (?, ?, ?)
                """,
                (run_id, status, error_message),
            )

    return run_id


def update_run_status(
    run_id: str,
    status: str,
    error: str | None = None,
) -> None:
    """Update the status of a pipeline run.

    When *status* is ``"completed"`` or ``"failed"`` the
    ``completed_at`` column is set to the current timestamp.
    """
    set_completed = status in ("completed", "failed")

    with get_connection() as conn:
        if set_completed:
            _execute(
                conn,
                """
                UPDATE runs
                SET status = ?, error_message = ?, completed_at = CURRENT_TIMESTAMP
                WHERE id = ?
                """,
                (status, error, run_id),
            )
        else:
            _execute(
                conn,
                """
                UPDATE runs
                SET status = ?, error_message = ?
                WHERE id = ?
                """,
                (status, error, run_id),
            )


# ---------------------------------------------------------------------------
# Forecasts
# ---------------------------------------------------------------------------


def insert_forecast(forecast: dict[str, Any]) -> None:
    """Insert a single forecast record.

    Args:
        forecast: Dictionary with keys:
            ``"run_id"``, ``"city"``, ``"model"``, ``"forecast_date"``,
            ``"temperature"``.  Optional: ``"created_at"``.
    """
    created_at = forecast.get("created_at")
    with get_connection() as conn:
        if created_at is not None:
            _execute(
                conn,
                """
                INSERT INTO forecasts (run_id, city, model, forecast_date, temperature, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    forecast["run_id"],
                    forecast["city"],
                    forecast["model"],
                    forecast["forecast_date"],
                    forecast["temperature"],
                    created_at,
                ),
            )
        else:
            _execute(
                conn,
                """
                INSERT INTO forecasts (run_id, city, model, forecast_date, temperature)
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    forecast["run_id"],
                    forecast["city"],
                    forecast["model"],
                    forecast["forecast_date"],
                    forecast["temperature"],
                ),
            )


def get_recent_forecasts(city: str, limit: int = 10) -> list[dict[str, Any]]:
    """Return the most recent forecasts for a city."""
    with get_connection() as conn:
        cursor = _execute(
            conn,
            """
            SELECT * FROM forecasts
            WHERE city = ?
            ORDER BY created_at DESC, id DESC
            LIMIT ?
            """,
            (city, limit),
        )
        return [dict(row) for row in cursor.fetchall()]


# ---------------------------------------------------------------------------
# Markets
# ---------------------------------------------------------------------------


def insert_market(market: Market) -> None:
    """Insert a discovered Polymarket market into the ``markets`` table."""
    from weather_forecast.models.market import Market as MarketModel

    if not isinstance(market, MarketModel):
        msg = f"insert_market expected Market, got {type(market).__name__}"
        raise TypeError(msg)

    token_ids_json = json.dumps(market.token_ids, sort_keys=True)

    with get_connection() as conn:
        _execute(
            conn,
            """
            INSERT INTO markets (condition_id, question, city, bucket_temp, token_ids_json)
            VALUES (?, ?, ?, ?, ?)
            """,
            (
                market.condition_id,
                market.question,
                market.city or "",
                market.bucket_temp,
                token_ids_json,
            ),
        )


# ---------------------------------------------------------------------------
# Positions and position legs
# ---------------------------------------------------------------------------


def insert_position(position: dict[str, Any]) -> int:
    """Insert a position row and return its auto-generated id.

    Args:
        position: Dictionary with required key ``"run_id"``. Optional:
            ``"status"`` (default ``"open"``), ``"opened_at"``,
            ``"target_delta"`` (default 0.20),
            ``"stop_loss_delta"`` (default 0.20).

    Returns:
        The auto-incremented integer ID of the new row.
    """
    opened_at = position.get("opened_at")
    target_delta = position.get("target_delta", 0.20)
    stop_loss_delta = position.get("stop_loss_delta", 0.20)
    with get_connection() as conn:
        if opened_at is not None:
            cursor = _execute(
                conn,
                """
                INSERT INTO positions
                    (run_id, status, opened_at, target_delta, stop_loss_delta)
                VALUES (?, ?, ?, ?, ?)
                RETURNING id
                """,
                (
                    position["run_id"],
                    position.get("status", "open"),
                    opened_at,
                    target_delta,
                    stop_loss_delta,
                ),
            )
        else:
            cursor = _execute(
                conn,
                """
                INSERT INTO positions
                    (run_id, status, target_delta, stop_loss_delta)
                VALUES (?, ?, ?, ?)
                RETURNING id
                """,
                (
                    position["run_id"],
                    position.get("status", "open"),
                    target_delta,
                    stop_loss_delta,
                ),
            )
        row = cursor.fetchone()
        assert row is not None
        return int(row["id"])


def insert_position_leg(leg: dict[str, Any]) -> int:
    """Insert a position leg row and return its auto-generated id.

    Args:
        leg: Dictionary with required keys: ``"position_id"``,
            ``"condition_id"``, ``"token_id"``, ``"direction"``,
            ``"entry_price"``, ``"size"``. Optional: ``"current_price"``,
            ``"status"`` (default ``"open"``), ``"opened_at"``,
            ``"fee_rate"`` (Polymarket taker fee rate for the leg),
            ``"fees_paid"`` (cumulative USDC fees on the leg — open leg
            at insert, close leg added at close time),
            ``"order_id"`` (CLOB-assigned order id from the open).

    Returns:
        The auto-incremented integer ID of the new leg row.
    """
    opened_at = leg.get("opened_at")
    current_price = leg.get("current_price")
    fee_rate = leg.get("fee_rate")
    fees_paid = leg.get("fees_paid", 0.0)
    order_id = leg.get("order_id")
    with get_connection() as conn:
        if opened_at is not None:
            cursor = _execute(
                conn,
                """
                INSERT INTO position_legs
                    (position_id, condition_id, token_id, direction,
                     entry_price, current_price, size, status, opened_at,
                     fee_rate, fees_paid, order_id)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                RETURNING id
                """,
                (
                    leg["position_id"],
                    leg["condition_id"],
                    leg["token_id"],
                    leg["direction"],
                    leg["entry_price"],
                    current_price,
                    leg["size"],
                    leg.get("status", "open"),
                    opened_at,
                    fee_rate,
                    fees_paid,
                    order_id,
                ),
            )
        else:
            cursor = _execute(
                conn,
                """
                INSERT INTO position_legs
                    (position_id, condition_id, token_id, direction,
                     entry_price, current_price, size, status,
                     fee_rate, fees_paid, order_id)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                RETURNING id
                """,
                (
                    leg["position_id"],
                    leg["condition_id"],
                    leg["token_id"],
                    leg["direction"],
                    leg["entry_price"],
                    current_price,
                    leg["size"],
                    leg.get("status", "open"),
                    fee_rate,
                    fees_paid,
                    order_id,
                ),
            )
        row = cursor.fetchone()
        assert row is not None
        return int(row["id"])


def get_open_positions() -> list[dict[str, Any]]:
    """Return all positions whose status is ``"open"`` (aggregate rows only).

    Use :func:`get_position_with_legs` to fetch the legs for each
    position. For a list-with-legs view, use the async equivalent
    :func:`weather_forecast.db.queries_async.get_open_positions_with_legs`.
    """
    with get_connection() as conn:
        cursor = _execute(
            conn,
            """
            SELECT * FROM positions
            WHERE status = 'open'
            ORDER BY opened_at DESC, id DESC
            """,
        )
        return [dict(row) for row in cursor.fetchall()]


def get_position_with_legs(position_id: int) -> dict[str, Any] | None:
    """Return a position row with its legs list, or None.

    Returns a dict with two keys: ``"position"`` (the aggregate row)
    and ``"legs"`` (list of leg rows, ordered by id). The legs are
    fetched in a second query (not a JOIN) so each leg is a discrete
    row the caller can iterate over without parsing a JOIN result.

    The position's ``status`` reflects the aggregate: ``"open"`` if
    any leg is open, ``"closed"`` if all legs are closed. Individual
    legs have their own ``status`` for partial-close support.
    """
    with get_connection() as conn:
        pos_cursor = _execute(
            conn,
            "SELECT * FROM positions WHERE id = ?",
            (position_id,),
        )
        pos_row = pos_cursor.fetchone()
        if pos_row is None:
            return None
        position = dict(pos_row)
        legs_cursor = _execute(
            conn,
            """
            SELECT * FROM position_legs
            WHERE position_id = ?
            ORDER BY id ASC
            """,
            (position_id,),
        )
        legs = [dict(r) for r in legs_cursor.fetchall()]
        return {"position": position, "legs": legs}


def close_position_leg(
    leg_id: int,
    exit_price: float,
    additional_fees: float = 0.0,
) -> None:
    """Mark a single position leg as closed.

    Args:
        leg_id: Integer ID of the leg to close.
        exit_price: The fill price for the closing order.
        additional_fees: Close-leg fee (USDC) to add to
            ``position_legs.fees_paid``. Defaults to 0.0.
    """
    with get_connection() as conn:
        if additional_fees > 0:
            _execute(
                conn,
                """
                UPDATE position_legs
                SET status = 'closed', closed_at = CURRENT_TIMESTAMP,
                    exit_price = ?, fees_paid = fees_paid + ?
                WHERE id = ?
                """,
                (exit_price, additional_fees, leg_id),
            )
        else:
            _execute(
                conn,
                """
                UPDATE position_legs
                SET status = 'closed', closed_at = CURRENT_TIMESTAMP, exit_price = ?
                WHERE id = ?
                """,
                (exit_price, leg_id),
            )


def maybe_close_position(conn: sqlite3.Connection, position_id: int) -> None:
    """Mark the position aggregate as closed if all its legs are closed.

    Helper called by the close path after closing one or more legs. The
    position's status is set to ``"closed"`` if every leg row has
    ``status = 'closed'``; otherwise it stays ``"open"``.

    Args:
        conn: An open sqlite3 / psycopg connection (the caller owns
            the transaction; this function only issues a single UPDATE).
        position_id: The position row to potentially close.
    """
    cursor = _execute(
        conn,
        """
        UPDATE positions
        SET status = 'closed', closed_at = COALESCE(closed_at, CURRENT_TIMESTAMP)
        WHERE id = ?
          AND status = 'open'
          AND NOT EXISTS (
              SELECT 1 FROM position_legs
              WHERE position_id = ? AND status != 'closed'
          )
        """,
        (position_id, position_id),
    )
    del cursor  # silence unused warnings on backends that don't expose rowcount


# ---------------------------------------------------------------------------
# Analysis / lookup queries
# ---------------------------------------------------------------------------


def get_open_position_for_market(
    condition_id: str,
    token_id: str,
) -> dict[str, Any] | None:
    """Return the first open leg for a (condition, token) pair, or None.

    Used for idempotency checks before opening a new position — if an
    open leg already exists for this market+token, the open request
    is skipped.

    Args:
        condition_id: The market condition ID.
        token_id: The Polymarket token ID.

    Returns:
        A dict with at least ``"id"`` and ``"position_id"``, or
        ``None``.
    """
    with get_connection() as conn:
        cursor = _execute(
            conn,
            """
            SELECT id, position_id FROM position_legs
            WHERE condition_id = ? AND token_id = ? AND status = 'open'
            LIMIT 1
            """,
            (condition_id, token_id),
        )
        row = cursor.fetchone()
        return dict(row) if row is not None else None
