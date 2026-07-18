"""CRUD operations for positions and their position legs.

Wraps an async connection and exposes typed,
:class:`~weather_forecast.models.position.Position`-returning methods in
place of the raw-dict functions that preceded it.

Usage::

    conn = await get_async_connection()
    crud = PositionCrud(conn)
    positions = await crud.get_open_positions()
    await conn.close()
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel

from weather_forecast.db._sql_translation import translate_sql
from weather_forecast.db.sqlite_async_backend import AsyncSqliteConnection
from weather_forecast.models.position import CloseReason, Position, PositionLeg

# Type alias – shared with queries_async
AsyncConnection = AsyncSqliteConnection | Any
AsyncCursor = Any

LegDirection = Literal["YES", "NO"]


class LegCreate(BaseModel):
    """Typed input for creating a single position leg.

    Carries everything needed to INSERT a ``position_legs`` row
    *except* ``id`` (auto-generated) and ``position_id`` (set by
    :meth:`PositionCrud.create` internally).
    """

    condition_id: str
    token_id: str
    direction: LegDirection
    entry_price: float
    cost_usdc: float
    shares: float
    current_price: float | None = None
    fee_rate: float | None = None
    fees_paid: float = 0.0
    order_id: str | None = None
    opened_at: str | None = None
    market_question: str | None = None


class PositionCrud:
    """Typed CRUD for the ``positions`` / ``position_legs`` tables.

    Every public method that reads data returns :class:`Position` or
    :class:`PositionLeg` model instances — never raw dictionaries.
    """

    __slots__ = ("_conn",)

    def __init__(self, conn: AsyncConnection) -> None:
        self._conn = conn

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    async def _execute(self, sql: str, params: Any = None) -> AsyncCursor:
        """Execute *sql* with placeholder translation on either backend."""
        if isinstance(self._conn, AsyncSqliteConnection):
            if params is None:
                return await self._conn.execute(sql)
            return await self._conn.execute(sql, params)
        pg_sql = translate_sql(sql, params_provided=params is not None)
        if params is None:
            return await self._conn.execute(pg_sql)
        return await self._conn.execute(pg_sql, params)

    async def _build_position(self, pos_row: dict[str, Any]) -> Position:
        """Fetch legs for *pos_row* and return a :class:`Position`."""
        cursor = await self._execute(
            "SELECT * FROM position_legs WHERE position_id = ? ORDER BY id ASC",
            (pos_row["id"],),
        )
        leg_rows = await cursor.fetchall()
        legs = [dict(r) if not isinstance(r, dict) else r for r in leg_rows]
        return Position.from_db_rows(pos_row, legs)

    async def _insert_leg(self, position_id: int, leg: LegCreate) -> int:
        """Insert one position leg row and return its auto-generated id."""
        opened_at = leg.opened_at
        market_question = leg.market_question
        if opened_at is not None:
            if market_question is not None:
                cursor = await self._execute(
                    """
                    INSERT INTO position_legs
                        (position_id, condition_id, token_id, direction,
                         entry_price, current_price, cost_usdc, shares, status, opened_at,
                         fee_rate, fees_paid, order_id, market_question)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    RETURNING id
                    """,
                    (
                        position_id,
                        leg.condition_id,
                        leg.token_id,
                        leg.direction,
                        leg.entry_price,
                        leg.current_price,
                        leg.cost_usdc,
                        leg.shares,
                        "open",
                        opened_at,
                        leg.fee_rate,
                        leg.fees_paid,
                        leg.order_id,
                        market_question,
                    ),
                )
            else:
                cursor = await self._execute(
                    """
                    INSERT INTO position_legs
                        (position_id, condition_id, token_id, direction,
                         entry_price, current_price, cost_usdc, shares, status, opened_at,
                         fee_rate, fees_paid, order_id)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    RETURNING id
                    """,
                    (
                        position_id,
                        leg.condition_id,
                        leg.token_id,
                        leg.direction,
                        leg.entry_price,
                        leg.current_price,
                        leg.cost_usdc,
                        leg.shares,
                        "open",
                        opened_at,
                        leg.fee_rate,
                        leg.fees_paid,
                        leg.order_id,
                    ),
                )
        else:
            if market_question is not None:
                cursor = await self._execute(
                    """
                    INSERT INTO position_legs
                        (position_id, condition_id, token_id, direction,
                         entry_price, current_price, cost_usdc, shares, status,
                         fee_rate, fees_paid, order_id, market_question)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    RETURNING id
                    """,
                    (
                        position_id,
                        leg.condition_id,
                        leg.token_id,
                        leg.direction,
                        leg.entry_price,
                        leg.current_price,
                        leg.cost_usdc,
                        leg.shares,
                        "open",
                        leg.fee_rate,
                        leg.fees_paid,
                        leg.order_id,
                        market_question,
                    ),
                )
            else:
                cursor = await self._execute(
                    """
                    INSERT INTO position_legs
                        (position_id, condition_id, token_id, direction,
                         entry_price, current_price, cost_usdc, shares, status,
                         fee_rate, fees_paid, order_id)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    RETURNING id
                    """,
                    (
                        position_id,
                        leg.condition_id,
                        leg.token_id,
                        leg.direction,
                        leg.entry_price,
                        leg.current_price,
                        leg.cost_usdc,
                        leg.shares,
                        "open",
                        leg.fee_rate,
                        leg.fees_paid,
                        leg.order_id,
                    ),
                )
        row = await cursor.fetchone()
        assert row is not None
        return int(row["id"])

    # ------------------------------------------------------------------
    # Reads
    # ------------------------------------------------------------------

    async def get_open_positions(self) -> list[Position]:
        """Return all open positions as :class:`Position` instances."""
        cursor = await self._execute(
            "SELECT * FROM positions WHERE status = 'open' ORDER BY opened_at DESC, id DESC",
        )
        rows = await cursor.fetchall()
        result: list[Position] = []
        for pr in rows:
            pos_row = dict(pr) if not isinstance(pr, dict) else pr
            result.append(await self._build_position(pos_row))
        return result

    async def get_closed_positions(self) -> list[Position]:
        """Return all closed positions as :class:`Position` instances."""
        cursor = await self._execute(
            "SELECT * FROM positions WHERE status = 'closed' ORDER BY closed_at DESC, id DESC",
        )
        rows = await cursor.fetchall()
        result: list[Position] = []
        for pr in rows:
            pos_row = dict(pr) if not isinstance(pr, dict) else pr
            result.append(await self._build_position(pos_row))
        return result

    async def get_by_id(self, position_id: int) -> Position | None:
        """Return a single position (any status) or ``None``."""
        cursor = await self._execute(
            "SELECT * FROM positions WHERE id = ?",
            (position_id,),
        )
        pos_row = await cursor.fetchone()
        if pos_row is None:
            return None
        pos = dict(pos_row) if not isinstance(pos_row, dict) else pos_row
        return await self._build_position(pos)

    async def get_leg_with_position(
        self,
        leg_id: int,
    ) -> tuple[PositionLeg, Position] | None:
        """Return ``(leg, position)`` for a leg id, or ``None``."""
        cursor = await self._execute(
            "SELECT * FROM position_legs WHERE id = ?",
            (leg_id,),
        )
        leg_row = await cursor.fetchone()
        if leg_row is None:
            return None
        leg = dict(leg_row) if not isinstance(leg_row, dict) else leg_row

        cursor = await self._execute(
            "SELECT * FROM positions WHERE id = ?",
            (leg["position_id"],),
        )
        pos_row = await cursor.fetchone()
        if pos_row is None:
            return None
        position = dict(pos_row) if not isinstance(pos_row, dict) else pos_row

        leg_obj = PositionLeg(
            id=int(leg["id"]),
            position_id=int(leg["position_id"]),
            condition_id=str(leg["condition_id"]),
            token_id=str(leg["token_id"]),
            direction=leg["direction"],
            entry_price=float(leg["entry_price"]),
            current_price=(
                float(leg["current_price"]) if leg.get("current_price") is not None else None
            ),
            exit_price=(float(leg["exit_price"]) if leg.get("exit_price") is not None else None),
            cost_usdc=float(leg["cost_usdc"]),
            shares=float(leg["shares"]),
            fee_rate=(float(leg["fee_rate"]) if leg.get("fee_rate") is not None else None),
            fees_paid=float(leg.get("fees_paid") or 0.0),
            order_id=leg.get("order_id"),
            status=leg.get("status", "open"),
            opened_at=str(leg["opened_at"]),
            closed_at=(str(leg["closed_at"]) if leg.get("closed_at") is not None else None),
            resolution_outcome=(
                leg.get("resolution_outcome")
                if leg.get("resolution_outcome") in ("won", "lost", "invalid")
                else None
            ),
            payout_usdc=(float(leg["payout_usdc"]) if leg.get("payout_usdc") is not None else None),
            simulated=bool(leg.get("simulated", 0)),
            market_question=leg.get("market_question"),
        )
        position_obj = Position.from_db_rows(position, [])
        return leg_obj, position_obj

    async def count_open(self) -> int:
        """Number of positions with status ``"open"``."""
        cursor = await self._execute(
            "SELECT COUNT(*) AS cnt FROM positions WHERE status = 'open'",
        )
        row = await cursor.fetchone()
        return int(row["cnt"]) if row else 0

    async def has_open_leg_for_token(
        self,
        condition_id: str,
        token_id: str,
    ) -> bool:
        """True if an open leg exists for the (condition, token) pair."""
        cursor = await self._execute(
            """
            SELECT 1 FROM position_legs
            WHERE condition_id = ? AND token_id = ? AND status = 'open'
            LIMIT 1
            """,
            (condition_id, token_id),
        )
        row = await cursor.fetchone()
        return row is not None

    # ------------------------------------------------------------------
    # Writes
    # ------------------------------------------------------------------

    async def create(
        self,
        run_id: str,
        *,
        target_delta: float = 0.20,
        stop_loss_delta: float = 0.20,
        opened_at: str | None = None,
        legs: list[LegCreate] | None = None,
    ) -> Position:
        """Insert a position with all its legs and return the full :class:`Position`.

        Args:
            run_id: Pipeline run correlation id.
            target_delta: Per-leg take-profit threshold.
            stop_loss_delta: Per-leg stop-loss threshold.
            opened_at: ISO timestamp; uses CURRENT_TIMESTAMP if omitted.
            legs: Legs to insert (may be empty).

        Returns:
            The newly-created :class:`Position` with its legs populated.
        """
        legs = legs or []
        if opened_at is not None:
            cursor = await self._execute(
                """
                INSERT INTO positions
                    (run_id, status, opened_at, target_delta, stop_loss_delta)
                VALUES (?, ?, ?, ?, ?)
                RETURNING id
                """,
                (run_id, "open", opened_at, target_delta, stop_loss_delta),
            )
        else:
            cursor = await self._execute(
                """
                INSERT INTO positions
                    (run_id, status, target_delta, stop_loss_delta)
                VALUES (?, ?, ?, ?)
                RETURNING id
                """,
                (run_id, "open", target_delta, stop_loss_delta),
            )
        row = await cursor.fetchone()
        assert row is not None
        position_id = int(row["id"])

        for leg in legs:
            await self._insert_leg(position_id, leg)

        # Return the full Position model
        result = await self.get_by_id(position_id)
        assert result is not None
        return result

    async def close_leg(
        self,
        leg_id: int,
        exit_price: float | None = None,
        additional_fees: float = 0.0,
    ) -> None:
        """Mark a single position leg as closed."""
        if exit_price is not None and additional_fees > 0:
            await self._execute(
                """
                UPDATE position_legs
                SET status = 'closed', closed_at = CURRENT_TIMESTAMP,
                    exit_price = ?, fees_paid = fees_paid + ?
                WHERE id = ?
                """,
                (exit_price, additional_fees, leg_id),
            )
        elif exit_price is not None:
            await self._execute(
                """
                UPDATE position_legs
                SET status = 'closed', closed_at = CURRENT_TIMESTAMP, exit_price = ?
                WHERE id = ?
                """,
                (exit_price, leg_id),
            )
        elif additional_fees > 0:
            await self._execute(
                """
                UPDATE position_legs
                SET status = 'closed', closed_at = CURRENT_TIMESTAMP,
                    fees_paid = fees_paid + ?
                WHERE id = ?
                """,
                (additional_fees, leg_id),
            )
        else:
            await self._execute(
                """
                UPDATE position_legs
                SET status = 'closed', closed_at = CURRENT_TIMESTAMP
                WHERE id = ?
                """,
                (leg_id,),
            )

    async def maybe_close(
        self,
        position_id: int,
        *,
        reason: CloseReason | None = None,
    ) -> None:
        """Mark the position aggregate closed if all its legs are closed."""
        await self._execute(
            """
            UPDATE positions
            SET status = 'closed',
                closed_at = COALESCE(closed_at, CURRENT_TIMESTAMP),
                close_reason = COALESCE(?, close_reason)
            WHERE id = ?
              AND status = 'open'
              AND NOT EXISTS (
                  SELECT 1 FROM position_legs
                  WHERE position_id = ? AND status != 'closed'
              )
            """,
            (reason.value if reason is not None else None, position_id, position_id),
        )

    async def update_leg_price(self, leg_id: int, price: float) -> None:
        """Update the cached ``current_price`` for a leg."""
        await self._execute(
            "UPDATE position_legs SET current_price = ? WHERE id = ?",
            (price, leg_id),
        )

    async def update_leg_simulated(self, leg_id: int, simulated: bool) -> None:
        """Update only the ``simulated`` column for an already-closed leg.

        Used by the resolver's redeem pass: after :meth:`mark_resolved_leg`
        closes a leg (and sets ``simulated=0`` by default), the redeem
        call may succeed and we want to record whether the transfer was
        real (``simulated=0``) or simulated (``simulated=1``). This
        method does not check ``status`` (the leg is already closed by
        the time it runs) and only touches the ``simulated`` column.

        Args:
            leg_id: The leg's row id.
            simulated: The new simulated flag value.
        """
        await self._execute(
            "UPDATE position_legs SET simulated = ? WHERE id = ?",
            (int(simulated), leg_id),
        )

    # ------------------------------------------------------------------
    # Resolution (T-061: PositionResolverService)
    # ------------------------------------------------------------------

    async def mark_resolved_leg(
        self,
        leg_id: int,
        outcome: Literal["won", "lost", "invalid"],
        payout_usdc: float,
        *,
        simulated: bool = False,
    ) -> None:
        """Mark a single leg as resolved by a Polymarket market resolution.

        Sets the leg's ``resolution_outcome``, ``payout_usdc``, and
        ``simulated`` fields, stamps ``exit_price`` to the binary
        settlement mark (``1.0`` won / ``0.0`` lost or invalid) so
        :attr:`~weather_forecast.models.position.PositionLeg.net_pnl`
        is computable for resolved legs, transitions status to
        ``"closed"``, and stamps ``closed_at``. The position aggregate
        is **not** touched here — the caller is expected to follow up
        with :meth:`maybe_close` so the position row updates in a
        single batch with the leg writes.

        Idempotent (T-061): the ``AND status = 'open'`` clause makes
        the update a no-op for already-closed legs, so a re-run of
        the resolver (e.g. on a fresh poll) cannot overwrite a prior
        resolution. Without the clause, a second ``mark_resolved_leg``
        call on the same leg would silently overwrite the outcome.

        Args:
            leg_id: The leg's row id.
            outcome: One of ``"won"`` (winning tokens redeemed for
                ``payout_usdc`` USDC), ``"lost"`` (tokens worthless,
                ``payout_usdc`` typically 0), or ``"invalid"`` (market
                voided / disputed — operator must review).
            payout_usdc: The realized USDC payout from token redemption.
                For ``"won"`` this is the leg's ``shares`` (1 winning
                token = $1 USDC). For ``"lost"`` this is 0. For
                ``"invalid"`` it is whatever the operator decides to
                record (typically 0 unless a partial refund was
                negotiated on-chain).
            simulated: When ``True``, the leg's ``simulated`` column
                is set to 1 to record that the on-chain ``redeem`` was
                a DRY_RUN / mock-backend call (not a real USDC
                transfer). The default is ``False`` (real). This is
                the operator's signal to distinguish simulated vs
                real USDC movements in the status screen.
        """
        # Binary settlement marks: a winning CTF token redeems at $1,
        # a losing token is worth $0. ``invalid`` uses 0.0 so net_pnl
        # is defined rather than None (operator still reviews via
        # RESOLUTION_UNKNOWN / resolution_outcome).
        exit_price = 1.0 if outcome == "won" else 0.0
        await self._execute(
            """
            UPDATE position_legs
            SET status = 'closed',
                closed_at = CURRENT_TIMESTAMP,
                exit_price = ?,
                current_price = ?,
                resolution_outcome = ?,
                payout_usdc = ?,
                simulated = ?
            WHERE id = ? AND status = 'open'
            """,
            (exit_price, exit_price, outcome, payout_usdc, int(simulated), leg_id),
        )

    async def get_open_positions_by_condition(self, condition_id: str) -> list[Position]:
        """Return all open positions that have at least one open leg on *condition_id*.

        Used by the :class:`weather_forecast.services.position_resolver.PositionResolverService`
        to look up which positions to finalize when a market resolves. A
        single Polymarket market (``condition_id``) can have multiple
        positions on it (e.g., the strategy opened several signals
        against the same market) and each position can have one or more
        legs. This method returns every open position that has at least
        one open leg tied to the resolved market.

        Args:
            condition_id: The Polymarket condition id (market) that
                has just resolved.

        Returns:
            The matching open :class:`Position` list, ordered by
            ``opened_at`` desc (most recent first). Empty list if no
            open position has a leg on this market.
        """
        cursor = await self._execute(
            """
            SELECT DISTINCT p.* FROM positions p
            INNER JOIN position_legs l ON l.position_id = p.id
            WHERE p.status = 'open'
              AND l.condition_id = ?
              AND l.status = 'open'
            ORDER BY p.opened_at DESC, p.id DESC
            """,
            (condition_id,),
        )
        rows = await cursor.fetchall()
        result: list[Position] = []
        for pr in rows:
            pos_row = dict(pr) if not isinstance(pr, dict) else pr
            result.append(await self._build_position(pos_row))
        return result


__all__ = [
    "LegCreate",
    "PositionCrud",
]
