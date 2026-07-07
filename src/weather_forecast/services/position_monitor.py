"""WebSocket price monitor as a Service (T-049, T-052, T-059).

The bot's long-lived price monitor: subscribes to the Polymarket CLOB
WebSocket for the open positions, and emits a ``position_exit`` event
via the :class:`EventBus` when a position's legs collectively hit the
take-profit or stop-loss threshold.

Lifecycle (T-052 split)
-----------------------
This service owns **the WebSocket lifecycle and the watch list**, both
driven by a single :meth:`PositionMonitorService.refresh` entry point:

- :meth:`start` (overridden) calls :meth:`refresh` once on startup
  (so a restarted process picks up pre-existing open positions from the
  DB) and marks ``RUNNING``. The WebSocket runs as a **sub-task** that
  is only started when the watch list is non-empty; :meth:`stop` stops
  that sub-task.
- :meth:`refresh` reloads the open positions from the DB, rebuilds the
  watch list, subscribes any newly-added condition on an active
  connection, and gates the WS sub-task (starts it when the first
  position appears, stops it when the list empties). A DB error is
  caught and logged — the monitor keeps its existing watch list and
  stays ``RUNNING``.
- The companion :class:`~weather_forecast.services.position_watcher.PositionWatcher`
  subscribes to ``position_opened`` / ``position_closed`` on the bus and
  calls :meth:`refresh` on each — it knows nothing about the DB or the WS.
- When a tick trips an exit, ``_handle_message`` emits ``position_exit``
  on the bus and pops the position inline (prevents repeat signals); the
  next ``refresh`` realigns the watch list with the DB.
- **Shutdown:** :meth:`stop` cancels the WS sub-task and marks stopped.

Multi-leg (T-059)
-----------------
A position contains one or more :class:`PositionLeg` rows. The
monitor subscribes to every leg's ``token_id`` (positions with
multiple legs span multiple WS subscriptions). On each tick the
monitor updates the matching leg's ``current_price`` and evaluates
the position's exit conditions:

- **Take-profit** fires when every open leg has crossed its price
  target AND the position's aggregate net P&L (after estimated
  close fees) is positive.
- **Stop-loss** fires when any open leg has crossed its stop-loss
  threshold. Stop-loss is price-only (cut losses fast).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from typing import Any

import websockets
from loguru import logger
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict
from websockets.exceptions import ConnectionClosed

from weather_forecast.db import async_connection
from weather_forecast.db.position_crud import PositionCrud
from weather_forecast.engine.fees import compute_taker_fee
from weather_forecast.events import EventType, get_bus
from weather_forecast.models.position import Position, PositionLeg
from weather_forecast.services.service import Service, ServiceStatus

# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------


class PriceMonitorConfig(BaseSettings):
    """Configuration for the WebSocket price monitor service.

    The deltas are the fallback values used when (re)building the watch
    list from the DB — the DB row carries no per-position exit config
    (positions are written with the configured default deltas).

    Attributes:
        price_target_delta: The price improvement required to trigger
            a take-profit exit signal (default 0.20, matching
            ``Settings.exit_.price_target_delta``).
        stop_loss_delta: The adverse price move that triggers
            a stop-loss exit signal (default 0.20).
    """

    model_config = SettingsConfigDict(extra="ignore", env_prefix="PRICE_MONITOR__")

    price_target_delta: float = Field(default=0.20, ge=0.0, le=1.0)
    stop_loss_delta: float = Field(default=0.20, ge=0.0, le=1.0)


# Polymarket CLOB WebSocket endpoint
_CLOB_WS_URL = "wss://ws-subscriptions-clob.polymarket.com/ws/market"

# Reconnection settings (exponential backoff)
_INITIAL_BACKOFF_SECONDS = 1.0
_MAX_BACKOFF_SECONDS = 60.0
_BACKOFF_MULTIPLIER = 2.0

# Subscription message template
_SUBSCRIBE_TEMPLATE = {"type": "subscribe", "channel": "live_activity", "market": ""}
_UNSUBSCRIBE_TEMPLATE = {"type": "unsubscribe", "channel": "live_activity", "market": ""}


# ---------------------------------------------------------------------------
# Public model types
# ---------------------------------------------------------------------------


class ExitSignal:
    """An exit signal emitted when a price target or stop loss is hit.

    Attributes:
        token_id: The Polymarket token ID that triggered the signal
            (the leg's token, not the position's).
        condition_id: The market condition ID.
        position_id: The position row ID.
        leg_id: The leg row ID that triggered the signal.
        entry_price: The price at which the leg was entered.
        current_price: The current market price (the leg's tick).
        target_delta: The price move that triggered the signal.
        direction: ``"YES"`` or ``"NO"`` — the leg's direction.
        reason: ``"take_profit"`` or ``"stop_loss"``.
    """

    def __init__(
        self,
        token_id: str,
        condition_id: str,
        position_id: int,
        leg_id: int,
        entry_price: float,
        current_price: float,
        target_delta: float,
        direction: str,
        reason: str,
    ) -> None:
        self.token_id = token_id
        self.condition_id = condition_id
        self.position_id = position_id
        self.leg_id = leg_id
        self.entry_price = entry_price
        self.current_price = current_price
        self.target_delta = target_delta
        self.direction = direction
        self.reason = reason


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _leg_gross_pnl(leg: PositionLeg, current_price: float) -> float:
    """Compute the gross (pre-fee) mark-to-market P&L for a leg.

    Money-only: no persisted token count. For a YES leg, profit when
    the price rises; for a NO leg, profit when it falls.
    """
    if leg.entry_price <= 0:
        return 0.0
    if leg.direction == "YES":
        return leg.cost_usdc * (current_price / leg.entry_price - 1.0)
    return leg.cost_usdc * (1.0 - current_price / leg.entry_price)


def _position_estimated_net_pnl(position: Position) -> float | None:
    """Compute the estimated net P&L if all open legs were closed now.

    Net of the open-leg fees already paid (cumulative) and the
    estimated close-leg fees for the open legs (computed via the
    conservative taker-fee model). Closed legs contribute their
    already-realised net P&L (gross at exit - closed-leg fees).

    Returns ``None`` if any leg is missing a mark price (no
    current_price for an open leg, no exit_price for a closed leg).
    For pre-fee-tracking legs (``fee_rate is None``) the open-leg
    fee is the leg's recorded ``fees_paid`` (which is 0.0 for
    pre-fee-tracking legs); the close-leg fee is 0.0 too.
    """
    total = 0.0
    for leg in position.legs:
        if leg.status == "closed":
            price = leg.exit_price
        else:
            price = leg.current_price
        if price is None or leg.entry_price <= 0:
            return None
        if leg.direction == "YES":
            gross = leg.cost_usdc * (price / leg.entry_price - 1.0)
        else:
            gross = leg.cost_usdc * (1.0 - price / leg.entry_price)
        # Leg's net contribution: gross minus its cumulative fees_paid
        # (which is open-fee for open legs, open+close for closed).
        total += gross - leg.fees_paid
        # Subtract the estimated close fee for still-open legs. The fee
        # formula is share-based; the share count is on the leg.
        if leg.status == "open" and leg.fee_rate is not None:
            total -= compute_taker_fee(leg.shares, price, leg.fee_rate)
    return total


def _should_take_profit(position: Position) -> bool:
    """Check whether a position warrants a take-profit signal.

    Two checks, both must pass:

    1. **Price target** — for every open leg, the leg's current price
       has crossed its per-leg target (the leg's price target is the
       position's ``target_delta`` for YES-legs: ``entry + target``;
       for NO-legs: ``entry - target``).
    2. **Net P&L is positive** — the position's aggregate estimated
       net P&L (after estimated close fees) is positive.

    The fee-aware check is skipped for legs without a fee_rate
    (pre-fee-tracking); the existing price-target behavior is
    preserved for those.
    """
    for leg in position.open_legs:
        price = leg.current_price
        if price is None:
            return False
        if leg.direction == "YES":
            if price < leg.entry_price + position.target_delta:
                return False
        else:  # NO
            if price > leg.entry_price - position.target_delta:
                return False
    net_pnl = _position_estimated_net_pnl(position)
    return net_pnl is not None and net_pnl > 0


def _should_stop_loss(position: Position) -> PositionLeg | None:
    """Check whether any open leg has crossed its stop-loss threshold.

    Returns the first crossing leg (or None). Stop-loss is
    price-only — we cut losses fast, we do not wait for fees to
    "recover".
    """
    for leg in position.open_legs:
        price = leg.current_price
        if price is None:
            continue
        if leg.direction == "YES":
            if price <= leg.entry_price - position.stop_loss_delta:
                return leg
        else:  # NO
            if price >= leg.entry_price + position.stop_loss_delta:
                return leg
    return None


# ---------------------------------------------------------------------------
# Service
# ---------------------------------------------------------------------------


class PositionMonitorService(Service):
    """WebSocket-based price monitor for open positions.

    Lifecycle
    ---------
    :meth:`start` loads open positions from the DB and starts the WS
    sub-task only when positions exist (stays ``STOPPED`` otherwise).
    :meth:`stop` stops the WS sub-task and marks ``STOPPED``.

    :meth:`refresh` is the high-level entry point called by the
    :class:`~weather_forecast.services.position_watcher.PositionWatcher`
    on ``position_opened`` / ``position_closed`` events. It reloads the
    watch list from the DB and delegates to :meth:`start` or
    :meth:`stop` when the existence of positions changes.

    ``start`` / ``stop`` override the base class directly (the monitor
    manages its own sub-task rather than a long-running ``_run``).
    """

    def __init__(self, config: PriceMonitorConfig) -> None:
        super().__init__("price_monitor", "WebSocket Price Monitor")
        self._config = config
        self._positions: dict[int, Position] = {}
        self._bus = get_bus()
        self._ws: Any | None = None
        self._ws_task: asyncio.Task[None] | None = None
        self._pending_price_persists: dict[int, asyncio.Task[None]] = {}

    # ------------------------------------------------------------------
    # Lifecycle (overrides the base class — see ADR-008)
    # ------------------------------------------------------------------

    async def start(self) -> None:
        """Start the monitor: load positions, start WS loop if any exist."""
        if self._status in (ServiceStatus.RUNNING, ServiceStatus.STARTING):
            return
        self._mark_starting()

        if not self._positions:
            await self._load_and_rebuild()

        if self._positions:
            self._start_ws_loop()
            self._mark_running()
            logger.info("PositionMonitor: started ({} position(s))", len(self._positions))
        else:
            self._mark_stopped()
            logger.info("PositionMonitor: no positions to watch; staying stopped")

    async def stop(self) -> None:
        """Stop the monitor: stop the WS sub-task and mark stopped."""
        if self._status in (ServiceStatus.STOPPED, ServiceStatus.PAUSED):
            return
        await self._stop_ws_loop()
        self._mark_stopped()
        logger.info("PositionMonitor: stopped")

    async def _run(self) -> None:  # pragma: no cover
        """Unused — :meth:`start` and :meth:`stop` are overridden directly."""
        raise NotImplementedError

    async def refresh(self) -> None:
        """Reload the watch list from DB and start/stop the service.

        Called by the :class:`PositionWatcher` on position events.
        Delegates to :meth:`start` when the first position appears
        and to :meth:`stop` when the last position disappears.
        On DB error the existing watch list and status are kept
        unchanged.
        """
        had_positions = bool(self._positions)
        await self._load_and_rebuild()
        has_positions = bool(self._positions)

        if has_positions and not had_positions:
            await self.start()
        elif not has_positions and had_positions:
            await self.stop()

    # ------------------------------------------------------------------
    # DB loading
    # ------------------------------------------------------------------

    async def _load_and_rebuild(self) -> None:
        """Load open positions from the DB and rebuild the watch list.

        Subscribes newly-added conditions on an active WS connection and
        unsubscribes from conditions that are no longer referenced by
        any open position. Subscription state is refcounted by
        ``condition_id`` — a condition shared by multiple positions
        is only unsubscribed when the last position referencing it is
        removed (T-061 leak fix: without the unsubscribe, a position
        closing on a non-final market would leave a stale subscription
        on the live WS that consumes server resources until the next
        reconnect). On DB error the existing watch list is kept
        unchanged.
        """
        try:
            conn = await async_connection.get_async_connection()
            try:
                crud = PositionCrud(conn)
                positions = await crud.get_open_positions()
            finally:
                await conn.close()
        except Exception:
            logger.exception("PositionMonitor: failed to load positions; keeping current watch list")
            return

        # Build refcount maps for the old and new watch lists so we can
        # detect conditions that just dropped to zero subscribers. A
        # condition shared by two positions must not be unsubscribed
        # when only one of them closes.
        old_refcounts: dict[str, int] = {}
        for pos in self._positions.values():
            for leg in pos.legs:
                if leg.status == "open":
                    old_refcounts[leg.condition_id] = (
                        old_refcounts.get(leg.condition_id, 0) + 1
                    )

        new_positions: dict[int, Position] = {}
        new_refcounts: dict[str, int] = {}
        for pos in positions:
            for leg in pos.legs:
                if leg.status == "open":
                    new_refcounts[leg.condition_id] = (
                        new_refcounts.get(leg.condition_id, 0) + 1
                    )
            if pos.id not in self._positions and self._ws is not None:
                for leg in pos.legs:
                    if leg.status == "open":
                        await self._subscribe_condition(leg.condition_id)
            new_positions[pos.id] = pos

        if self._ws is not None:
            for cid, old_count in old_refcounts.items():
                if old_count > 0 and new_refcounts.get(cid, 0) == 0:
                    await self._unsubscribe_condition(cid)

        self._positions = new_positions
        logger.debug("PositionMonitor: watch list rebuilt ({} position(s))", len(self._positions))

    @property
    def has_positions(self) -> bool:
        """Whether the watch list is non-empty."""
        return bool(self._positions)

    # ------------------------------------------------------------------
    # WS sub-task management
    # ------------------------------------------------------------------

    def _start_ws_loop(self) -> None:
        """Start the WS sub-task if not already running."""
        if self._ws_task is not None and not self._ws_task.done():
            return
        self._ws_task = asyncio.create_task(self._ws_loop(), name="price_monitor_ws")

    async def _stop_ws_loop(self) -> None:
        """Cancel and await the WS sub-task."""
        if self._ws_task is None:
            return
        task, self._ws_task = self._ws_task, None
        if not task.done():
            task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task

    async def _subscribe_condition(self, condition_id: str) -> None:
        """Send a subscribe message on the current WS connection, if any."""
        ws = self._ws
        if ws is not None:
            try:
                await ws.send(json.dumps({**_SUBSCRIBE_TEMPLATE, "market": condition_id}))
            except Exception:
                logger.debug(
                    "PositionMonitor: failed to subscribe {} on active WS (will pick up on reconnect)",
                    condition_id[:8],
                )

    async def _unsubscribe_condition(self, condition_id: str) -> None:
        """Send an unsubscribe message on the current WS connection, if any.

        The mirror of :meth:`_subscribe_condition`. Called when a
        condition's refcount drops to zero (no remaining open position
        references it) during :meth:`_load_and_rebuild`. The send is
        best-effort: a failed unsubscribe is logged at DEBUG and the
        next WS reconnect drops the stale subscription automatically
        (the loop re-subscribes from the current watch list).
        """
        ws = self._ws
        if ws is not None:
            try:
                await ws.send(json.dumps({**_UNSUBSCRIBE_TEMPLATE, "market": condition_id}))
            except Exception:
                logger.debug(
                    "PositionMonitor: failed to unsubscribe {} on active WS (will pick up on reconnect)",
                    condition_id[:8],
                )

    async def _ws_loop(self) -> None:
        """Connect, subscribe the watch list, listen; reconnect with backoff."""
        backoff = _INITIAL_BACKOFF_SECONDS

        while True:
            try:
                async with websockets.connect(
                    _CLOB_WS_URL,
                    ping_interval=30,
                    ping_timeout=10,
                ) as ws:
                    self._ws = ws
                    condition_ids: set[str] = set()
                    for pos in self._positions.values():
                        for leg in pos.legs:
                            if leg.status == "open":
                                condition_ids.add(leg.condition_id)
                    for cid in condition_ids:
                        await ws.send(json.dumps({**_SUBSCRIBE_TEMPLATE, "market": cid}))
                    backoff = _INITIAL_BACKOFF_SECONDS
                    async for message in ws:
                        await self._handle_message(message)
            except ConnectionClosed as exc:
                logger.warning(
                    "PositionMonitor: WS closed ({}); reconnecting in {:.1f}s",
                    exc,
                    backoff,
                )
            except Exception:
                logger.exception(
                    "PositionMonitor: WS loop error; reconnecting in {:.1f}s",
                    backoff,
                )
            finally:
                self._ws = None

            await asyncio.sleep(backoff)
            backoff = min(backoff * _BACKOFF_MULTIPLIER, _MAX_BACKOFF_SECONDS)

    # ------------------------------------------------------------------
    # Message handling
    # ------------------------------------------------------------------

    async def _handle_message(self, message: str | bytes) -> None:
        """Parse a WebSocket message and check exit conditions.

        When an exit is detected, emits ``position_exit`` on the bus
        and removes the position from the watch list. The
        ``TradingService`` consumes ``position_exit``, closes the
        position, and emits ``position_closed`` — the watcher forwards
        it to :meth:`refresh`, which realigns the watch list with the DB.

        The leg's ``current_price`` is persisted to the DB on every tick
        so the operator Telegram UI sees live P&L on refresh.
        """
        if isinstance(message, bytes):
            try:
                message = message.decode("utf-8")
            except UnicodeDecodeError:
                return
        try:
            data = json.loads(message)
        except json.JSONDecodeError:
            return

        token_id = data.get("asset_id") or data.get("token_id")
        price_raw = data.get("price") or data.get("mid")
        if token_id is None or price_raw is None:
            return

        try:
            current_price = float(price_raw)
        except (ValueError, TypeError):
            return

        # Find the position/leg pair for this token
        position, leg = self._find_by_token(token_id)
        if position is None or leg is None:
            return

        # Update the leg's current_price on the in-memory Position.
        # ``PositionLeg`` is a frozen Pydantic model (the persisted
        # state is immutable), so we bypass the freeze with
        # ``object.__setattr__`` — this is the canonical Pydantic
        # idiom for in-place mutation of a frozen model and is safe
        # because the model is local to this service.
        object.__setattr__(leg, "current_price", current_price)

        # Persist to DB so the Telegram Refresh button shows live P&L.
        # Fire-and-forget with a per-leg in-flight guard: skip if the
        # previous write for this leg hasn't completed yet.
        leg_id = leg.id
        if leg_id not in self._pending_price_persists:
            task = asyncio.create_task(self._persist_leg_price(leg_id, current_price))
            self._pending_price_persists[leg_id] = task
            def _on_persist_done(_task: asyncio.Task[None]) -> None:
                self._pending_price_persists.pop(leg_id, None)
            task.add_done_callback(_on_persist_done)

        if _should_take_profit(position):
            self._on_exit(
                ExitSignal(
                    token_id=leg.token_id,
                    condition_id=leg.condition_id,
                    position_id=position.id,
                    leg_id=leg.id,
                    entry_price=leg.entry_price,
                    current_price=current_price,
                    target_delta=position.target_delta,
                    direction=leg.direction,
                    reason="take_profit",
                )
            )
            self._positions.pop(position.id, None)
        elif (stop_leg := _should_stop_loss(position)) is not None:
            self._on_exit(
                ExitSignal(
                    token_id=stop_leg.token_id,
                    condition_id=stop_leg.condition_id,
                    position_id=position.id,
                    leg_id=stop_leg.id,
                    entry_price=stop_leg.entry_price,
                    current_price=current_price,
                    target_delta=position.stop_loss_delta,
                    direction=stop_leg.direction,
                    reason="stop_loss",
                )
            )
            self._positions.pop(position.id, None)

    async def _persist_leg_price(self, leg_id: int, price: float) -> None:
        """Write the leg's current price to the DB (fire-and-forget).

        The PostgreSQL backend ships with ``autocommit=False`` and
        ``conn.close()`` does not commit, so an explicit
        ``await conn.commit()`` is required before close. The SQLite
        backend's ``close()`` commits as a side effect, so the extra
        commit is a no-op there. Without it, every price tick would
        be rolled back and the operator UI would see frozen P&L
        (T-NNN regression).
        """
        try:
            conn = await async_connection.get_async_connection()
            try:
                crud = PositionCrud(conn)
                await crud.update_leg_price(leg_id, price)
                await conn.commit()
            finally:
                await conn.close()
        except Exception:
            logger.exception("Persist leg price failed for leg {}", leg_id)

    def _find_by_token(
        self,
        token_id: str,
    ) -> tuple[Position | None, PositionLeg | None]:
        """Find the position + leg whose ``token_id`` matches the tick."""
        for pos in self._positions.values():
            for leg in pos.legs:
                if leg.token_id == token_id:
                    return pos, leg
        return None, None

    def _on_exit(self, signal: ExitSignal) -> None:
        """Emit ``position_close`` on the bus for the ``TradingService``.

        The close handler closes every open leg of the position at the
        current midpoint, so only the ``position_id`` is needed.
        """
        self._bus.emit(
            EventType.POSITION_CLOSE,
            {"position_id": signal.position_id},
        )


__all__ = [
    "ExitSignal",
    "PositionMonitorService",
    "PriceMonitorConfig",
    "_should_stop_loss",
    "_should_take_profit",
]
