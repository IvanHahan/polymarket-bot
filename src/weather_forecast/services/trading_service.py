"""Trading service — event-driven order executor.

Listens to two event types on the :class:`EventBus` and executes the
corresponding position operations:

- ``position_open_request`` — open a new position (pipeline signal).
  The request carries one or more legs with ratios; the service spreads
  its ``position_budget`` across the ratios and BUYS each leg with USDC.
- ``position_close`` — close a position. Emitted by the WebSocket price
  monitor (auto take-profit / stop-loss) and any manual initiator. The
  service closes **every** open leg of the position.

All order placement goes through :class:`ClobClientWrapper`; all
persistence goes through the async ``queries`` module.  The service is
the **single process-level owner** of CLOB write operations — no other
module calls ``place_market_order``.

Money model
-----------
The open path is denominated entirely in USDC: a leg stores
``cost_usdc`` (what was spent) and ``entry_price`` (per-share fill).
The token count ("shares") is **never persisted** — it is derived as
``cost_usdc / entry_price`` only inside the close path, because that is
the one place the CLOB demands a token quantity (the SELL amount).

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
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, Field
from pydantic_settings import BaseSettings, SettingsConfigDict

from weather_forecast.db import position_lock
from weather_forecast.db.async_connection import db_connection
from weather_forecast.db.position_crud import LegCreate, PositionCrud
from weather_forecast.engine.fees import FeesConfig, compute_taker_fee, resolve_fee_rate
from weather_forecast.events import EventType, Listener, get_bus
from weather_forecast.models.position import CloseReason, PositionLeg
from weather_forecast.models.trade import SUCCESS_ORDER_STATUSES
from weather_forecast.services.pnl_cache import PnlCache
from weather_forecast.services.service import Service, ServiceStatus
from weather_forecast.engine.pricing import is_plausible_mark_for_entry

if TYPE_CHECKING:
    from redis.asyncio import Redis

    from weather_forecast.db.async_connection import AsyncConnection
    from weather_forecast.db.position_lock import PositionLock
    from weather_forecast.services.postgres_service import PostgresService
    from weather_forecast.trader.clob import ClobClientWrapper

from loguru import logger

# ---------------------------------------------------------------------------
# Event payload models
# ---------------------------------------------------------------------------


class OpenLeg(BaseModel):
    """One leg of an open request — a single BUY of one token.

    ``ratio`` is this leg's share of the service's ``position_budget``
    (e.g. 0.25 means spend 25% of the budget on this leg). The service
    converts ratios to USDC; no share count crosses this boundary.

    Attributes:
        condition_id: Polymarket market this leg is on.
        token_id: The YES or NO token to buy.
        side: ``BUY_YES`` or ``BUY_NO`` (both are CLOB BUYs denominated in USDC).
        price: Target / estimated fill price for the leg.
        ratio: Fraction of ``position_budget`` to spend on this leg (0, 1].
        forecast_prob: Audit-only model probability for the traded side.
        market_price: Audit-only side midpoint at signal time.
    """

    condition_id: str = Field(min_length=1)
    token_id: str = Field(min_length=1)
    side: Literal["BUY_YES", "BUY_NO"]
    price: float = Field(ge=0.01, le=0.99)
    ratio: float = Field(gt=0.0, le=1.0)
    forecast_prob: float | None = Field(default=None, ge=0.0, le=1.0)
    market_price: float | None = Field(default=None, ge=0.0, le=1.0)
    market_question: str | None = None


class OpenRequest(BaseModel):
    """Payload for ``position_open_request`` events.

    A position is opened with one or more legs. The service owns
    ``position_budget``; each leg spends ``ratio * position_budget``
    USDC. The strategy decides the ratios; the service decides the
    money.
    """

    run_id: str = Field(min_length=1)
    legs: list[OpenLeg] = Field(min_length=1)
    category: str | None = None


class CloseRequest(BaseModel):
    """Payload for ``position_close`` events.

    Carries the ``position_id``; the service closes **every** open
    leg of that position (selling the tokens held on each). Used by both
    the WebSocket monitor's auto take-profit/stop-loss and any manual
    close initiator. The optional ``reason`` is persisted on the position
    aggregate so Telegram messages and operator UIs can explain the
    close trigger.

    Attributes:
        signal_price: The leg price that satisfied the take-profit /
            stop-loss check on the price monitor's side, or ``None``
            for a manual close. This is necessarily a *different*
            price snapshot than the one recorded at close time (live:
            the CLOB fill price; dry-run: a book-derived estimate) —
            the gap between the two is logged so a "take profit" close
            that realizes a loss is diagnosable from the logs.
    """

    position_id: int = Field(gt=0)
    reason: CloseReason | None = None
    signal_price: float | None = None


# ---------------------------------------------------------------------------
# Outbound event payloads
# ---------------------------------------------------------------------------


class PositionOpenedEvent(BaseModel):
    """Payload for ``position_opened`` events.

    Notifies the position watcher that a position (with one or more
    legs) is now open and should be watched. The watcher only needs the
    ``position_id`` (it reloads from the DB); the rest is informational.
    """

    position_id: int = Field(gt=0)


class PositionClosedEvent(BaseModel):
    """Payload for ``position_closed`` events.

    Emitted when a position's legs have been closed. The bus consumer
    (the position watcher) uses this to refresh its watch list.
    """

    position_id: int = Field(gt=0)
    reason: CloseReason | None = None
    token_id: str | None = None
    condition_id: str | None = None


# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------


class TradingServiceConfig(BaseSettings):
    """Configuration for the trading service.

    Attributes:
        min_edge: Minimum edge threshold for placing a trade (forecast
            probability vs market price). The strategy reads this via
            ``settings.trading.min_edge`` and passes it to
            :func:`weather_forecast.engine.edge.detect_edge`.
        kelly_fraction: Kelly-criterion safety multiplier. The strategy
            reads this via ``settings.trading.kelly_fraction`` and passes
            it to :func:`weather_forecast.trader.sizing.compute_kelly_fraction`;
            the resulting fraction becomes the leg's ``ratio`` on the bus
            payload, and the TradingService multiplies by ``position_budget``
            to get the USDC amount.
        min_liquidity: Minimum order book liquidity (USDC) required to
            consider a market tradeable. The strategy reads this via
            ``settings.trading.min_liquidity`` when filtering markets.
        target_delta: Default take-profit delta for positions opened
            by this service.
        stop_loss_delta: Default stop-loss delta for positions opened
            by this service.
        position_budget: Bankroll used to size each position (USD).
        max_open_positions: Maximum number of concurrently open positions.
    """

    model_config = SettingsConfigDict(extra="ignore", env_prefix="TRADING__")

    min_edge: float = Field(default=0.08, ge=0.0, le=1.0)
    kelly_fraction: float = Field(default=0.25, ge=0.0, le=1.0)
    min_liquidity: float = Field(default=500.0, ge=0.0)
    target_delta: float = Field(default=0.20, ge=0.0, le=1.0)
    stop_loss_delta: float = Field(default=0.20, ge=0.0, le=1.0)
    position_budget: float = Field(default=50.0, gt=0.0)
    max_open_positions: int = Field(default=5, gt=0)
    fees: FeesConfig = Field(default_factory=FeesConfig)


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
        redis: The shared async Redis client. Used to
            serialise close flows across processes via
            :mod:`weather_forecast.db.position_lock`. When
            ``None`` (test default) the service falls back
            to a no-op lock — the in-process asyncio bus
            is already a single-writer, so the cross-process
            protection is not needed for unit tests.
        pnl_cache: The :class:`PnlCache` used to clear
            cached midpoint prices when a leg is closed
            (so the operator's next refresh doesn't show
            stale data). ``None`` in unit tests.
        postgres: The shared :class:`~weather_forecast.services.postgres_service.PostgresService`,
            passed to :func:`~weather_forecast.db.async_connection.db_connection`
            by every DB call below. ``None`` in unit tests and for
            the sqlite dev/test path — those fall back to the
            un-pooled connect-per-call path.
    """

    def __init__(
        self,
        config: TradingServiceConfig,
        clob: ClobClientWrapper,
        *,
        redis: Redis | None = None,
        pnl_cache: PnlCache | None = None,
        postgres: PostgresService | None = None,
    ) -> None:
        super().__init__("trading", "Trading Service")
        self._config = config
        self._bus = get_bus()
        self._clob = clob
        # The fee schedule is owned by ``TradingServiceConfig.fees``.
        # When unset (the default for tests that do not care about fee
        # accounting) every order is placed without a fee rate and
        # the leg rows will have NULL fee columns.
        self._fees = config.fees
        self._listeners: list[Listener] = []
        self._pending_tasks: set[asyncio.Task[None]] = set()
        self._open_lock = asyncio.Lock()
        self._redis = redis
        self._pnl_cache = pnl_cache
        self._postgres = postgres

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    async def start(self) -> None:
        """Subscribe to bus events and mark running."""
        if self._status in (ServiceStatus.RUNNING, ServiceStatus.STARTING):
            return
        self._mark_starting()
        self._bus.set_loop()
        self._listeners = [
            self._bus.add_listener(
                "Trading Service", EventType.POSITION_OPEN_REQUEST, self._on_open_request
            ),
            self._bus.add_listener(
                "Trading Service", EventType.POSITION_CLOSE, self._on_close_request
            ),
        ]
        self._mark_running()
        logger.info("TradingService: subscribed and running")

    async def stop(self) -> None:
        """Unsubscribe from bus events and cancel in-flight handlers."""
        if self._status in (ServiceStatus.STOPPED, ServiceStatus.PAUSED):
            return
        for listener in self._listeners:
            self._bus.remove_listener(listener)
        self._listeners.clear()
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
            logger.warning("TradingService: invalid open request: {}", exc)
            return
        await self._handle_open(req)

    async def _on_close_request(self, payload: Any) -> None:
        self._track_current_task()
        try:
            req = CloseRequest(**payload)
        except Exception as exc:
            logger.warning("TradingService: invalid close request: {}", exc)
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
        """Open a new position with one or more legs (USDC in, no shares).

        Each leg spends ``ratio * position_budget`` USDC. The position
        budget is the only cap — there is no separate per-position limit
        to scale against.

        Concurrency: a per-instance lock serialises open requests so the
        max-open-positions check (count-then-insert) is atomic. Without
        it concurrent signals from the same strategy run all see the
        same ``open_count`` and all proceed past the gate.
        """
        async with self._open_lock:
            await self._handle_open_locked(req)

    async def _handle_open_locked(self, req: OpenRequest) -> None:
        """Locked body of :meth:`_handle_open`."""
        ratio_sum = sum(leg.ratio for leg in req.legs)
        if ratio_sum <= 0:
            logger.info("TradingService: skip open run={} (all ratios <= 0)", req.run_id[:8])
            return

        async with db_connection(self._postgres) as conn:
            crud = PositionCrud(conn)
            # ---- Max open positions check ----
            open_count = await crud.count_open()
            if open_count >= self._config.max_open_positions:
                logger.info(
                    "TradingService: skip open run={} (open positions {} >= max {})",
                    req.run_id[:8],
                    open_count,
                    self._config.max_open_positions,
                )
                return

            # ---- Idempotency: drop legs whose token already has an open leg ----
            # This DB-state check is also what makes redelivery of the same
            # POSITION_OPEN_REQUEST safe under the Redis-backed bus's
            # at-least-once delivery (see weather_forecast.redis_events):
            # if this request already succeeded once and only the XACK was
            # lost, every leg below is already open and gets dropped, so a
            # replay is a no-op rather than a duplicate BUY. It does NOT
            # protect against a crash between placing the CLOB order and
            # the DB insert below — that gap already existed before Redis
            # (a mid-handler crash today just loses the process, full
            # stop); redelivery makes it reachable via replay too, but
            # closing it is out of scope for this change.
            new_legs: list[OpenLeg] = []
            for leg in req.legs:
                already = await crud.has_open_leg_for_token(leg.condition_id, leg.token_id)
                if already:
                    logger.info(
                        "TradingService: drop leg token={} (already open)",
                        leg.token_id[:8],
                    )
                    continue
                new_legs.append(leg)
            if not new_legs:
                return

            # ---- USDC per leg: ratio * position_budget ----
            fee_rate = (
                resolve_fee_rate(req.category, self._fees) if self._fees is not None else None
            )

            # ---- Place every leg's BUY order first (amounts are USDC) ----
            # (leg, result, cost_usdc, entry_price, shares)
            filled: list[tuple[OpenLeg, Any, float, float, float]] = []
            for leg in new_legs:
                cost_usdc = leg.ratio * self._config.position_budget
                if cost_usdc <= 0:
                    continue
                result = await self._place_order(
                    leg.token_id, leg.price, cost_usdc, leg.side, fee_rate=fee_rate
                )
                if result is None:
                    continue
                entry_price = result.price
                if entry_price is None or not (0.01 <= entry_price <= 0.99):
                    entry_price = leg.price
                # Shares held: from the exchange fill in live mode, or
                # estimated from USDC / entry_price in dry-run (filled_amount=0).
                if result.filled_amount and result.filled_amount > 0:
                    shares = float(result.filled_amount)
                elif entry_price > 0:
                    shares = cost_usdc / entry_price
                else:
                    shares = 0.0
                if shares <= 0:
                    logger.warning(
                        "TradingService: could not derive shares for token={} (cost={:.2f}, entry={:.4f})",
                        leg.token_id[:8],
                        cost_usdc,
                        entry_price,
                    )
                    continue
                filled.append((leg, result, cost_usdc, entry_price, shares))
            if not filled:
                return

            # ---- Build typed leg data from filled orders ----
            legs_data: list[LegCreate] = []
            for leg, result, cost_usdc, entry_price, shares in filled:
                direction: Literal["YES", "NO"] = "YES" if leg.side == "BUY_YES" else "NO"
                legs_data.append(
                    LegCreate(
                        condition_id=leg.condition_id,
                        token_id=leg.token_id,
                        direction=direction,
                        entry_price=entry_price,
                        current_price=entry_price,
                        cost_usdc=cost_usdc,
                        shares=shares,
                        fee_rate=result.fee_rate,
                        fees_paid=result.fee_amount or 0.0,
                        order_id=result.order_id,
                        market_question=leg.market_question,
                    )
                )

            # ---- Insert position with all legs in one call ----
            try:
                position = await crud.create(
                    run_id=req.run_id,
                    target_delta=self._config.target_delta,
                    stop_loss_delta=self._config.stop_loss_delta,
                    legs=legs_data,
                )
            except Exception:
                logger.exception("TradingService: DB insert failed for open run={}", req.run_id[:8])
                return

            logger.info(
                "TradingService: opened position id={} run={} legs={}",
                position.id,
                req.run_id[:8],
                len(legs_data),
            )
            await conn.commit()
            # Awaited (not emit()'s fire-and-forget) so the publish is
            # guaranteed to land before this handler returns — this is
            # money-moving state, not worth the small window emit()
            # trades away for zero call-site churn elsewhere.
            await self._bus.publish(EventType.POSITION_OPENED, {"position_id": position.id})

    # ------------------------------------------------------------------
    # Close path (auto take-profit / stop-loss + manual)
    # ------------------------------------------------------------------

    async def _handle_close(self, req: CloseRequest) -> None:
        """Close every open leg of a position.

        Loads the full :class:`Position` (aggregate + legs) and SELLs
        each open leg's recorded ``shares`` at the current midpoint.
        Failures on individual legs are logged but do not abort the
        others. After all legs are closed the position aggregate is
        marked closed.

        The entire close flow is wrapped in a Redis-backed
        per-position lock so the
        :class:`~weather_forecast.services.position_resolver.PositionResolverService`
        cannot race the trading service on the same parent row
        (the legacy "UPDATE legs then UPDATE positions" dance
        forms a deadlock cycle on PostgreSQL when both writers
        hold the parent's FK lock in opposite orders). The lock
        is held across the CLOB orders and the DB writes so the
        resolver cannot interleave between legs.

        Idempotency: the ``open_legs`` check below (empty -> return)
        is what makes redelivery of the same ``position_close`` event
        safe under the event bus's at-least-once delivery — a replay
        after every leg is already closed is a no-op, not a duplicate
        SELL. Same caveat as the open path: a crash between placing a
        SELL and recording it is a pre-existing gap, not introduced
        by this change.
        """
        lock: PositionLock | None = None
        async with db_connection(self._postgres) as conn:
            crud = PositionCrud(conn)
            position = await crud.get_by_id(req.position_id)
            if position is None:
                logger.warning(
                    "TradingService: position {} does not exist",
                    req.position_id,
                )
                return
            open_legs = [leg for leg in position.legs if leg.status == "open"]
            if not open_legs:
                logger.warning(
                    "TradingService: position {} has no open legs",
                    req.position_id,
                )
                return

            if req.reason is not None:
                logger.info(
                    "TradingService: closing position {} reason={} signal_price={} legs={}",
                    req.position_id,
                    req.reason.value,
                    f"{req.signal_price:.4f}" if req.signal_price is not None else "N/A",
                    len(open_legs),
                )

            if self._redis is not None:
                lock = await position_lock.acquire(self._redis, req.position_id)
            try:
                closed_legs: list[tuple[int, float]] = []
                for leg in open_legs:
                    if self._clob.dry_run:
                        exit_price = await self._resolve_exit_price_for_leg(leg)
                        if exit_price is None:
                            continue
                        order_price = exit_price
                    else:
                        order_price = self._order_price_hint(leg)
                        if order_price is None:
                            logger.warning(
                                "TradingService: skip live close leg {} "
                                "(no price hint for market order)",
                                leg.id,
                            )
                            continue

                    result = await self._place_order(
                        leg.token_id, order_price, leg.shares, "SELL", fee_rate=leg.fee_rate
                    )
                    if result is None:
                        continue

                    if self._clob.dry_run:
                        recorded_exit = exit_price
                    else:
                        recorded_exit = self._exit_price_from_order_result(result)
                        if recorded_exit is None:
                            logger.error(
                                "TradingService: live close leg {} missing API fill "
                                "price; leg left open",
                                leg.id,
                            )
                            continue

                    close_fee = self._close_fee_for_leg_for_position(leg, recorded_exit)
                    self._log_close_diagnostics(leg, recorded_exit, close_fee, req)
                    await self._record_close_leg(
                        conn,
                        req.position_id,
                        leg.id,
                        recorded_exit,
                        leg.token_id,
                        leg.condition_id,
                        close_fee,
                        reason=req.reason,
                    )
                    closed_legs.append((leg.id, recorded_exit))

                if closed_legs:
                    avg_exit = sum(p for _, p in closed_legs) / len(closed_legs)
                    logger.info(
                        "TradingService: position {} closed: reason={} legs_closed={}/{} "
                        "avg_exit_price={:.4f}",
                        req.position_id,
                        req.reason.value if req.reason is not None else "manual",
                        len(closed_legs),
                        len(open_legs),
                        avg_exit,
                    )
            finally:
                if lock is not None:
                    await lock.release()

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
            - SELL (closes): token count to sell (derived by the caller
              as ``cost_usdc / entry_price``).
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
                "TradingService: place_market_order raised for token={}: {}",
                token_id[:8],
                exc,
            )
            return None

        if result.status not in SUCCESS_ORDER_STATUSES:
            logger.warning(
                "TradingService: order rejected token={} status={}",
                token_id[:8],
                result.status,
            )
            return None

        return result

    async def _resolve_exit_price_for_leg(self, leg: PositionLeg) -> float | None:
        """Resolve a simulated exit price for **dry-run** closes only.

        Live closes record the exchange fill from
        :meth:`_exit_price_from_order_result` instead — this path must
        not substitute for a real API fill.
        """
        book_mark: float | None = None
        try:
            book_mark = await asyncio.to_thread(self._clob.get_mark_price, leg.token_id)
        except Exception:
            book_mark = None

        candidates: list[tuple[str, float | None]] = [
            ("book", book_mark),
            ("midpoint", await self._safe_midpoint(leg.token_id)),
            ("cached", leg.current_price),
        ]

        for source, price in candidates:
            if price is None:
                continue
            if not (0.01 <= price <= 0.99):
                continue
            if not is_plausible_mark_for_entry(leg.entry_price, price):
                logger.warning(
                    "TradingService: rejecting {} exit price {:.4f} for leg {} "
                    "(entry={:.4f}; implausible for penny/illiquid token)",
                    source,
                    price,
                    leg.id,
                    leg.entry_price,
                )
                continue
            return price
        return None

    @staticmethod
    def _order_price_hint(leg: PositionLeg) -> float | None:
        """Price hint for live market-order fee/slippage — not the recorded exit."""
        if leg.current_price is not None and 0.01 <= leg.current_price <= 0.99:
            return leg.current_price
        if 0.01 <= leg.entry_price <= 0.99:
            return leg.entry_price
        return None

    @staticmethod
    def _exit_price_from_order_result(result: Any) -> float | None:
        """Extract the per-share fill price returned by the CLOB order API."""
        price = getattr(result, "price", None)
        if price is None:
            return None
        try:
            fill_price = float(price)
        except (TypeError, ValueError):
            return None
        if 0.01 <= fill_price <= 0.99:
            return fill_price
        return None

    async def _safe_midpoint(self, token_id: str) -> float | None:
        """Fetch REST midpoint, returning ``None`` on any failure."""
        try:
            return await asyncio.to_thread(self._clob.get_midpoint_price, token_id)
        except Exception:
            return None

    @staticmethod
    def _log_close_diagnostics(
        leg: PositionLeg,
        exit_price: float,
        close_fee: float,
        req: CloseRequest,
    ) -> None:
        """Log the signal-to-execution price drift for an auto-close.

        ``req.signal_price`` (set only for the price monitor's auto
        take-profit/stop-loss path) is the price that satisfied the
        exit check; ``exit_price`` is the recorded close price (live:
        the CLOB fill; dry-run: a book-derived estimate) — the two can
        legitimately differ because a market order fills at whatever
        the book looks like *now*, not at signal time.
        """
        reason_str = req.reason.value if req.reason is not None else "manual"
        if req.signal_price is not None:
            drift = exit_price - req.signal_price
            logger.info(
                "TradingService: leg {} {} close: signal_price={:.4f} exit_price={:.4f} "
                "drift={:+.4f} entry_price={:.4f}",
                leg.id,
                reason_str,
                req.signal_price,
                exit_price,
                drift,
                leg.entry_price,
            )
        else:
            logger.info(
                "TradingService: leg {} {} close: exit_price={:.4f} entry_price={:.4f}",
                leg.id,
                reason_str,
                exit_price,
                leg.entry_price,
            )

        closed_leg = leg.model_copy(
            update={
                "exit_price": exit_price,
                "status": "closed",
                "fees_paid": leg.fees_paid + close_fee,
            }
        )
        net_pnl = closed_leg.net_pnl
        if net_pnl is not None and req.reason == CloseReason.TAKE_PROFIT and net_pnl < 0:
            logger.warning(
                "TradingService: leg {} {} close: realized net P&L is negative ({:.4f}) "
                "-- signal price ({:.4f}) likely reverted before execution",
                leg.id,
                reason_str,
                net_pnl,
                req.signal_price,
            )
        elif net_pnl is not None and req.reason == CloseReason.STOP_LOSS and net_pnl > 0:
            logger.warning(
                "TradingService: leg {} {} close: realized net P&L is positive ({:.4f}) "
                "-- unexpected for stop-loss",
                leg.id,
                reason_str,
                net_pnl,
            )

    async def _record_close_leg(
        self,
        conn: AsyncConnection,
        position_id: int,
        leg_id: int,
        exit_price: float,
        token_id: str,
        condition_id: str,
        close_fee: float = 0.0,
        *,
        reason: CloseReason | None = None,
    ) -> None:
        """Mark a leg closed; if all legs closed, close the position aggregate.

        The ``close_fee`` is added to ``position_legs.fees_paid``
        atomically with the close (open-leg fee was already persisted
        when the leg was opened). After closing, we ask
        ``maybe_close_position_async`` to mark the aggregate closed
        iff every leg is closed.
        """
        crud = PositionCrud(conn)
        try:
            await crud.close_leg(leg_id, exit_price, additional_fees=close_fee)
        except Exception as exc:
            logger.exception(
                "TradingService: failed to close leg {} (position {}): {}",
                leg_id,
                position_id,
                exc,
            )
            return

        try:
            await crud.maybe_close(position_id, reason=reason)
        except Exception as exc:
            logger.exception(
                "TradingService: maybe_close_position failed for {}: {}",
                position_id,
                exc,
            )

        logger.info(
            "TradingService: closed leg {} (position {}) at {:.4f} (close_fee={:.4f})",
            leg_id,
            position_id,
            exit_price,
            close_fee,
        )
        await conn.commit()
        # Drop the cached midpoint so the next refresh doesn't
        # show stale data. The DB's ``exit_price`` is now the
        # source of truth for this leg; Redis is no longer used.
        if self._pnl_cache is not None:
            await self._pnl_cache.clear(leg_id)
        # Awaited for the same reason as the POSITION_OPENED publish above.
        await self._bus.publish(
            EventType.POSITION_CLOSED,
            PositionClosedEvent(
                position_id=position_id,
                reason=reason,
                token_id=token_id,
                condition_id=condition_id,
            ).model_dump(),
        )

    @staticmethod
    def _close_fee_for_leg_for_position(leg: PositionLeg, exit_price: float) -> float:
        """Compute the close-leg fee (USDC) for a leg close.

        The fee formula is share-based (``C * rate * p * (1-p)``); the
        share count is read from the leg (recorded at open).
        """
        if leg.fee_rate is None:
            return 0.0
        return compute_taker_fee(leg.shares, exit_price, leg.fee_rate)

    async def _cancel_pending(self) -> None:
        """Cancel all in-flight handler tasks and wait for them to finish."""
        if not self._pending_tasks:
            return
        for t in self._pending_tasks:
            t.cancel()
        await asyncio.gather(*self._pending_tasks, return_exceptions=True)


__all__ = [
    "CloseRequest",
    "OpenLeg",
    "OpenRequest",
    "PositionClosedEvent",
    "PositionOpenedEvent",
    "TradingService",
    "TradingServiceConfig",
]
