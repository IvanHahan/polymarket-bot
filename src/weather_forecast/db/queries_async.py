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
        ``closed_at`` (always ``None`` for open positions, present for
        parity with the closed-positions query),
        ``trade_side`` (``"BUY"`` or ``"SELL"``), ``market_question``
        (may be ``None`` if the market is not in the cache),
        ``fee_rate`` (the rate that applied at open time; may be
        ``None`` for pre-fee-tracking positions), ``fees_paid``
        (cumulative USDC fees on the position — open leg only for
        still-open positions).

    Ordering: most recently opened first.
    """
    cursor = await _execute_async(
        conn,
        """
        SELECT
            p.id, p.trade_id, p.condition_id, p.token_id,
            p.entry_price, p.current_price, p.size,
            p.opened_at, p.closed_at,
            p.fee_rate, p.fees_paid,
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


async def get_closed_positions_with_metadata(
    conn: AsyncConnection,
) -> list[dict[str, Any]]:
    """Return all closed positions joined with their trade side and market question.

    Mirrors :func:`get_open_positions_with_metadata` but filters on
    ``status = 'closed'``. Used by the operator statistics view to
    compute realized P&L; ``current_price`` on a closed position is the
    recorded exit price (set by :func:`close_position_async`).

    Returns:
        List of position rows as plain dictionaries with the same
        shape as :func:`get_open_positions_with_metadata`. The
        ``closed_at`` field is populated for every row. The
        ``fees_paid`` column is the cumulative fee for the entire
        position (open leg + close leg).

    Ordering: most recently closed first.
    """
    cursor = await _execute_async(
        conn,
        """
        SELECT
            p.id, p.trade_id, p.condition_id, p.token_id,
            p.entry_price, p.current_price, p.size,
            p.opened_at, p.closed_at,
            p.fee_rate, p.fees_paid,
            t.side AS trade_side,
            m.question AS market_question
        FROM positions p
        JOIN trades t ON p.trade_id = t.id
        LEFT JOIN markets m ON p.condition_id = m.condition_id
        WHERE p.status = 'closed'
        ORDER BY p.closed_at DESC, p.id DESC
        """,
    )
    rows = await cursor.fetchall()
    out: list[dict[str, Any]] = []
    for row in rows:
        if isinstance(row, dict):
            out.append(row)
        else:
            out.append(dict(row))
    return out


async def count_open_positions_async(
    conn: AsyncConnection,
) -> int:
    """Return the number of positions with status ``\"open\"``.

    Used by the trading service to enforce ``max_open_positions``.

    Args:
        conn: Open async connection.

    Returns:
        Count of open positions.
    """
    cursor = await _execute_async(
        conn,
        "SELECT COUNT(*) AS cnt FROM positions WHERE status = 'open'",
    )
    row = await cursor.fetchone()
    return row["cnt"] if row else 0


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
    additional_fees: float = 0.0,
) -> None:
    """Mark a position as closed (async mirror of the sync ``close_position``).

    Args:
        conn: Open async connection.
        position_id: Integer ID of the position to close.
        current_price: Optional exit price to record.
        additional_fees: Close-leg fee (USDC) to add to
            ``positions.fees_paid``. Defaults to 0.0; the caller is
            expected to compute the close fee from the exit price +
            the position's ``fee_rate`` and pass it here so the
            cumulative fee on the position is correct.
    """
    if current_price is not None and additional_fees > 0:
        await _execute_async(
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
        await _execute_async(
            conn,
            """
            UPDATE positions
            SET status = 'closed', closed_at = CURRENT_TIMESTAMP, current_price = ?
            WHERE id = ?
            """,
            (current_price, position_id),
        )
    elif additional_fees > 0:
        await _execute_async(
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
        await _execute_async(
            conn,
            """
            UPDATE positions
            SET status = 'closed', closed_at = CURRENT_TIMESTAMP
            WHERE id = ?
            """,
            (position_id,),
        )


# ---------------------------------------------------------------------------
# Trades
# ---------------------------------------------------------------------------


async def insert_trade_async(conn: AsyncConnection, trade: dict[str, Any]) -> str:
    """Insert a trade record and return its *trade_id*.

    Args:
        conn: Open async connection.
        trade: Dictionary with keys:
            ``"id"``, ``"run_id"``, ``"condition_id"``, ``"token_id"``,
            ``"side"``, ``"price"``, ``"size"``.  Optional:
            ``"status"`` (default ``"pending"``), ``"order_id"``,
            ``"created_at"``, ``"fee_rate"`` (the Polymarket taker-fee
            rate that applied at trade time; defaults to ``NULL`` —
            only stored for audit, the actual fee amount is persisted
            on the position row via :func:`insert_position_async`).

    Returns:
        The trade ID (taken from ``trade["id"]``).
    """
    trade_id: str = trade["id"]
    status = trade.get("status", "pending")
    order_id = trade.get("order_id")
    created_at = trade.get("created_at")
    fee_rate = trade.get("fee_rate")

    if created_at is not None:
        await _execute_async(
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
        await _execute_async(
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


async def update_trade_status_async(
    conn: AsyncConnection,
    trade_id: str,
    status: str,
    order_id: str | None = None,
) -> None:
    """Update the status of a trade.

    Args:
        conn: Open async connection.
        trade_id: UUID of the trade to update.
        status: New status.
        order_id: Optional exchange-assigned order ID to record.
    """
    if order_id is not None:
        await _execute_async(
            conn,
            """
            UPDATE trades
            SET status = ?, order_id = ?
            WHERE id = ?
            """,
            (status, order_id, trade_id),
        )
    else:
        await _execute_async(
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


async def insert_position_async(conn: AsyncConnection, position: dict[str, Any]) -> int:
    """Insert a position record and return its auto-generated row ID.

    Uses ``INSERT ... RETURNING id`` so the auto-incremented id is
    portable across SQLite 3.35+ and PostgreSQL 16.

    Args:
        conn: Open async connection.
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
            :func:`close_position_async`).

    Returns:
        The auto-incremented integer ID of the new row.
    """
    opened_at = position.get("opened_at")
    fee_rate = position.get("fee_rate")
    fees_paid = position.get("fees_paid", 0.0)
    if opened_at is not None:
        cursor = await _execute_async(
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
        cursor = await _execute_async(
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
    row = await cursor.fetchone()
    assert row is not None
    return int(row["id"])


async def get_open_position_for_market_async(
    conn: AsyncConnection,
    condition_id: str,
    token_id: str,
) -> dict[str, Any] | None:
    """Return the first open position row for a (condition, token) pair, or None.

    Used for idempotency checks before opening a new position.

    Args:
        conn: Open async connection.
        condition_id: The market condition ID.
        token_id: The Polymarket token ID.

    Returns:
        A dict with at least ``"id"`` and ``"status"``, or ``None``.
    """
    cursor = await _execute_async(
        conn,
        """
        SELECT id, status FROM positions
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


async def get_position_with_trade_async(
    conn: AsyncConnection,
    position_id: int,
) -> dict[str, Any] | None:
    """Return a position row joined with its trade side, or None.

    The result includes the ``trade_side`` column (``"BUY"`` or
    ``"SELL"``) from the related trade, which is needed to determine
    the correct close side. The position's own ``fee_rate`` and
    ``fees_paid`` columns are also returned (the close path uses
    ``fee_rate`` to compute the close-leg fee).

    Args:
        conn: Open async connection.
        position_id: The position row id.

    Returns:
        A dict with keys: ``id``, ``trade_id``, ``condition_id``,
        ``token_id``, ``entry_price``, ``current_price``, ``size``,
        ``status``, ``trade_side``, ``fee_rate``, ``fees_paid``.
        Returns ``None`` if no row matches.
    """
    cursor = await _execute_async(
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
    row = await cursor.fetchone()
    if row is None:
        return None
    if isinstance(row, dict):
        return row
    return dict(row)


__all__ = [
    "close_position_async",
    "count_open_positions_async",
    "get_closed_positions_with_metadata",
    "get_market_question",
    "get_open_position_for_market_async",
    "get_open_positions_with_metadata",
    "get_position_with_trade_async",
    "get_trade_side",
    "insert_position_async",
    "insert_trade_async",
    "update_position_current_price",
    "update_trade_status_async",
]
