"""Operator service — UI-agnostic business logic for the operator interface.

Consumed by the Telegram bot (T-043) and reusable from any future
operator surface (CLI, web). All methods are ``async def`` so callers
in an asyncio event loop can use them without blocking on DB or HTTP I/O.

Architecture (T-059):
    - DB I/O uses the async layer (:mod:`weather_forecast.db.queries_async`).
    - CLOB I/O uses the existing sync :class:`ClobClientWrapper`, wrapped
      in :func:`asyncio.to_thread` to avoid blocking the event loop.
    - The shared model is :class:`weather_forecast.models.position.Position`
      (one Position contains N :class:`PositionLeg` rows). Single-leg
      positions work without a code change; multi-leg positions are
      supported by the same code path.
    - One-position failure does NOT abort a batch (matches the
      "one-city failure ≠ pipeline failure" convention in ``AGENTS.md``).
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, Any

from weather_forecast.db import async_connection, queries_async
from weather_forecast.engine.fees import compute_taker_fee
from weather_forecast.models.position import Position, PositionLeg
from weather_forecast.models.trade import CLOSE_SIDE_MAP, SUCCESS_ORDER_STATUSES
from weather_forecast.operator.models import (
    CloseResult,
    CloseResults,
    StatisticsView,
)

if TYPE_CHECKING:
    from weather_forecast.trader.clob import ClobClientWrapper

logger = logging.getLogger(__name__)


def _row_to_position(position_row: dict[str, Any], leg_rows: list[dict[str, Any]]) -> Position:
    """Build a :class:`Position` from the aggregate row + its leg rows.

    Args:
        position_row: The aggregate ``positions`` row.
        leg_rows: The ``position_legs`` rows for this position,
            ordered by id ASC.

    Returns:
        A populated :class:`Position` with legs.
    """
    legs = [
        PositionLeg(
            id=int(lr["id"]),
            position_id=int(lr["position_id"]),
            condition_id=str(lr["condition_id"]),
            token_id=str(lr["token_id"]),
            direction=lr["direction"],
            entry_price=float(lr["entry_price"]),
            current_price=(
                float(lr["current_price"]) if lr.get("current_price") is not None else None
            ),
            exit_price=(float(lr["exit_price"]) if lr.get("exit_price") is not None else None),
            size=float(lr["size"]),
            fee_rate=float(lr["fee_rate"]) if lr.get("fee_rate") is not None else None,
            fees_paid=float(lr.get("fees_paid") or 0.0),
            order_id=lr.get("order_id"),
            status=lr.get("status", "open"),
            opened_at=str(lr["opened_at"]),
            closed_at=(str(lr["closed_at"]) if lr.get("closed_at") is not None else None),
        )
        for lr in leg_rows
    ]
    return Position(
        id=int(position_row["id"]),
        run_id=str(position_row["run_id"]),
        status=position_row.get("status", "open"),
        opened_at=str(position_row["opened_at"]),
        closed_at=(
            str(position_row["closed_at"]) if position_row.get("closed_at") is not None else None
        ),
        target_delta=float(position_row.get("target_delta") or 0.20),
        stop_loss_delta=float(position_row.get("stop_loss_delta") or 0.20),
        legs=legs,
    )


class OperatorService:
    """Async service for reading and acting on open positions.

    Construction is cheap and side-effect-free. All I/O happens in the
    async methods. The CLOB client is injected (not constructed here) so
    tests can supply a mock without spinning up a real CLOB SDK.

    Example::

        service = OperatorService(price_target_delta=0.20, clob=ClobClientWrapper(settings))
        positions = await service.list_open_positions()
        for p in positions:
            print(p.label, p.entry_price, p.current_price)
    """

    def __init__(
        self,
        *,
        price_target_delta: float,
        clob: ClobClientWrapper,
    ) -> None:
        """Initialise the service.

        Args:
            price_target_delta: Price improvement threshold required to
                consider a position profitable (``exit_.price_target_delta``).
            clob: A configured :class:`ClobClientWrapper`. The wrapper is
                sync; the service wraps its calls in
                :func:`asyncio.to_thread` when invoked from the async
                methods.
        """
        self._price_target_delta = price_target_delta
        self._clob = clob

    @property
    def price_target_delta(self) -> float:
        """Profitability threshold passed to :meth:`Position.is_leg_profitable`.

        Exposed for UI layers (e.g. the Telegram keyboard builder) that
        need the same threshold the close path uses, so the rendered
        "close profitable" affordance matches the action it triggers.
        """
        return self._price_target_delta

    # ------------------------------------------------------------------
    # Reads
    # ------------------------------------------------------------------

    async def list_open_positions(self) -> list[Position]:
        """Return all open positions as :class:`Position` instances.

        Reads from the async DB layer; no CLOB calls. Each position
        carries its legs (a list of :class:`PositionLeg`); for
        today's single-leg strategies the list has one entry.

        Returns:
            List of :class:`Position`, ordered most-recently-opened
            first.
        """
        conn = await async_connection.get_async_connection()
        try:
            rows = await queries_async.get_open_positions_with_legs(conn)
        finally:
            await conn.close()

        return [_row_to_position(r["position"], r["legs"]) for r in rows]

    async def get_position(self, position_id: int) -> Position | None:
        """Return a single position by id (any status), or ``None`` if not found."""
        conn = await async_connection.get_async_connection()
        try:
            row = await queries_async.get_position_with_legs_async(conn, position_id)
        finally:
            await conn.close()
        if row is None:
            return None
        return _row_to_position(row["position"], row["legs"])

    # ------------------------------------------------------------------
    # Statistics
    # ------------------------------------------------------------------

    @staticmethod
    def _leg_pnl(leg: PositionLeg) -> float | None:
        """Compute signed P&L for a single leg, net of fees.

        Returns ``None`` if the leg has no mark price (no current_price
        for an open leg, no exit_price for a closed one). Returns the
        net (gross - fees_paid) of the leg. Pre-fee-tracking legs (NULL
        fee_rate / fees_paid=0.0) contribute their full gross P&L.
        """
        gross = leg.gross_pnl
        if gross is None:
            return None
        return gross - leg.fees_paid

    @staticmethod
    def _leg_fees(leg: PositionLeg) -> float:
        """Return the leg's cumulative ``fees_paid`` (USDC)."""
        return float(leg.fees_paid)

    @staticmethod
    def _close_fee_for_leg(leg: PositionLeg, exit_price: float) -> float:
        """Compute the close-leg fee (USDC) for a leg close."""
        if leg.fee_rate is None:
            return 0.0
        return compute_taker_fee(leg.size, exit_price, leg.fee_rate)

    async def compute_statistics(self) -> StatisticsView:
        """Compute P&L statistics across every open and closed position.

        Each leg contributes its mark-to-market P&L (net of accumulated
        fees — see :meth:`_leg_pnl`) to one of ``unrealized_pnl`` (still
        open), ``realized_profit`` (closed with positive net P&L), or
        ``realized_loss`` (closed with non-positive net P&L). The
        per-leg ``fees_paid`` is summed into ``fees_paid``.

        Positions without a recorded mark price are counted in
        ``open_count`` / ``closed_count`` but excluded from the P&L
        sums (and from the ``fees_paid`` total — so the additive check
        holds).

        The headline ``pnl`` is the sum of all the P&L components
        above — already net of fees, no separate subtraction needed.
        """
        conn = await async_connection.get_async_connection()
        try:
            open_rows = await queries_async.get_open_positions_with_legs(conn)
            closed_rows = await queries_async.get_closed_positions_with_legs(conn)
        finally:
            await conn.close()

        unrealized = 0.0
        open_fees = 0.0
        for r in open_rows:
            pos = _row_to_position(r["position"], r["legs"])
            for leg in pos.open_legs:
                pnl = self._leg_pnl(leg)
                if pnl is not None:
                    unrealized += pnl
                    open_fees += self._leg_fees(leg)

        realized_profit = 0.0
        realized_loss = 0.0
        closed_fees = 0.0
        for r in closed_rows:
            pos = _row_to_position(r["position"], r["legs"])
            for leg in pos.legs:
                pnl = self._leg_pnl(leg)
                if pnl is not None:
                    if pnl >= 0:
                        realized_profit += pnl
                    else:
                        realized_loss += pnl
                    closed_fees += self._leg_fees(leg)

        fees_paid = open_fees + closed_fees
        pnl = unrealized + realized_profit + realized_loss

        return StatisticsView(
            pnl=pnl,
            unrealized_pnl=unrealized,
            realized_profit=realized_profit,
            realized_loss=realized_loss,
            fees_paid=fees_paid,
            open_count=len(open_rows),
            closed_count=len(closed_rows),
        )

    # ------------------------------------------------------------------
    # Writes
    # ------------------------------------------------------------------

    async def _fetch_and_update_current_price(self, leg: PositionLeg) -> float | None:
        """Best-effort: read the CLOB midpoint and cache it on the leg row.

        Args:
            leg: The leg to refresh.

        Returns:
            The fetched midpoint, or ``None`` if the call failed.
        """
        try:
            mid = await asyncio.to_thread(self._clob.get_midpoint_price, leg.token_id)
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "Operator: midpoint fetch failed for leg %d (token_id=%s...): %s",
                leg.id,
                leg.token_id[:8],
                exc,
            )
            return None

        if not (0.01 <= mid <= 0.99):
            logger.warning(
                "Operator: midpoint %.4f out of bounds for leg %d; ignoring",
                mid,
                leg.id,
            )
            return None

        conn = await async_connection.get_async_connection()
        try:
            await queries_async.update_leg_current_price(conn, leg.id, mid)
        finally:
            await conn.close()
        return mid

    async def close_position_manual(self, position_id: int) -> CloseResult:
        """Close one position manually.

        For a single-leg position, this closes the one leg. For a
        multi-leg position, all open legs are closed (each at its
        own current midpoint). Failures on individual legs are
        reported but do not abort the others.

        Args:
            position_id: The position row id to close.

        Returns:
            A :class:`CloseResult` describing the outcome.
        """
        position = await self.get_position(position_id)
        if position is None:
            return CloseResult(
                position_id=position_id,
                success=False,
                error_message=f"position {position_id} not found",
            )
        if position.status == "closed":
            return CloseResult(
                position_id=position_id,
                success=False,
                error_message=f"position {position_id} already closed",
            )

        # Close every open leg. A position has 1+ open legs.
        any_success = False
        last_exit_price: float | None = None
        last_order_id = ""
        last_status = ""
        last_error: str | None = None
        for leg in position.open_legs:
            result = await self._close_leg(leg)
            if result.success:
                any_success = True
                last_exit_price = result.exit_price
                last_order_id = result.order_id
                last_status = result.status
            else:
                last_error = result.error_message
                if last_exit_price is None:
                    last_exit_price = result.exit_price
                if not last_order_id:
                    last_order_id = result.order_id
                if not last_status:
                    last_status = result.status

        # If all legs closed successfully, mark the position aggregate
        # closed too. maybe_close_position handles the all-closed check.
        if any_success:
            conn = await async_connection.get_async_connection()
            try:
                await queries_async.maybe_close_position_async(conn, position_id)
            finally:
                await conn.close()

        return CloseResult(
            position_id=position_id,
            success=any_success,
            order_id=last_order_id,
            status=last_status or "unknown",
            exit_price=last_exit_price,
            error_message=None if any_success else (last_error or "no legs closed"),
        )

    async def _close_leg(self, leg: PositionLeg) -> CloseResult:
        """Close a single leg: refresh midpoint, submit CLOB order, mark closed."""
        mid = await self._fetch_and_update_current_price(leg)
        exit_price = mid if mid is not None else leg.current_price

        if exit_price is None:
            return CloseResult(
                position_id=leg.position_id,
                success=False,
                error_message=(
                    "no current price available (midpoint fetch failed and "
                    "no cached price on the leg)"
                ),
            )

        # Close side is the opposite of the entry direction. The CLOB
        # wrapper's CLOSE_SIDE_MAP uses 'SELL' for both BUY_YES and
        # BUY_NO positions (a "close" is always a SELL on the CLOB
        # side). The trader's vocabulary (BUY_YES / BUY_NO) is
        # collapsed to SELL here for the CLOB call.
        try:
            order_result = await asyncio.to_thread(
                self._clob.place_market_order,
                leg.token_id,
                leg.size,
                CLOSE_SIDE_MAP["BUY"],  # all opens are BUY in our bot
                price=exit_price,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "Operator: CLOB place_market_order raised for leg %d: %s",
                leg.id,
                exc,
            )
            return CloseResult(
                position_id=leg.position_id,
                success=False,
                error_message=f"order submission raised: {exc}",
                exit_price=exit_price,
            )

        if order_result.status not in SUCCESS_ORDER_STATUSES:
            return CloseResult(
                position_id=leg.position_id,
                success=False,
                order_id=order_result.order_id,
                status=order_result.status,
                error_message=f"order status: {order_result.status}",
                exit_price=exit_price,
            )

        close_fee = self._close_fee_for_leg(leg, exit_price)
        conn = await async_connection.get_async_connection()
        try:
            await queries_async.close_leg_async(conn, leg.id, exit_price, additional_fees=close_fee)
        finally:
            await conn.close()

        return CloseResult(
            position_id=leg.position_id,
            success=True,
            order_id=order_result.order_id,
            status=order_result.status,
            exit_price=exit_price,
        )

    async def close_all_positions(self) -> CloseResults:
        """Close every open position. One failure does not abort the batch."""
        positions = await self.list_open_positions()
        results: list[CloseResult] = []
        for p in positions:
            try:
                results.append(await self.close_position_manual(p.id))
            except Exception as exc:  # noqa: BLE001
                logger.exception("Operator: close_all swallowed exception for %d", p.id)
                results.append(
                    CloseResult(
                        position_id=p.id,
                        success=False,
                        error_message=f"unexpected error: {exc}",
                    )
                )
        return CloseResults(results=results)

    async def close_profitable_positions(self) -> CloseResults:
        """Close only positions that are profitable per the configured threshold.

        "Profitable" is determined by
        :meth:`Position.is_leg_profitable` (per-leg check, NOT
        aggregate — the threshold is the price move per leg). A
        multi-leg position is profitable if any of its open legs is
        profitable; we close the whole position when at least one
        leg qualifies (per-leg close support is a future
        enhancement).
        """
        threshold = self._price_target_delta
        positions = await self.list_open_positions()
        profitable = [
            p for p in positions if any(p.is_leg_profitable(leg, threshold) for leg in p.open_legs)
        ]
        if not profitable:
            return CloseResults(results=[])

        results: list[CloseResult] = []
        for p in profitable:
            try:
                results.append(await self.close_position_manual(p.id))
            except Exception as exc:  # noqa: BLE001
                logger.exception("Operator: close_profitable swallowed exception for %d", p.id)
                results.append(
                    CloseResult(
                        position_id=p.id,
                        success=False,
                        error_message=f"unexpected error: {exc}",
                    )
                )
        return CloseResults(results=results)


__all__ = ["OperatorService", "_row_to_position"]
