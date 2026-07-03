"""Operator service — UI-agnostic business logic for the operator interface.

Consumed by the Telegram bot (T-043) and reusable from any future
operator surface (CLI, web). All methods are ``async def`` so callers
in an asyncio event loop can use them without blocking on DB or HTTP I/O.

Architecture:
    - DB I/O uses the async layer (:mod:`weather_forecast.db.queries_async`).
    - CLOB I/O uses the existing sync :class:`ClobClientWrapper`, wrapped
      in :func:`asyncio.to_thread` to avoid blocking the event loop. The
      CLOB wrapper is process-local and stateless across calls; the
      thread-pool overhead per call is acceptable for the 1-few operator
      actions per session.
    - One-position failure does NOT abort a batch (matches the
      "one-city failure ≠ pipeline failure" convention in ``AGENTS.md``).
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, Any

from weather_forecast.db import async_connection, queries_async
from weather_forecast.operator.models import (
    CloseResult,
    CloseResults,
    PositionView,
    TradeSide,
)

if TYPE_CHECKING:
    from weather_forecast.config import Settings
    from weather_forecast.trader.clob import ClobClientWrapper

logger = logging.getLogger(__name__)


# Map a position's trade side to the order side required to close it.
# ``trades.side`` is ``"BUY"`` (the trade was a BUY_YES) or ``"SELL"``
# (the trade was a BUY_NO). Closing a long position is the opposite side.
_CLOSE_SIDE: dict[TradeSide, str] = {
    "BUY": "BUY_NO",  # close a BUY_YES long with a SELL
    "SELL": "BUY_YES",  # close a BUY_NO long with a BUY
}

# Order statuses that mean the order is on the exchange (and the position
# should be marked closed in the DB). Anything else (``failed``,
# ``cancelled``, an unrecognised status) leaves the position open.
_SUCCESS_STATUSES = frozenset({"dry_run", "filled", "submitted", "partially_filled"})


def _row_to_position_view(row: dict[str, Any]) -> PositionView:
    """Build a :class:`PositionView` from a ``get_open_positions_with_metadata`` row.

    Shared with :mod:`weather_forecast.trader.service` so the row -> view
    mapping has a single source of truth. ``current_price`` is ``None``
    if the column was never populated.
    """
    return PositionView(
        id=int(row["id"]),
        trade_id=str(row["trade_id"]),
        condition_id=str(row["condition_id"]),
        token_id=str(row["token_id"]),
        side=row["trade_side"],
        market_question=row.get("market_question"),
        entry_price=float(row["entry_price"]),
        current_price=(
            float(row["current_price"]) if row.get("current_price") is not None else None
        ),
        size=float(row["size"]),
        opened_at=str(row["opened_at"]),
    )


class OperatorService:
    """Async service for reading and acting on open positions.

    Construction is cheap and side-effect-free. All I/O happens in the
    async methods. The CLOB client is injected (not constructed here) so
    tests can supply a mock without spinning up a real CLOB SDK.

    Example::

        service = OperatorService(settings=get_settings(), clob=ClobClientWrapper(settings))
        positions = await service.list_open_positions()
        for p in positions:
            print(p.label, p.entry_price, p.current_price)
    """

    def __init__(
        self,
        *,
        settings: Settings,
        clob: ClobClientWrapper,
    ) -> None:
        """Initialise the service.

        Args:
            settings: Validated application settings (used for the
                profitability threshold from ``exit_.price_target_delta``).
            clob: A configured :class:`ClobClientWrapper`. The wrapper is
                sync; the service wraps its calls in
                :func:`asyncio.to_thread` when invoked from the async
                methods.
        """
        self._settings = settings
        self._clob = clob

    # ------------------------------------------------------------------
    # Reads
    # ------------------------------------------------------------------

    async def list_open_positions(self) -> list[PositionView]:
        """Return all open positions as :class:`PositionView` instances.

        Reads from the async DB layer; no CLOB calls. ``current_price``
        on each view comes from the cached value in the ``positions``
        table (refreshed on each previous close attempt; may be
        ``None`` for positions that have never been looked at).

        Returns:
            List of :class:`PositionView`, ordered most-recently-opened
            first.
        """
        conn = await async_connection.get_async_connection()
        try:
            rows = await queries_async.get_open_positions_with_metadata(conn)
        finally:
            await conn.close()

        return [_row_to_position_view(r) for r in rows]

    async def get_position_view(self, position_id: int) -> PositionView | None:
        """Return a single position by id, or ``None`` if not found / not open.

        Args:
            position_id: The position row id.

        Returns:
            The :class:`PositionView`, or ``None`` if the position is
            closed or does not exist.
        """
        all_positions = await self.list_open_positions()
        for p in all_positions:
            if p.id == position_id:
                return p
        return None

    # ------------------------------------------------------------------
    # Writes
    # ------------------------------------------------------------------

    async def _fetch_and_update_current_price(
        self,
        position: PositionView,
    ) -> float | None:
        """Best-effort: read the CLOB midpoint and cache it on the position row.

        Args:
            position: The position to refresh.

        Returns:
            The fetched midpoint, or ``None`` if the call failed.
        """
        try:
            mid = await asyncio.to_thread(self._clob.get_midpoint_price, position.token_id)
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "Operator: midpoint fetch failed for position %d (token_id=%s...): %s",
                position.id,
                position.token_id[:8],
                exc,
            )
            return None

        # Clamp to Polymarket bounds; protect against bad upstream data.
        if not (0.01 <= mid <= 0.99):
            logger.warning(
                "Operator: midpoint %.4f out of bounds for position %d; ignoring",
                mid,
                position.id,
            )
            return None

        conn = await async_connection.get_async_connection()
        try:
            await queries_async.update_position_current_price(conn, position.id, mid)
        finally:
            await conn.close()
        return mid

    async def close_position_manual(self, position_id: int) -> CloseResult:
        """Close one position manually.

        Flow:
            1. Load the position view (async DB).
            2. Fetch the current CLOB midpoint; cache on the position row.
            3. Submit a closing order via :class:`ClobClientWrapper`
               (GTC, full size, at midpoint).
            4. If the order is on the exchange (or in dry-run), mark the
               position closed in the DB. If the order failed, leave it
               open so the operator can retry.

        Args:
            position_id: The position row id to close.

        Returns:
            A :class:`CloseResult` describing the outcome.
        """
        view = await self.get_position_view(position_id)
        if view is None:
            return CloseResult(
                position_id=position_id,
                success=False,
                error_message=f"position {position_id} not found or already closed",
            )

        # 1. Refresh the midpoint. Failure here is non-fatal — the
        #    close order will use the last cached price.
        mid = await self._fetch_and_update_current_price(view)
        exit_price = mid if mid is not None else view.current_price

        if exit_price is None:
            return CloseResult(
                position_id=position_id,
                success=False,
                error_message=(
                    "no current price available (midpoint fetch failed and "
                    "no cached price on the position)"
                ),
            )

        # 2. Submit the closing order. Wrap sync CLOB call in to_thread.
        close_side = _CLOSE_SIDE[view.side]
        try:
            order_result = await asyncio.to_thread(
                self._clob.place_limit_order,
                view.token_id,
                exit_price,
                view.size,
                close_side,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "Operator: CLOB place_limit_order raised for position %d: %s",
                position_id,
                exc,
            )
            return CloseResult(
                position_id=position_id,
                success=False,
                error_message=f"order submission raised: {exc}",
                exit_price=exit_price,
            )

        # 3. Decide whether to mark closed based on the order status.
        if order_result.status not in _SUCCESS_STATUSES:
            return CloseResult(
                position_id=position_id,
                success=False,
                order_id=order_result.order_id,
                status=order_result.status,
                error_message=f"order status: {order_result.status}",
                exit_price=exit_price,
            )

        # 4. Mark closed (in dry-run the order is a no-op but the position
        #    is still marked closed so the operator UI stops showing it).
        conn = await async_connection.get_async_connection()
        try:
            await queries_async.close_position_async(conn, position_id, exit_price)
        finally:
            await conn.close()

        return CloseResult(
            position_id=position_id,
            success=True,
            order_id=order_result.order_id,
            status=order_result.status,
            exit_price=exit_price,
        )

    async def close_all_positions(self) -> CloseResults:
        """Close every open position. One failure does not abort the batch.

        Returns:
            A :class:`CloseResults` aggregating the per-position outcomes.
        """
        positions = await self.list_open_positions()
        results: list[CloseResult] = []
        for p in positions:
            try:
                results.append(await self.close_position_manual(p.id))
            except Exception as exc:  # noqa: BLE001
                # Defensive: an unhandled exception in close_position_manual
                # is unexpected (it returns CloseResult on error), but if
                # one slips through we still want to continue with the rest.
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
        :meth:`PositionView.is_profitable` with the threshold from
        ``Settings.exit_.price_target_delta`` (same threshold the
        auto-exit monitor uses — T-010).

        Returns:
            A :class:`CloseResults` aggregating the per-position outcomes.
            Positions that were not profitable are silently skipped and
            do not appear in ``results``.
        """
        threshold = self._settings.exit_.price_target_delta
        positions = await self.list_open_positions()
        profitable = [p for p in positions if p.is_profitable(threshold)]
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


__all__ = ["OperatorService"]
