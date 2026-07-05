"""Async query functions for the weather forecast trading bot.

Parallel to :mod:`weather_forecast.db.queries` (sync) but for use from
async contexts (the aiogram event loop in the operator bot — see T-042,
T-043, and ADR-006).

Scope: only the queries the operator service needs. The sync layer
keeps handling the pipeline path and the unit test suite. The SQL in
this module must move in lockstep with the sync layer's SQL.

Placeholder convention: qmark ``?`` (same as the sync layer). The
shared :func:`weather_forecast.db._sql_translation.translate_sql` is
applied automatically for psycopg; sqlite uses qmark natively.
"""

from __future__ import annotations

from typing import Any

from weather_forecast.db._sql_translation import translate_sql
from weather_forecast.db.sqlite_async_backend import AsyncSqliteConnection

# Type alias for the supported async connection types. We use ``Any`` at
# runtime (avoiding a runtime import of psycopg.AsyncConnection) and let
# mypy see the union under ``from __future__ import annotations``.
AsyncConnection = AsyncSqliteConnection | Any
AsyncCursor = Any


# ---------------------------------------------------------------------------
# Internal helper
# ---------------------------------------------------------------------------


async def _execute_async(
    conn: AsyncConnection,
    sql: str,
    params: Any = None,
) -> AsyncCursor:
    """Execute *sql* on either async backend with shared placeholder translation."""
    if isinstance(conn, AsyncSqliteConnection):
        if params is None:
            return await conn.execute(sql)
        return await conn.execute(sql, params)
    # psycopg.AsyncConnection
    pg_sql = translate_sql(sql, params_provided=params is not None)
    if params is None:
        return await conn.execute(pg_sql)
    return await conn.execute(pg_sql, params)


# ---------------------------------------------------------------------------
# Position aggregates with legs (the operator service's primary view)
# ---------------------------------------------------------------------------


async def get_open_positions_with_legs(
    conn: AsyncConnection,
) -> list[dict[str, Any]]:
    """Return all open positions with their legs (the multi-leg view).

    The result is a list of dicts; each dict has two keys:

    - ``"position"`` — the aggregate ``positions`` row (id, run_id,
      status, opened_at, closed_at, target_delta, stop_loss_delta)
    - ``"legs"`` — list of ``position_legs`` rows for that position,
      ordered by leg id (creation order)

    Only positions with ``status = 'open'`` are returned. The
    position's status reflects the aggregate (open if any leg is
    open, closed if all are closed).

    Used by the operator positions list view and the position monitor.
    """
    cursor = await _execute_async(
        conn,
        """
        SELECT * FROM positions
        WHERE status = 'open'
        ORDER BY opened_at DESC, id DESC
        """,
    )
    pos_rows = await cursor.fetchall()
    out: list[dict[str, Any]] = []
    for pr in pos_rows:
        pos = dict(pr) if not isinstance(pr, dict) else pr
        legs_cursor = await _execute_async(
            conn,
            """
            SELECT * FROM position_legs
            WHERE position_id = ?
            ORDER BY id ASC
            """,
            (pos["id"],),
        )
        leg_rows = await legs_cursor.fetchall()
        legs = [dict(r) if not isinstance(r, dict) else r for r in leg_rows]
        out.append({"position": pos, "legs": legs})
    return out


async def get_closed_positions_with_legs(
    conn: AsyncConnection,
) -> list[dict[str, Any]]:
    """Return all closed positions with their legs (the multi-leg view).

    Mirror of :func:`get_open_positions_with_legs` filtered on
    ``status = 'closed'``. Used by the operator statistics view to
    compute realized P&L; each leg's ``exit_price`` is set on close.
    """
    cursor = await _execute_async(
        conn,
        """
        SELECT * FROM positions
        WHERE status = 'closed'
        ORDER BY closed_at DESC, id DESC
        """,
    )
    pos_rows = await cursor.fetchall()
    out: list[dict[str, Any]] = []
    for pr in pos_rows:
        pos = dict(pr) if not isinstance(pr, dict) else pr
        legs_cursor = await _execute_async(
            conn,
            """
            SELECT * FROM position_legs
            WHERE position_id = ?
            ORDER BY id ASC
            """,
            (pos["id"],),
        )
        leg_rows = await legs_cursor.fetchall()
        legs = [dict(r) if not isinstance(r, dict) else r for r in leg_rows]
        out.append({"position": pos, "legs": legs})
    return out


async def count_open_positions_async(conn: AsyncConnection) -> int:
    """Return the number of positions with status ``"open"``.

    Used by the trading service to enforce ``max_open_positions``.
    """
    cursor = await _execute_async(
        conn,
        "SELECT COUNT(*) AS cnt FROM positions WHERE status = 'open'",
    )
    row = await cursor.fetchone()
    return row["cnt"] if row else 0


async def get_position_with_legs_async(
    conn: AsyncConnection,
    position_id: int,
) -> dict[str, Any] | None:
    """Return a position row with its legs list, or None.

    Returns a dict with two keys: ``"position"`` (the aggregate row)
    and ``"legs"`` (list of leg rows, ordered by id).
    """
    cursor = await _execute_async(
        conn,
        "SELECT * FROM positions WHERE id = ?",
        (position_id,),
    )
    pos_row = await cursor.fetchone()
    if pos_row is None:
        return None
    position = dict(pos_row) if not isinstance(pos_row, dict) else pos_row
    legs_cursor = await _execute_async(
        conn,
        """
        SELECT * FROM position_legs
        WHERE position_id = ?
        ORDER BY id ASC
        """,
        (position_id,),
    )
    leg_rows = await legs_cursor.fetchall()
    legs = [dict(r) if not isinstance(r, dict) else r for r in leg_rows]
    return {"position": position, "legs": legs}


async def get_leg_with_position_async(
    conn: AsyncConnection,
    leg_id: int,
) -> dict[str, Any] | None:
    """Return a leg row with its position aggregate, or None.

    Returns a dict with two keys: ``"leg"`` (the position_legs row)
    and ``"position"`` (the aggregate positions row). The position
    monitor uses this on each tick to look up the aggregate exit
    config (target_delta, stop_loss_delta) for the leg's position.
    """
    cursor = await _execute_async(
        conn,
        "SELECT * FROM position_legs WHERE id = ?",
        (leg_id,),
    )
    leg_row = await cursor.fetchone()
    if leg_row is None:
        return None
    leg = dict(leg_row) if not isinstance(leg_row, dict) else leg_row
    pos_cursor = await _execute_async(
        conn,
        "SELECT * FROM positions WHERE id = ?",
        (leg["position_id"],),
    )
    pos_row = await pos_cursor.fetchone()
    if pos_row is None:
        return None
    position = dict(pos_row) if not isinstance(pos_row, dict) else pos_row
    return {"leg": leg, "position": position}


async def get_open_position_for_market_async(
    conn: AsyncConnection,
    condition_id: str,
    token_id: str,
) -> dict[str, Any] | None:
    """Return the first open leg for a (condition, token) pair, or None.

    Used for idempotency checks before opening a new position — if an
    open leg already exists for this market+token, the open request
    is skipped.
    """
    cursor = await _execute_async(
        conn,
        """
        SELECT id, position_id FROM position_legs
        WHERE condition_id = ? AND token_id = ? AND status = 'open'
        LIMIT 1
        """,
        (condition_id, token_id),
    )
    row = await cursor.fetchone()
    if row is None:
        return None
    if isinstance(row, dict):
        return row
    return dict(row)


async def get_market_question(
    conn: AsyncConnection,
    condition_id: str,
) -> str | None:
    """Return a cached market's question text, or ``None`` if not cached.

    Used by the operator service to label positions; falls back to a
    short ID-only label when the market is not in the cache.
    """
    cursor = await _execute_async(
        conn,
        "SELECT question FROM markets WHERE condition_id = ? LIMIT 1",
        (condition_id,),
    )
    row = await cursor.fetchone()
    if row is None:
        return None
    if isinstance(row, dict):
        q = row.get("question")
        return str(q) if q is not None else None
    return str(row["question"])


async def update_leg_current_price(
    conn: AsyncConnection,
    leg_id: int,
    price: float,
) -> None:
    """Update ``position_legs.current_price`` for the given leg id.

    Used to cache the latest CLOB midpoint on each leg so the operator
    UI shows live-ish data without re-fetching on every render.
    """
    await _execute_async(
        conn,
        "UPDATE position_legs SET current_price = ? WHERE id = ?",
        (price, leg_id),
    )


async def close_leg_async(
    conn: AsyncConnection,
    leg_id: int,
    exit_price: float | None = None,
    additional_fees: float = 0.0,
) -> None:
    """Mark a single position leg as closed (async mirror of the sync helper)."""
    if exit_price is not None and additional_fees > 0:
        await _execute_async(
            conn,
            """
            UPDATE position_legs
            SET status = 'closed', closed_at = CURRENT_TIMESTAMP,
                exit_price = ?, fees_paid = fees_paid + ?
            WHERE id = ?
            """,
            (exit_price, additional_fees, leg_id),
        )
    elif exit_price is not None:
        await _execute_async(
            conn,
            """
            UPDATE position_legs
            SET status = 'closed', closed_at = CURRENT_TIMESTAMP, exit_price = ?
            WHERE id = ?
            """,
            (exit_price, leg_id),
        )
    elif additional_fees > 0:
        await _execute_async(
            conn,
            """
            UPDATE position_legs
            SET status = 'closed', closed_at = CURRENT_TIMESTAMP,
                fees_paid = fees_paid + ?
            WHERE id = ?
            """,
            (additional_fees, leg_id),
        )
    else:
        await _execute_async(
            conn,
            """
            UPDATE position_legs
            SET status = 'closed', closed_at = CURRENT_TIMESTAMP
            WHERE id = ?
            """,
            (leg_id,),
        )


async def maybe_close_position_async(
    conn: AsyncConnection,
    position_id: int,
) -> None:
    """Mark the position aggregate as closed if all its legs are closed.

    Async mirror of :func:`weather_forecast.db.queries.maybe_close_position`.
    """
    await _execute_async(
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


# ---------------------------------------------------------------------------
# Position and leg inserts (the trading service's open path)
# ---------------------------------------------------------------------------


async def insert_position_async(
    conn: AsyncConnection,
    position: dict[str, Any],
) -> int:
    """Insert a position row and return its auto-generated id."""
    opened_at = position.get("opened_at")
    target_delta = position.get("target_delta", 0.20)
    stop_loss_delta = position.get("stop_loss_delta", 0.20)
    if opened_at is not None:
        cursor = await _execute_async(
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
        cursor = await _execute_async(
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
    row = await cursor.fetchone()
    assert row is not None
    return int(row["id"])


async def insert_position_leg_async(
    conn: AsyncConnection,
    leg: dict[str, Any],
) -> int:
    """Insert a position leg row and return its auto-generated id."""
    opened_at = leg.get("opened_at")
    current_price = leg.get("current_price")
    fee_rate = leg.get("fee_rate")
    fees_paid = leg.get("fees_paid", 0.0)
    order_id = leg.get("order_id")
    if opened_at is not None:
        cursor = await _execute_async(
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
        cursor = await _execute_async(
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
    row = await cursor.fetchone()
    assert row is not None
    return int(row["id"])


__all__ = [
    "close_leg_async",
    "count_open_positions_async",
    "get_closed_positions_with_legs",
    "get_leg_with_position_async",
    "get_market_question",
    "get_open_position_for_market_async",
    "get_open_positions_with_legs",
    "get_position_with_legs_async",
    "insert_position_async",
    "insert_position_leg_async",
    "maybe_close_position_async",
    "update_leg_current_price",
]
