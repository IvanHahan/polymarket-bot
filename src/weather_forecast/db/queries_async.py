"""Async query functions for the weather forecast trading bot.

Parallel to :mod:`weather_forecast.db.queries` (sync) but for use from
async contexts (the aiogram event loop in the operator bot — see T-042,
T-043, and ADR-006).

Scope: only the 5 queries the operator service needs. The sync layer
keeps handling the pipeline path and the 410 existing unit tests; per
the dual-dialect policy in ``migrations/README.md``, the SQL in this
module must move in lockstep with the sync layer's SQL whenever a
migration changes the schema.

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
    """Execute *sql* on either async backend with shared placeholder translation.

    Dispatches by concrete type so callers can pass either an
    :class:`AsyncSqliteConnection` or a :class:`psycopg.AsyncConnection`
    without knowing the difference. Cursor type is driver-specific and
    the caller uses ``await cursor.fetchall()`` / ``await
    cursor.fetchone()`` (both backends support this).
    """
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
# Positions (with metadata join)
# ---------------------------------------------------------------------------


async def get_open_positions_with_metadata(
    conn: AsyncConnection,
) -> list[dict[str, Any]]:
    """Return all open positions joined with their trade side and market question.

    Joins ``positions`` → ``trades`` (inner, for the side) and
    ``positions.condition_id`` → ``markets.condition_id`` (left, since
    some positions may be from markets no longer in the cache).

    Returns:
        List of position rows as plain dictionaries with the following
        keys: ``id``, ``trade_id``, ``condition_id``, ``token_id``,
        ``entry_price``, ``current_price``, ``size``, ``opened_at``,
        ``trade_side`` (``"BUY"`` or ``"SELL"``), ``market_question``
        (may be ``None`` if the market is not in the cache).

    Ordering: most recently opened first.
    """
    cursor = await _execute_async(
        conn,
        """
        SELECT
            p.id, p.trade_id, p.condition_id, p.token_id,
            p.entry_price, p.current_price, p.size, p.opened_at,
            t.side AS trade_side,
            m.question AS market_question
        FROM positions p
        JOIN trades t ON p.trade_id = t.id
        LEFT JOIN markets m ON p.condition_id = m.condition_id
        WHERE p.status = 'open'
        ORDER BY p.opened_at DESC, p.id DESC
        """,
    )
    rows = await cursor.fetchall()
    # Cursor rows are dict_row (psycopg) or sqlite3.Row — both support
    # ``row["col"]`` and ``dict(row)`` (via the constructor in the
    # sqlite case we cast; for psycopg dict_row rows are already dicts).
    out: list[dict[str, Any]] = []
    for row in rows:
        if isinstance(row, dict):
            out.append(row)
        else:
            out.append(dict(row))
    return out


async def get_trade_side(
    conn: AsyncConnection,
    trade_id: str,
) -> str | None:
    """Return the trade's ``side`` (``"BUY"`` or ``"SELL"``) or ``None`` if not found.

    Args:
        conn: Open async connection.
        trade_id: UUID of the trade.

    Returns:
        The trade side string, or ``None`` if the trade doesn't exist.
    """
    cursor = await _execute_async(
        conn,
        "SELECT side FROM trades WHERE id = ?",
        (trade_id,),
    )
    row = await cursor.fetchone()
    if row is None:
        return None
    if isinstance(row, dict):
        return str(row.get("side")) if row.get("side") is not None else None
    return str(row["side"])


async def get_market_question(
    conn: AsyncConnection,
    condition_id: str,
) -> str | None:
    """Return a cached market's question text, or ``None`` if not cached.

    Used by the operator service to label positions; falls back to a
    short ID-only label when the market is not in the cache (which is
    the case for positions opened by paper-trading runs that predate
    the T-039 market persistence work).

    Args:
        conn: Open async connection.
        condition_id: Polymarket condition ID.

    Returns:
        The market question, or ``None`` if no market row matches.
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


async def update_position_current_price(
    conn: AsyncConnection,
    position_id: int,
    price: float,
) -> None:
    """Update ``positions.current_price`` for the given position id.

    Used to cache the latest CLOB midpoint on the position so the
    operator UI shows live-ish data without re-fetching on every render.

    Args:
        conn: Open async connection.
        position_id: The position row id.
        price: Latest midpoint price (clamped at the application layer).
    """
    await _execute_async(
        conn,
        "UPDATE positions SET current_price = ? WHERE id = ?",
        (price, position_id),
    )


async def close_position_async(
    conn: AsyncConnection,
    position_id: int,
    current_price: float | None = None,
) -> None:
    """Mark a position as closed (async mirror of the sync ``close_position``).

    Args:
        conn: Open async connection.
        position_id: Integer ID of the position to close.
        current_price: Optional exit price to record.
    """
    if current_price is not None:
        await _execute_async(
            conn,
            """
            UPDATE positions
            SET status = 'closed', closed_at = CURRENT_TIMESTAMP, current_price = ?
            WHERE id = ?
            """,
            (current_price, position_id),
        )
    else:
        await _execute_async(
            conn,
            """
            UPDATE positions
            SET status = 'closed', closed_at = CURRENT_TIMESTAMP
            WHERE id = ?
            """,
            (position_id,),
        )


__all__ = [
    "close_position_async",
    "get_market_question",
    "get_open_positions_with_metadata",
    "get_trade_side",
    "update_position_current_price",
]
