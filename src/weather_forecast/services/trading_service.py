"""Trading service — event-driven order executor.

Listens to three event types on the :class:`EventBus` and executes
the corresponding trade operations:

- ``position_open_request`` — open a new position (pipeline signal).
- ``position_exit`` — close a position that hit a price target (price
  monitor / close-on-target strategy).
- ``position_close_request`` — close a position manually (operator bot).

All order placement goes through :class:`ClobClientWrapper`; all
persistence goes through the async ``queries`` module.  The service is
the **single process-level owner** of CLOB write operations — no other
module calls ``place_limit_order``.

Lifecycle
---------
The service subclasses :class:`Service` (the process-level async
abstraction) and overrides :meth:`start` / :meth:`stop` directly: it is
a pure event subscriber, so ``start`` subscribes to the bus and marks
``RUNNING``, and ``stop`` unsubscribes and cancels in-flight handler
tasks — there is no long-running ``_run`` task blocking on a gate.

Each bus handler is an async function registered directly with the
:class:`EventBus`. The bus schedules the handler as a task on the
main event loop; the handler tracks itself in ``_pending_tasks`` for
graceful shutdown.
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, Field
from pydantic_settings import BaseSettings, SettingsConfigDict

from weather_forecast.db import queries_async
from weather_forecast.db.async_connection import get_async_connection
from weather_forecast.engine.fees import compute_taker_fee, resolve_fee_rate
from weather_forecast.events import get_bus
from weather_forecast.models.trade import CLOSE_SIDE_MAP, SUCCESS_ORDER_STATUSES
from weather_forecast.services.service import Service, ServiceStatus

if TYPE_CHECKING:
    from weather_forecast.config import FeesConfig
    from weather_forecast.db.async_connection import AsyncConnection
    from weather_forecast.trader.clob import ClobClientWrapper

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Event payload models
# ---------------------------------------------------------------------------


class OpenRequest(BaseModel):
    """Payload for ``position_open_request`` events."""

    run_id: str = Field(min_length=1)
    condition_id: str = Field(min_length=1)
    token_id: str = Field(min_length=1)
    side: Literal["BUY_YES", "BUY_NO"]
    price: float = Field(ge=0.01, le=0.99)
    forecast_prob: float = Field(ge=0.0, le=1.0)
    market_price: float = Field(ge=0.01, le=0.99)
    kelly_fraction: float = Field(ge=0.0)
    market_question: str | None = None
    category: str | None = None  # Polymarket category for fee lookup


class ExitRequest(BaseModel):
    """Payload for ``position_exit`` events."""

    position_id: int = Field(gt=0)
    token_id: str = Field(min_length=1)
    exit_price: float = Field(ge=0.01, le=0.99)


class CloseRequest(BaseModel):
    """Payload for ``position_close_request`` events."""

    position_id: int = Field(gt=0)


# ---------------------------------------------------------------------------
# Event type constants
# ---------------------------------------------------------------------------

_EVENT_OPEN = "position_open_request"
_EVENT_EXIT = "position_exit"
_EVENT_CLOSE = "position_close_request"
_EVENT_OPENED = "position_opened"
_EVENT_CLOSED = "position_closed"


# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------


class PositionOpenedEvent(BaseModel):
    """Payload for ``position_opened`` events."""

    position_id: int = Field(gt=0)
    token_id: str = Field(min_length=1)
    condition_id: str = Field(min_length=1)
    entry_price: float = Field(ge=0.01, le=0.99)
    size: float = Field(gt=0.0)
    direction: str
    target_delta: float = Field(ge=0.0, le=1.0)
    stop_loss_delta: float = Field(ge=0.0, le=1.0)


class PositionClosedEvent(BaseModel):
    """Payload for ``position_closed`` events."""

    position_id: int = Field(gt=0)
    token_id: str = Field(min_length=1)
    condition_id: str = Field(min_length=1)


class TradingServiceConfig(BaseSettings):
    """Configuration for the trading service.

    Attributes:
        target_delta: Default target delta for positions opened by
            this service (passed to market as the exit condition).
        stop_loss_delta: Default stop-loss delta for positions opened
            by this service.
        position_budget: Bankroll used to size each position (USD).
        max_open_positions: Maximum number of concurrently open positions.
    """

    model_config = SettingsConfigDict(extra="ignore", env_prefix="TRADING_SERVICE__")

    target_delta: float = Field(default=0.20, ge=0.0, le=1.0)
    stop_loss_delta: float = Field(default=0.20, ge=0.0, le=1.0)
    position_budget: float = Field(default=50.0, gt=0.0)
    max_open_positions: int = Field(default=5, gt=0)


# ---------------------------------------------------------------------------
# Service
# ---------------------------------------------------------------------------


class TradingService(Service):
    """Event-driven trade executor.

    Subscribes to three bus event types in :meth:`start` via the
    global :class:`EventBus` singleton (:func:`get_bus`), spawns
    per-event async handlers, and owns the CLOB write path for the
    entire process.

    Args:
        config: Service-specific configuration.
        clob: A configured :class:`ClobClientWrapper` (sync).
    """

    def __init__(
        self,
        config: TradingServiceConfig,
        clob: ClobClientWrapper,
        fees: FeesConfig | None = None,
    ) -> None:
        super().__init__("trading", "Trading Service")
        self._config = config
        self._bus = get_bus()
        self._clob = clob
        # When fees is ``None`` (the default for tests that do not
        # care about fee accounting) every order is placed without a
        # fee rate and the trade rows will have NULL fee columns. The
        # real wiring in :mod:`weather_forecast.main` always passes
        # ``settings.fees``.
        self._fees = fees
        self._pending_tasks: set[asyncio.Task[None]] = set()

    # ------------------------------------------------------------------
    # Lifecycle (overrides the base class — see ADR-008)
    # ------------------------------------------------------------------

    async def start(self) -> None:
        """Subscribe to bus events and mark running.

        Overrides the base class: the trading service is a pure event
        subscriber — handlers fire as tasks when events arrive, so it
        manages its subscription state directly rather than blocking
        a ``_run`` task on a gate.
        """
        if self._status in (ServiceStatus.RUNNING, ServiceStatus.STARTING):
            return
        self._mark_starting()
        self._bus.set_loop()
        self._bus.on(_EVENT_OPEN, self._on_open_request)
        self._bus.on(_EVENT_EXIT, self._on_exit)
        self._bus.on(_EVENT_CLOSE, self._on_close_request)
        self._mark_running()
        logger.info("TradingService: subscribed and running")

    async def stop(self) -> None:
        """Unsubscribe from bus events and cancel in-flight handlers."""
        if self._status in (ServiceStatus.STOPPED, ServiceStatus.PAUSED):
            return
        self._bus.off(_EVENT_OPEN, self._on_open_request)
        self._bus.off(_EVENT_EXIT, self._on_exit)
        self._bus.off(_EVENT_CLOSE, self._on_close_request)
        await self._cancel_pending()
        self._mark_stopped()
        logger.info("TradingService: stopped")

    async def _run(self) -> None:  # pragma: no cover
        """Unused — :meth:`start` and :meth:`stop` are overridden directly."""
        raise NotImplementedError

    # ------------------------------------------------------------------
    # Async handlers (called by bus; scheduled on the main event loop)
    # ------------------------------------------------------------------

    async def _on_open_request(self, payload: Any) -> None:
        self._track_current_task()
        try:
            req = OpenRequest(**payload)
        except Exception as exc:
            logger.warning("TradingService: invalid open request: %s", exc)
            return
        await self._handle_open(req)

    async def _on_exit(self, payload: Any) -> None:
        self._track_current_task()
        try:
            req = ExitRequest(**payload)
        except Exception as exc:
            logger.warning("TradingService: invalid exit request: %s", exc)
            return
        await self._handle_exit(req)

    async def _on_close_request(self, payload: Any) -> None:
        self._track_current_task()
        try:
            req = CloseRequest(**payload)
        except Exception as exc:
            logger.warning("TradingService: invalid close request: %s", exc)
            return
        await self._handle_close(req)

    def _track_current_task(self) -> None:
        """Register the running task in ``_pending_tasks`` for cleanup."""
        task = asyncio.current_task()
        if task is not None:
            self._pending_tasks.add(task)
            task.add_done_callback(self._pending_tasks.discard)

    # ------------------------------------------------------------------
    # Async handlers (the actual business logic)
    # ------------------------------------------------------------------

    async def _handle_open(self, req: OpenRequest) -> None:
        """Open a new position: sizing -> max-open check -> place order -> DB insert."""
        # ---- Position sizing ----
        if req.kelly_fraction <= 0:
            logger.info(
                "TradingService: skip open for condition=%s (kelly_fraction <= 0)",
                req.condition_id[:8],
            )
            return

        raw_size = req.kelly_fraction * self._config.position_budget
        size = min(raw_size, self._config.position_budget)

        if size <= 0:
            logger.info(
                "TradingService: skip open for condition=%s (position size <= 0)",
                req.condition_id[:8],
            )
            return

        conn = await get_async_connection()
        try:
            # ---- Max open positions check ----
            open_count = await queries_async.count_open_positions_async(conn)
            if open_count >= self._config.max_open_positions:
                logger.info(
                    "TradingService: skip open for condition=%s (open positions %d >= max %d)",
                    req.condition_id[:8],
                    open_count,
                    self._config.max_open_positions,
                )
                return

            # ---- Idempotency check ----
            existing = await queries_async.get_open_position_for_market_async(
                conn,
                req.condition_id,
                req.token_id,
            )
            if existing:
                logger.info(
                    "TradingService: skip open for condition=%s token=%s (position %d already open)",
                    req.condition_id[:8],
                    req.token_id[:8],
                    existing["id"],
                )
                return

            # ---- Place order ----
            fee_rate = (
                resolve_fee_rate(req.category, self._fees) if self._fees is not None else None
            )
            result = await self._place_order(
                req.token_id, req.price, size, req.side, fee_rate=fee_rate
            )
            if result is None:
                return

            trade_id = f"{req.run_id}:{req.condition_id}:{req.token_id}:{req.side}"
            trade_side = "BUY" if req.side == "BUY_YES" else "SELL"

            # The open-leg fee goes onto the position row as the
            # initial ``fees_paid`` (close-leg fee is added at close
            # time by :meth:`_record_close`).
            open_fee = result.fee_amount

            try:
                await queries_async.insert_trade_async(
                    conn,
                    {
                        "id": trade_id,
                        "run_id": req.run_id,
                        "condition_id": req.condition_id,
                        "token_id": req.token_id,
                        "side": trade_side,
                        "price": req.price,
                        "size": size,
                        "status": result.status,
                        "order_id": result.order_id,
                        "fee_rate": result.fee_rate,
                    },
                )
                position_id = await queries_async.insert_position_async(
                    conn,
                    {
                        "trade_id": trade_id,
                        "condition_id": req.condition_id,
                        "token_id": req.token_id,
                        "entry_price": req.price,
                        "current_price": req.price,
                        "size": size,
                        "status": "open",
                        "fee_rate": result.fee_rate,
                        "fees_paid": open_fee,
                    },
                )
                logger.info(
                    "TradingService: opened position id=%d token=%s price=%.2f size=%.2f",
                    position_id,
                    req.token_id[:8],
                    req.price,
                    size,
                )
                self._bus.emit(
                    _EVENT_OPENED,
                    {
                        "position_id": position_id,
                        "token_id": req.token_id,
                        "condition_id": req.condition_id,
                        "entry_price": req.price,
                        "size": size,
                        "direction": req.side,
                        "target_delta": self._config.target_delta,
                        "stop_loss_delta": self._config.stop_loss_delta,
                    },
                )
            except Exception as exc:
                logger.exception(
                    "TradingService: DB insert failed for open token=%s: %s",
                    req.token_id[:8],
                    exc,
                )
        finally:
            await conn.close()

    async def _handle_exit(self, req: ExitRequest) -> None:
        """Close a position that hit a price target (auto-exit)."""
        conn = await get_async_connection()
        try:
            row = await self._load_position(conn, req.position_id)
            if row is None:
                return

            close_side = CLOSE_SIDE_MAP[row["trade_side"]]
            result = await self._place_order(req.token_id, req.exit_price, row["size"], close_side)
            if result is None:
                return

            close_fee = self._close_fee(row, req.exit_price)
            await self._record_close(
                conn,
                req.position_id,
                row["trade_id"],
                req.exit_price,
                result.order_id,
                row["token_id"],
                row["condition_id"],
                close_fee,
            )
        finally:
            await conn.close()

    async def _handle_close(self, req: CloseRequest) -> None:
        """Close a position manually (operator bot request)."""
        conn = await get_async_connection()
        try:
            row = await self._load_position(conn, req.position_id)
            if row is None:
                return

            exit_price = await self._resolve_exit_price(row)
            if exit_price is None:
                return

            close_side = CLOSE_SIDE_MAP[row["trade_side"]]
            result = await self._place_order(row["token_id"], exit_price, row["size"], close_side)
            if result is None:
                return

            close_fee = self._close_fee(row, exit_price)
            await self._record_close(
                conn,
                req.position_id,
                row["trade_id"],
                exit_price,
                result.order_id,
                row["token_id"],
                row["condition_id"],
                close_fee,
            )
        finally:
            await conn.close()

    # ------------------------------------------------------------------
    # Shared helpers
    # ------------------------------------------------------------------

    async def _place_order(
        self,
        token_id: str,
        price: float,
        size: float,
        side: str,
        *,
        fee_rate: float | None = None,
    ) -> Any | None:
        """Place a limit order via the CLOB wrapper.

        Returns the :class:`OrderResult` on success, or ``None`` if
        the order failed / was rejected. ``fee_rate`` is forwarded to
        the CLOB wrapper so the result carries the taker-fee estimate
        that downstream code persists on the trade row.
        """
        from weather_forecast.models.trade import OrderResult

        try:
            result: OrderResult = await asyncio.to_thread(
                self._clob.place_limit_order,
                token_id,
                price,
                size,
                side,
                fee_rate=fee_rate,
            )
        except Exception as exc:
            logger.exception(
                "TradingService: place_limit_order raised for token=%s: %s",
                token_id[:8],
                exc,
            )
            return None

        if result.status not in SUCCESS_ORDER_STATUSES:
            logger.warning(
                "TradingService: order rejected token=%s status=%s",
                token_id[:8],
                result.status,
            )
            return None

        return result

    async def _load_position(
        self,
        conn: AsyncConnection,
        position_id: int,
    ) -> dict[str, Any] | None:
        """Load a position with trade side from the DB.

        Args:
            conn: Open async database connection.
            position_id: The position row id.

        Returns the row dict, or ``None`` if not found / not open.
        """
        row = await queries_async.get_position_with_trade_async(conn, position_id)
        if row is None:
            logger.warning("TradingService: position %d not found", position_id)
            return None
        if row["status"] != "open":
            logger.warning(
                "TradingService: position %d is not open (status=%s)",
                position_id,
                row["status"],
            )
            return None
        return row

    async def _resolve_exit_price(self, row: dict[str, Any]) -> float | None:
        """Fetch the current midpoint; fall back to the cached price.

        Returns ``None`` if neither source has a valid price.
        """
        try:
            mid = await asyncio.to_thread(self._clob.get_midpoint_price, row["token_id"])
        except Exception:
            mid = None

        if mid is not None and 0.01 <= mid <= 0.99:
            return mid
        if row.get("current_price") is not None:
            return row["current_price"]  # type: ignore[no-any-return]
        return None

    async def _record_close(
        self,
        conn: AsyncConnection,
        position_id: int,
        trade_id: str,
        exit_price: float,
        order_id: str,
        token_id: str,
        condition_id: str,
        close_fee: float = 0.0,
    ) -> None:
        """Update DB: mark position closed and trade status. Emit ``position_closed``.

        The ``close_fee`` is added to ``positions.fees_paid`` atomically
        with the close (open-leg fee was already persisted when the
        position was opened).
        """
        try:
            await queries_async.close_position_async(
                conn, position_id, exit_price, additional_fees=close_fee
            )
        except Exception as exc:
            logger.exception(
                "TradingService: failed to close position %d: %s",
                position_id,
                exc,
            )
            return

        logger.info(
            "TradingService: closed position %d at %.4f (close_fee=%.4f)",
            position_id,
            exit_price,
            close_fee,
        )
        self._bus.emit(
            _EVENT_CLOSED,
            {
                "position_id": position_id,
                "token_id": token_id,
                "condition_id": condition_id,
            },
        )

        try:
            await queries_async.update_trade_status_async(conn, trade_id, "closed", order_id)
        except Exception as exc:
            logger.exception(
                "TradingService: failed to update trade status for %s: %s",
                trade_id,
                exc,
            )

    @staticmethod
    def _close_fee(row: dict[str, Any], exit_price: float) -> float:
        """Compute the close-leg fee (USDC) for a position close.

        Returns 0.0 for pre-fee-tracking positions (``row["fee_rate"]``
        is ``None``) and 0.0 for zero-rate categories (e.g. geopolitics).
        """
        fee_rate = row.get("fee_rate")
        size = row.get("size")
        if fee_rate is None or size is None:
            return 0.0
        return compute_taker_fee(float(size), exit_price, float(fee_rate))

    async def _cancel_pending(self) -> None:
        """Cancel all in-flight handler tasks and wait for them to finish."""
        if not self._pending_tasks:
            return
        for t in self._pending_tasks:
            t.cancel()
        await asyncio.gather(*self._pending_tasks, return_exceptions=True)


__all__ = [
    "CloseRequest",
    "ExitRequest",
    "OpenRequest",
    "PositionClosedEvent",
    "PositionOpenedEvent",
    "TradingService",
    "TradingServiceConfig",
]
