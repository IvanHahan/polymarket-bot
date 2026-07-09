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
from typing import TYPE_CHECKING

from weather_forecast.db import async_connection
from weather_forecast.db.position_crud import PositionCrud
from weather_forecast.engine.fees import compute_taker_fee
from weather_forecast.events import EventType, get_bus
from weather_forecast.models.position import CloseReason, Position, PositionLeg
from weather_forecast.models.trade import SUCCESS_ORDER_STATUSES
from weather_forecast.operator.models import (
    CloseResult,
    CloseResults,
    StatisticsView,
)
from weather_forecast.services.pnl_cache import PnlCache
from weather_forecast.services.position_enricher import PositionEnricher

if TYPE_CHECKING:
    from weather_forecast.services.postgres_service import PostgresService
    from weather_forecast.trader.clob import ClobClientWrapper

from loguru import logger


class OperatorService:
    """Async service for reading and acting on open positions.

    Construction is cheap and side-effect-free. All I/O happens in the
    async methods. The CLOB client is injected (not constructed here) so
    tests can supply a mock without spinning up a real CLOB SDK.

    Example::

        service = OperatorService(price_target_delta=0.20, clob=ClobClientWrapper(ClobClientConfig(...)))
        positions = await service.list_open_positions()
        for p in positions:
            print(p.label, p.entry_price, p.current_price)
    """

    def __init__(
        self,
        *,
        price_target_delta: float,
        clob: ClobClientWrapper,
        pnl_cache: PnlCache | None = None,
        enricher: PositionEnricher | None = None,
        postgres: PostgresService | None = None,
    ) -> None:
        """Initialise the service.

        Args:
            price_target_delta: Price improvement threshold required to
                consider a position profitable (``exit_.price_target_delta``).
            clob: A configured :class:`ClobClientWrapper`. The wrapper is
                sync; the service wraps its calls in
                :func:`asyncio.to_thread` when invoked from the async
                methods.
            pnl_cache: The :class:`PnlCache` used by the manual
                Refresh button to publish a freshly-fetched
                midpoint to Redis. ``None`` in unit tests; the
                service then falls back to a no-op.
            enricher: The :class:`PositionEnricher` that merges
                Redis PnL prices into DB-loaded positions. When
                provided, every read goes through the enricher
                so the operator UI sees live P&L. ``None`` in
                unit tests that don't care about the live view.
            postgres: The shared :class:`~weather_forecast.services.postgres_service.PostgresService`,
                passed to :func:`~weather_forecast.db.async_connection.db_connection`
                by every DB call below. ``None`` in unit tests and for
                the sqlite dev/test path — those fall back to the
                un-pooled connect-per-call path.
        """
        self._price_target_delta = price_target_delta
        self._clob = clob
        self._pnl_cache = pnl_cache
        self._enricher = enricher
        self._postgres = postgres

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

        When a :class:`PositionEnricher` was injected, the
        returned positions are enriched with the live midpoint
        from Redis so the operator UI sees up-to-the-second
        PnL. The DB is the system of record; Redis is the
        live overlay.

        Returns:
            List of :class:`Position`, ordered most-recently-opened
            first.
        """
        async with async_connection.db_connection(self._postgres) as conn:
            crud = PositionCrud(conn)
            positions = await crud.get_open_positions()
        if self._enricher is not None:
            return await self._enricher.enrich_many(positions)
        return positions

    async def get_position(self, position_id: int) -> Position | None:
        """Return a single position by id (any status), or ``None`` if not found.

        Enriched with the live midpoint from Redis when a
        :class:`PositionEnricher` was injected.
        """
        async with async_connection.db_connection(self._postgres) as conn:
            crud = PositionCrud(conn)
            position = await crud.get_by_id(position_id)
        if position is None:
            return None
        if self._enricher is not None:
            return await self._enricher.enrich(position)
        return position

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
        """Compute the close-leg fee (USDC) for a leg close.

        The fee formula is share-based (``C * rate * p * (1-p)``); the
        share count is read from the leg (recorded at open).
        """
        if leg.fee_rate is None:
            return 0.0
        return compute_taker_fee(leg.shares, exit_price, leg.fee_rate)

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
        async with async_connection.db_connection(self._postgres) as conn:
            crud = PositionCrud(conn)
            open_positions = await crud.get_open_positions()
            closed_positions = await crud.get_closed_positions()
        if self._enricher is not None:
            open_positions = await self._enricher.enrich_many(open_positions)

        unrealized = 0.0
        open_fees = 0.0
        for pos in open_positions:
            for leg in pos.open_legs:
                pnl = self._leg_pnl(leg)
                if pnl is not None:
                    unrealized += pnl
                    open_fees += self._leg_fees(leg)

        realized_profit = 0.0
        realized_loss = 0.0
        closed_fees = 0.0
        for pos in closed_positions:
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
            open_count=len(open_positions),
            closed_count=len(closed_positions),
        )

    # ------------------------------------------------------------------
    # Writes
    # ------------------------------------------------------------------

    async def _fetch_and_update_current_price(self, leg: PositionLeg) -> float | None:
        """Best-effort: read the CLOB midpoint and publish it to Redis.

        Replaces the legacy ``position_legs.current_price`` DB
        write. The midpoint is the source of truth for the
        live PnL; Redis is the live cache; the DB's
        ``current_price`` column stays at the entry price for
        open legs and the trading service writes ``exit_price``
        on close.

        Args:
            leg: The leg to refresh.

        Returns:
            The fetched midpoint, or ``None`` if the call
            failed. The leg's in-memory ``current_price`` is
            also patched in place (so the close path that
            called this method sees the fresh value without
            re-reading Redis).
        """
        try:
            mid = await asyncio.to_thread(self._clob.get_midpoint_price, leg.token_id)
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "Operator: midpoint fetch failed for leg {} (token_id={}...): {}",
                leg.id,
                leg.token_id[:8],
                exc,
            )
            return None

        if not (0.01 <= mid <= 0.99):
            logger.warning(
                "Operator: midpoint {:.4f} out of bounds for leg {}; ignoring",
                mid,
                leg.id,
            )
            return None

        if self._pnl_cache is not None:
            await self._pnl_cache.write(leg.id, mid)
        # Patch the in-memory leg so the caller (and any code
        # holding a reference) sees the fresh value without
        # going through the enricher.
        object.__setattr__(leg, "current_price", mid)
        return mid

    async def close_position_manual(
        self,
        position_id: int,
        *,
        reason: CloseReason = CloseReason.MANUAL,
    ) -> CloseResult:
        """Close one position manually.

        For a single-leg position, this closes the one leg. For a
        multi-leg position, all open legs are closed (each at its
        own current midpoint). Failures on individual legs are
        reported but do not abort the others.

        Args:
            position_id: The position row id to close.
            reason: The close reason to persist on the position
                aggregate (defaults to ``CloseReason.MANUAL``).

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
            result = await self._close_leg(leg, reason=reason)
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
            async with async_connection.db_connection(self._postgres) as conn:
                crud = PositionCrud(conn)
                await crud.maybe_close(position_id, reason=reason)
                await conn.commit()

            # Reload the position so we can report realized P&L.
            closed_position = await self.get_position(position_id)
            net_pnl = closed_position.net_pnl if closed_position is not None else None

            get_bus().emit(
                EventType.POSITION_CLOSED,
                {
                    "position_id": position_id,
                    "reason": reason.value,
                },
            )
        else:
            net_pnl = None

        return CloseResult(
            position_id=position_id,
            success=any_success,
            order_id=last_order_id,
            status=last_status or "unknown",
            exit_price=last_exit_price,
            net_pnl=net_pnl,
            reason=reason,
            error_message=None if any_success else (last_error or "no legs closed"),
        )

    async def _close_leg(
        self,
        leg: PositionLeg,
        *,
        reason: CloseReason = CloseReason.MANUAL,
    ) -> CloseResult:
        """Close a single leg: refresh midpoint, submit CLOB order, mark closed.

        The ``reason`` is passed through to the aggregate close but is
        not used for the single-leg result; it is captured here for
        symmetry with the public close API.
        """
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
                reason=reason,
            )

        # Closing a long = SELL the held tokens for USDC. The SELL amount
        # is the share count recorded at open.
        try:
            order_result = await asyncio.to_thread(
                self._clob.place_market_order,
                leg.token_id,
                leg.shares,
                "SELL",
                price=exit_price,
                fee_rate=leg.fee_rate,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "Operator: CLOB place_market_order raised for leg {}: {}",
                leg.id,
                exc,
            )
            return CloseResult(
                position_id=leg.position_id,
                success=False,
                error_message=f"order submission raised: {exc}",
                exit_price=exit_price,
                reason=reason,
            )

        if order_result.status not in SUCCESS_ORDER_STATUSES:
            return CloseResult(
                position_id=leg.position_id,
                success=False,
                order_id=order_result.order_id,
                status=order_result.status,
                error_message=f"order status: {order_result.status}",
                exit_price=exit_price,
                reason=reason,
            )

        close_fee = self._close_fee_for_leg(leg, exit_price)
        async with async_connection.db_connection(self._postgres) as conn:
            crud = PositionCrud(conn)
            await crud.close_leg(leg.id, exit_price, additional_fees=close_fee)
            await conn.commit()
        # Drop the cached midpoint so the next refresh doesn't
        # show stale data. The DB's ``exit_price`` is now the
        # source of truth for this leg.
        if self._pnl_cache is not None:
            await self._pnl_cache.clear(leg.id)

        return CloseResult(
            position_id=leg.position_id,
            success=True,
            order_id=order_result.order_id,
            status=order_result.status,
            exit_price=exit_price,
            reason=reason,
        )

    async def close_all_positions(self) -> CloseResults:
        """Close every open position. One failure does not abort the batch."""
        positions = await self.list_open_positions()
        results: list[CloseResult] = []
        for p in positions:
            try:
                results.append(await self.close_position_manual(p.id))
            except Exception as exc:  # noqa: BLE001
                logger.exception("Operator: close_all swallowed exception for {}", p.id)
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
                logger.exception("Operator: close_profitable swallowed exception for {}", p.id)
                results.append(
                    CloseResult(
                        position_id=p.id,
                        success=False,
                        error_message=f"unexpected error: {exc}",
                    )
                )
        return CloseResults(results=results)


__all__ = ["OperatorService"]
