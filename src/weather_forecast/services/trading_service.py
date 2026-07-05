"""Trading service — event-driven order executor (T-059 multi-leg).

Listens to three event types on the :class:`EventBus` and executes
the corresponding position operations:

- ``position_open_request`` — open a new position (pipeline signal).
- ``position_exit`` — close a position that hit a price target (price
  monitor / close-on-target strategy).
- ``position_close_request`` — close a position manually (operator bot).

All order placement goes through :class:`ClobClientWrapper`; all
persistence goes through the async ``queries`` module.  The service is
the **single process-level owner** of CLOB write operations — no other
module calls ``place_market_order``.

Multi-leg (T-059)
-----------------
A position contains one or more :class:`PositionLeg` rows. The
trading service opens a position with one leg per ``OpenRequest`` —
today every signal from the strategy is a single-leg position, but
the data model supports N-leg positions without a code change. The
service also closes individual legs (on a price-target exit the leg
whose tick triggered the exit is closed, not the whole position).

Lifecycle
---------
The service subclasses :class:`Service` (the process-level async
abstraction) and overrides :meth:`start` / :meth:`stop` directly: it is
a pure event subscriber, so ``start`` subscribes to the bus and marks
``RUNNING``, and ``stop`` unsubscribes and cancels in-flight handler
tasks — there is no long-running ``_run`` task blocking on a gate.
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
from weather_forecast.models.trade import SUCCESS_ORDER_STATUSES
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
    """Payload for ``position_open_request`` events.

    A position is opened with one leg per request. For multi-leg
    positions, the strategy would emit one OpenRequest per leg (each
    with the same ``run_id``) and the service would group them under
    a single position via the run correlation. Today every signal is
    a single-leg position; the API permits more.
    """

    run_id: str = Field(min_length=1)
    condition_id: str = Field(min_length=1)
    token_id: str = Field(min_length=1)
    side: Literal["BUY_YES", "BUY_NO"]
    price: float = Field(ge=0.01, le=0.99)
    forecast_prob: float = Field(ge=0.0, le=1.0)
    market_price: float = Field(ge=0.01, le=0.99)
    kelly_fraction: float = Field(ge=0.0)
    category: str | None = None


class ExitRequest(BaseModel):
    """Payload for ``position_exit`` events.

    The ``position_id`` is the aggregate position; ``leg_id`` is the
    specific leg whose tick triggered the exit. Closing one leg
    decrements the position's open-leg count.
    """

    position_id: int = Field(gt=0)
    leg_id: int = Field(gt=0)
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
# Outbound event payloads
# ---------------------------------------------------------------------------


class PositionOpenedEvent(BaseModel):
    """Payload for ``position_opened`` events."""

    position_id: int = Field(gt=0)
    leg_id: int = Field(gt=0)
    token_id: str = Field(min_length=1)
    condition_id: str = Field(min_length=1)
    entry_price: float = Field(ge=0.01, le=0.99)
    size: float = Field(gt=0.0)
    direction: str
    target_delta: float = Field(ge=0.0, le=1.0)
    stop_loss_delta: float = Field(ge=0.0, le=1.0)


class PositionClosedEvent(BaseModel):
    """Payload for ``position_closed`` events.

    Emitted when a position is fully closed (all legs closed) or when
    the operator manually closes a position. The bus consumer (the
    position watcher) uses this to refresh its watch list.
    """

    position_id: int = Field(gt=0)
    token_id: str = Field(min_length=1)
    condition_id: str = Field(min_length=1)


# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------


class TradingServiceConfig(BaseSettings):
    """Configuration for the trading service.

    Attributes:
        target_delta: Default take-profit delta for positions opened
            by this service.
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
    """Event-driven position executor.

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
        # fee rate and the leg rows will have NULL fee columns. The
        # real wiring in :mod:`weather_forecast.main` always passes
        # ``settings.fees``.
        self._fees = fees
        self._pending_tasks: set[asyncio.Task[None]] = set()

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    async def start(self) -> None:
        """Subscribe to bus events and mark running."""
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
    # Open path
    # ------------------------------------------------------------------

    async def _handle_open(self, req: OpenRequest) -> None:
        """Open a new position (single leg per request)."""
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

        # BUY_NO buys the NO token with USDC (same CLOB operation as BUY_YES).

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

            # ---- Idempotency check (same token already has an open leg?) ----
            existing = await queries_async.get_open_position_for_market_async(
                conn,
                req.condition_id,
                req.token_id,
            )
            if existing:
                logger.info(
                    "TradingService: skip open for condition=%s token=%s (leg %d already open)",
                    req.condition_id[:8],
                    req.token_id[:8],
                    existing["id"],
                )
                return

            # ---- Place the order ----
            fee_rate = (
                resolve_fee_rate(req.category, self._fees) if self._fees is not None else None
            )
            result = await self._place_order(
                req.token_id, req.price, size, req.side, fee_rate=fee_rate
            )
            if result is None:
                return

            # ---- Insert position aggregate + leg row ----
            # The open-leg fee goes onto the leg row as the initial
            # ``fees_paid`` (close-leg fee is added at close time by
            # :meth:`_record_close_leg`).
            direction: Literal["YES", "NO"] = "YES" if req.side == "BUY_YES" else "NO"
            try:
                position_id = await queries_async.insert_position_async(
                    conn,
                    {
                        "run_id": req.run_id,
                        "status": "open",
                        "target_delta": self._config.target_delta,
                        "stop_loss_delta": self._config.stop_loss_delta,
                    },
                )
                leg_id = await queries_async.insert_position_leg_async(
                    conn,
                    {
                        "position_id": position_id,
                        "condition_id": req.condition_id,
                        "token_id": req.token_id,
                        "direction": direction,
                        "entry_price": req.price,
                        "current_price": req.price,
                        "size": size,
                        "status": "open",
                        "fee_rate": result.fee_rate,
                        "fees_paid": result.fee_amount,
                        "order_id": result.order_id,
                    },
                )
            except Exception as exc:
                logger.exception(
                    "TradingService: DB insert failed for open token=%s: %s",
                    req.token_id[:8],
                    exc,
                )
                return

            logger.info(
                "TradingService: opened position id=%d leg=%d token=%s price=%.2f size=%.2f",
                position_id,
                leg_id,
                req.token_id[:8],
                req.price,
                size,
            )
            self._bus.emit(
                _EVENT_OPENED,
                {
                    "position_id": position_id,
                    "leg_id": leg_id,
                    "token_id": req.token_id,
                    "condition_id": req.condition_id,
                    "entry_price": req.price,
                    "size": size,
                    "direction": direction,
                    "target_delta": self._config.target_delta,
                    "stop_loss_delta": self._config.stop_loss_delta,
                },
            )
        finally:
            await conn.close()

    # ------------------------------------------------------------------
    # Exit and close paths
    # ------------------------------------------------------------------

    async def _handle_exit(self, req: ExitRequest) -> None:
        """Close the leg whose tick tripped the auto-exit (T-059)."""
        conn = await get_async_connection()
        try:
            row = await self._load_leg(conn, req.leg_id)
            if row is None:
                return
            if row["position_id"] != req.position_id:
                logger.warning(
                    "TradingService: leg %d does not belong to position %d",
                    req.leg_id,
                    req.position_id,
                )
                return
            if row["status"] != "open":
                logger.warning(
                    "TradingService: leg %d is not open (status=%s)",
                    req.leg_id,
                    row["status"],
                )
                return

            # Auto-exit sells the leg (we always BUY to open).
            result = await self._place_order(
                req.token_id, req.exit_price, row["size"], "SELL", fee_rate=row.get("fee_rate")
            )
            if result is None:
                return

            close_fee = self._close_fee_for_leg(row, req.exit_price)
            await self._record_close_leg(
                conn,
                req.position_id,
                req.leg_id,
                req.exit_price,
                req.token_id,
                row["condition_id"],
                close_fee,
            )
        finally:
            await conn.close()

    async def _handle_close(self, req: CloseRequest) -> None:
        """Close every open leg of a position manually.

        For a single-leg position this closes the one leg. For a
        multi-leg position all open legs are closed at their own
        current midpoints. Failures on individual legs are reported
        via the log but do not abort the others.
        """
        conn = await get_async_connection()
        try:
            rows = await self._load_open_legs(conn, req.position_id)
            if not rows:
                logger.warning(
                    "TradingService: position %d has no open legs (or does not exist)",
                    req.position_id,
                )
                return

            any_success = False
            for row in rows:
                exit_price = await self._resolve_exit_price(row)
                if exit_price is None:
                    continue
                result = await self._place_order(
                    row["token_id"], exit_price, row["size"], "SELL", fee_rate=row.get("fee_rate")
                )
                if result is None:
                    continue
                close_fee = self._close_fee_for_leg(row, exit_price)
                await self._record_close_leg(
                    conn,
                    req.position_id,
                    row["id"],
                    exit_price,
                    row["token_id"],
                    row["condition_id"],
                    close_fee,
                )
                any_success = True
            del any_success  # success tracked via the DB; the bus emit is below
        finally:
            await conn.close()

    # ------------------------------------------------------------------
    # Shared helpers
    # ------------------------------------------------------------------

    async def _place_order(
        self,
        token_id: str,
        price: float,
        amount: float,
        side: str,
        *,
        fee_rate: float | None = None,
    ) -> Any | None:
        """Place a market order via the CLOB wrapper.

        Returns the :class:`OrderResult` on success, or ``None`` if
        the order failed / was rejected. ``fee_rate`` is forwarded to
        the CLOB wrapper so the result carries the taker-fee estimate
        that downstream code persists on the leg row.

        ``amount`` follows market-order semantics:
            - BUY (BUY_YES / BUY_NO): USDC to spend.
            - SELL (closes): shares to sell.
        """
        from weather_forecast.models.trade import OrderResult

        try:
            result: OrderResult = await asyncio.to_thread(
                self._clob.place_market_order,
                token_id,
                amount,
                side,
                fee_rate=fee_rate,
                price=price,
            )
        except Exception as exc:
            logger.exception(
                "TradingService: place_market_order raised for token=%s: %s",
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

    async def _load_leg(
        self,
        conn: AsyncConnection,
        leg_id: int,
    ) -> dict[str, Any] | None:
        """Load a single leg row by id."""
        cursor = await conn.execute(
            "SELECT * FROM position_legs WHERE id = ?",
            (leg_id,),
        )
        row = await cursor.fetchone()
        if row is None:
            return None
        if isinstance(row, dict):
            return row
        return dict(row)

    async def _load_open_legs(
        self,
        conn: AsyncConnection,
        position_id: int,
    ) -> list[dict[str, Any]]:
        """Load all open legs for a position, ordered by leg id."""
        cursor = await conn.execute(
            """
            SELECT * FROM position_legs
            WHERE position_id = ? AND status = 'open'
            ORDER BY id ASC
            """,
            (position_id,),
        )
        rows = await cursor.fetchall()
        out: list[dict[str, Any]] = []
        for row in rows:
            if isinstance(row, dict):
                out.append(row)
            else:
                out.append(dict(row))
        return out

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
        cached = row.get("current_price")
        if cached is not None:
            return float(cached)
        return None

    async def _record_close_leg(
        self,
        conn: AsyncConnection,
        position_id: int,
        leg_id: int,
        exit_price: float,
        token_id: str,
        condition_id: str,
        close_fee: float = 0.0,
    ) -> None:
        """Mark a leg closed; if all legs closed, close the position aggregate.

        The ``close_fee`` is added to ``position_legs.fees_paid``
        atomically with the close (open-leg fee was already persisted
        when the leg was opened). After closing, we ask
        ``maybe_close_position_async`` to mark the aggregate closed
        iff every leg is closed.
        """
        try:
            await queries_async.close_leg_async(conn, leg_id, exit_price, additional_fees=close_fee)
        except Exception as exc:
            logger.exception(
                "TradingService: failed to close leg %d (position %d): %s",
                leg_id,
                position_id,
                exc,
            )
            return

        try:
            await queries_async.maybe_close_position_async(conn, position_id)
        except Exception as exc:
            logger.exception(
                "TradingService: maybe_close_position failed for %d: %s",
                position_id,
                exc,
            )

        logger.info(
            "TradingService: closed leg %d (position %d) at %.4f (close_fee=%.4f)",
            leg_id,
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

    @staticmethod
    def _close_fee_for_leg(row: dict[str, Any], exit_price: float) -> float:
        """Compute the close-leg fee (USDC) for a leg close."""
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
