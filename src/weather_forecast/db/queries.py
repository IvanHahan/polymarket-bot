"""Database query functions for the weather forecast trading bot.

All functions accept plain dictionaries and use parameterized SQL to
prevent injection.  Connections are obtained via
:func:`weather_forecast.db.connection.get_connection` and should be
managed by the caller with a context manager.

Cross-driver portability (T-029 audit)
=======================================

The query layer is written in a portable dialect that works on both
SQLite (test path) and PostgreSQL (production path).  Specifically:

1. **Placeholder style.**  SQL uses ``?`` (qmark), translated to ``%s``
   (pyformat) for psycopg via the internal :func:`_execute` helper. psycopg
   also treats a literal ``%`` as its placeholder prefix when params are
   passed, so a ``%`` inside a string literal (e.g. ``LIKE 'failed%'``) is
   escaped to ``%%`` first, then ``?`` is translated — order matters so the
   inserted ``%s`` is not itself doubled. Translation is safe because no
   string literal in this module contains a literal ``?`` character.
2. **Auto-increment id.**  The single use of ``cursor.lastrowid``
   (sqlite-only) in :func:`insert_position` is replaced with
   ``INSERT ... RETURNING id``.  ``RETURNING`` is supported by both
   SQLite 3.35+ (Python 3.12 ships 3.40+) and PostgreSQL 16.
3. **Other constructs.**  No use of ``executescript``, ``PRAGMA``, or
   sqlite-only types in the query layer.  ``CURRENT_TIMESTAMP`` is
   standard SQL and resolves in both backends.

PostgreSQL is validated end-to-end in T-036 (compose smoke test).  The
unit suite exercises the sqlite path only by design (per ADR-005
§"Alternatives E": no Postgres testcontainers).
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
    """Execute *sql* with *params* on either sqlite3 or psycopg.

    The placeholder translation lives in
    :func:`weather_forecast.db._sql_translation.translate_sql` so the sync
    and async query layers can share one source of truth.
    """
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

    Example:
        >>> run_id = insert_run({"id": "a1b2c3", "status": "running"})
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

    Args:
        run_id: UUID of the run to update.
        status: New status — one of ``"running"``, ``"completed"``,
            ``"failed"``.
        error: Optional error message (stored when status is ``"failed"``).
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


# ---------------------------------------------------------------------------
# Markets
# ---------------------------------------------------------------------------


def insert_market(market: Market) -> None:
    """Insert a discovered Polymarket market into the ``markets`` table.

    Args:
        market: A populated Market model from the Gamma fetcher.
    """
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


def insert_trade(trade: dict[str, Any]) -> str:
    """Insert a trade record and return its *trade_id*.

    Args:
        trade: Dictionary with keys:
            ``"id"``, ``"run_id"``, ``"condition_id"``, ``"token_id"``,
            ``"side"``, ``"price"``, ``"size"``.  Optional:
            ``"status"`` (default ``"pending"``), ``"order_id"``,
            ``"created_at"``, ``"fee_rate"`` (the Polymarket taker-fee
            rate that applied at trade time; defaults to ``NULL`` —
            only stored for audit, the actual fee amount is persisted
            on the position row via :func:`insert_position`).

    Returns:
        The trade ID (taken from ``trade["id"]``).
    """
    trade_id: str = trade["id"]
    status = trade.get("status", "pending")
    order_id = trade.get("order_id")
    created_at = trade.get("created_at")
    fee_rate = trade.get("fee_rate")

    with get_connection() as conn:
        if created_at is not None:
            _execute(
                conn,
                """
                INSERT INTO trades
                    (id, run_id, condition_id, token_id, side, price, size, status, order_id, created_at, fee_rate)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    trade_id,
                    trade["run_id"],
                    trade["condition_id"],
                    trade["token_id"],
                    trade["side"],
                    trade["price"],
                    trade["size"],
                    status,
                    order_id,
                    created_at,
                    fee_rate,
                ),
            )
        else:
            _execute(
                conn,
                """
                INSERT INTO trades
                    (id, run_id, condition_id, token_id, side, price, size, status, order_id, fee_rate)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    trade_id,
                    trade["run_id"],
                    trade["condition_id"],
                    trade["token_id"],
                    trade["side"],
                    trade["price"],
                    trade["size"],
                    status,
                    order_id,
                    fee_rate,
                ),
            )

    return trade_id


def update_trade_status(
    trade_id: str,
    status: str,
    order_id: str | None = None,
) -> None:
    """Update the status of a trade.

    Args:
        trade_id: UUID of the trade to update.
        status: New status — one of ``"pending"``, ``"submitted"``,
            ``"filled"``, ``"partially_filled"``, ``"cancelled"``,
            ``"failed"``.
        order_id: Optional exchange-assigned order ID to record.
    """
    with get_connection() as conn:
        if order_id is not None:
            _execute(
                conn,
                """
                UPDATE trades
                SET status = ?, order_id = ?
                WHERE id = ?
                """,
                (status, order_id, trade_id),
            )
        else:
            _execute(
                conn,
                """
                UPDATE trades
                SET status = ?
                WHERE id = ?
                """,
                (status, trade_id),
            )


# ---------------------------------------------------------------------------
# Positions
# ---------------------------------------------------------------------------


def insert_position(position: dict[str, Any]) -> int:
    """Insert a position record and return its auto-generated row ID.

    Uses ``INSERT ... RETURNING id`` so the auto-incremented id is
    portable across SQLite 3.35+ and PostgreSQL 16.

    Args:
        position: Dictionary with keys:
            ``"trade_id"``, ``"condition_id"``, ``"token_id"``,
            ``"entry_price"``, ``"size"``.  Optional:
            ``"current_price"``, ``"status"`` (default ``"open"``),
            ``"opened_at"``, ``"fee_rate"`` (Polymarket taker fee rate
            that applied at open time, denormalized from the trade so
            the close path can compute the close-leg fee without
            re-joining the trade row), ``"fees_paid"`` (cumulative
            USDC fees on the position — typically the open-leg fee at
            insert time, with the close-leg fee added later by
            :func:`close_position`).

    Returns:
        The auto-incremented integer ID of the new row.
    """
    opened_at = position.get("opened_at")
    fee_rate = position.get("fee_rate")
    fees_paid = position.get("fees_paid", 0.0)
    with get_connection() as conn:
        if opened_at is not None:
            cursor = _execute(
                conn,
                """
                INSERT INTO positions
                    (trade_id, condition_id, token_id, entry_price, current_price, size, status, opened_at, fee_rate, fees_paid)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                RETURNING id
                """,
                (
                    position["trade_id"],
                    position["condition_id"],
                    position["token_id"],
                    position["entry_price"],
                    position.get("current_price"),
                    position["size"],
                    position.get("status", "open"),
                    opened_at,
                    fee_rate,
                    fees_paid,
                ),
            )
        else:
            cursor = _execute(
                conn,
                """
                INSERT INTO positions
                    (trade_id, condition_id, token_id, entry_price, current_price, size, status, fee_rate, fees_paid)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                RETURNING id
                """,
                (
                    position["trade_id"],
                    position["condition_id"],
                    position["token_id"],
                    position["entry_price"],
                    position.get("current_price"),
                    position["size"],
                    position.get("status", "open"),
                    fee_rate,
                    fees_paid,
                ),
            )
        row = cursor.fetchone()
        assert row is not None
        return int(row["id"])


def get_open_positions() -> list[dict[str, Any]]:
    """Return all positions whose status is ``"open"``.

    Returns:
        List of position rows as plain dictionaries.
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


def close_position(
    position_id: int,
    current_price: float | None = None,
    additional_fees: float = 0.0,
) -> None:
    """Mark a position as closed.

    Args:
        position_id: Integer ID of the position to close.
        current_price: Optional exit price to record.
        additional_fees: Close-leg fee (USDC) to add to
            ``positions.fees_paid``. Defaults to 0.0 (no fee recorded,
            e.g. for the no-price close branch in the operator
            service). The caller is expected to compute the close
            fee from the exit price + position's ``fee_rate`` and
            pass it here so the cumulative fee on the position is
            correct.
    """
    with get_connection() as conn:
        if current_price is not None and additional_fees > 0:
            _execute(
                conn,
                """
                UPDATE positions
                SET status = 'closed', closed_at = CURRENT_TIMESTAMP,
                    current_price = ?, fees_paid = fees_paid + ?
                WHERE id = ?
                """,
                (current_price, additional_fees, position_id),
            )
        elif current_price is not None:
            _execute(
                conn,
                """
                UPDATE positions
                SET status = 'closed', closed_at = CURRENT_TIMESTAMP, current_price = ?
                WHERE id = ?
                """,
                (current_price, position_id),
            )
        elif additional_fees > 0:
            _execute(
                conn,
                """
                UPDATE positions
                SET status = 'closed', closed_at = CURRENT_TIMESTAMP,
                    fees_paid = fees_paid + ?
                WHERE id = ?
                """,
                (additional_fees, position_id),
            )
        else:
            _execute(
                conn,
                """
                UPDATE positions
                SET status = 'closed', closed_at = CURRENT_TIMESTAMP
                WHERE id = ?
                """,
                (position_id,),
            )


# ---------------------------------------------------------------------------
# Analysis / lookup queries
# ---------------------------------------------------------------------------


def get_open_position_for_market(
    condition_id: str,
    token_id: str,
) -> dict[str, Any] | None:
    """Return the first open position row for a (condition, token) pair, or None.

    Used for idempotency checks before opening a new position — if an
    open position already exists for this market+token, the open request
    is skipped.

    Args:
        condition_id: The market condition ID.
        token_id: The Polymarket token ID.

    Returns:
        A dict with at least ``"id"`` and ``"status"``, or ``None``.
    """
    with get_connection() as conn:
        cursor = _execute(
            conn,
            """
            SELECT id, status FROM positions
            WHERE condition_id = ? AND token_id = ? AND status = 'open'
            LIMIT 1
            """,
            (condition_id, token_id),
        )
        row = cursor.fetchone()
        return dict(row) if row is not None else None


def get_position_with_trade(position_id: int) -> dict[str, Any] | None:
    """Return a position row joined with its trade side, or None.

    The result includes the ``trade_side`` column (``"BUY"`` or
    ``"SELL"``) from the related trade, which is needed to determine
    the correct close side. The position's own ``fee_rate`` and
    ``fees_paid`` columns are also returned (the close path uses
    ``fee_rate`` to compute the close-leg fee).

    Args:
        position_id: The integer position row id.

    Returns:
        A dict with keys: ``id``, ``trade_id``, ``condition_id``,
        ``token_id``, ``entry_price``, ``current_price``, ``size``,
        ``status``, ``trade_side``, ``fee_rate``, ``fees_paid``.
        Returns ``None`` if no row matches.
    """
    with get_connection() as conn:
        cursor = _execute(
            conn,
            """
            SELECT p.id, p.trade_id, p.condition_id, p.token_id,
                   p.entry_price, p.current_price, p.size, p.status,
                   p.fee_rate, p.fees_paid,
                   t.side AS trade_side
            FROM positions p
            JOIN trades t ON p.trade_id = t.id
            WHERE p.id = ?
            """,
            (position_id,),
        )
        row = cursor.fetchone()
        return dict(row) if row is not None else None


def get_trades_by_run(run_id: str) -> list[dict[str, Any]]:
    """Return all trades associated with a given pipeline run.

    Args:
        run_id: UUID of the pipeline run.

    Returns:
        List of trade rows as plain dictionaries, ordered by creation
        time descending.
    """
    with get_connection() as conn:
        cursor = _execute(
            conn,
            """
            SELECT * FROM trades
            WHERE run_id = ?
            ORDER BY created_at DESC, id DESC
            """,
            (run_id,),
        )
        return [dict(row) for row in cursor.fetchall()]


def get_recent_forecasts(city: str, limit: int = 10) -> list[dict[str, Any]]:
    """Return the most recent forecasts for a city.

    Args:
        city: City name (case-sensitive, as stored in the database).
        limit: Maximum number of rows to return (default 10).

    Returns:
        List of forecast rows as plain dictionaries, ordered by creation
        time descending.
    """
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
