"""WebSocket price monitor as a Service (T-049, T-052).

The bot's long-lived price monitor: subscribes to the Polymarket CLOB
WebSocket for the open positions, and emits a ``position_exit`` event
via the :class:`EventBus` when a position's price moves by the configured
delta.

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
  watch list, subscribes any newly-added ``condition_id`` on an active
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
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
from dataclasses import dataclass
from typing import Any

import websockets
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict
from websockets.exceptions import ConnectionClosed

from weather_forecast.db import async_connection, queries_async
from weather_forecast.engine.fees import compute_taker_fee
from weather_forecast.events import get_bus
from weather_forecast.operator.service import _row_to_position_view
from weather_forecast.services.service import Service, ServiceStatus

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------


class PriceMonitorConfig(BaseSettings):
    """Configuration for the WebSocket price monitor service.

    The deltas are the fallback values used when (re)building the watch
    list from the DB — the DB row carries no per-position exit config.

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


# ---------------------------------------------------------------------------
# Public model types
# ---------------------------------------------------------------------------


class ExitSignal:
    """An exit signal emitted when a price target or stop loss is hit.

    Attributes:
        token_id: The Polymarket token ID.
        condition_id: The market condition ID.
        position_id: The position row ID.
        entry_price: The price at which the position was entered.
        current_price: The current market price.
        target_delta: The price move that triggered the signal.
        direction: ``"BUY_YES"`` or ``"BUY_NO"`` — the side of the
            original trade.
        reason: ``"take_profit"`` or ``"stop_loss"``.
    """

    def __init__(
        self,
        token_id: str,
        condition_id: str,
        position_id: int,
        entry_price: float,
        current_price: float,
        target_delta: float,
        direction: str,
        reason: str,
    ) -> None:
        self.token_id = token_id
        self.condition_id = condition_id
        self.position_id = position_id
        self.entry_price = entry_price
        self.current_price = current_price
        self.target_delta = target_delta
        self.direction = direction
        self.reason = reason


@dataclass
class PositionWatch:
    """An open position being watched by the monitor.

    Attributes:
        token_id: Polymarket token ID.
        condition_id: Market condition ID.
        position_id: Position row ID.
        entry_price: Price at which the position was entered.
        size: Position size in shares.
        direction: ``"BUY_YES"`` or ``"BUY_NO"``.
        target_delta: Price improvement required to trigger a
            take-profit exit (default 0.20). The take-profit is
            **fee-aware**: it also requires the net P&L (after the
            open-leg fee already paid and the estimated close-leg
            fee) to be positive. See :func:`_should_exit`.
        stop_loss_delta: Adverse price move that triggers a
            stop-loss exit (default 0.20). Stop-loss is
            **price-only** — we want to cut losses fast, not wait
            for fees to "recover".
        fee_rate: Polymarket taker fee rate that applied at open
            time (denormalized from the trade for the close-fee
            estimate). ``None`` for pre-fee-tracking positions; the
            monitor treats ``None`` as zero fees.
        open_fee: Open-leg fee already paid (USDC), snapshotted from
            ``positions.fees_paid`` when the watch was created.
            ``0.0`` for pre-fee-tracking positions.
    """

    token_id: str
    condition_id: str
    position_id: int
    entry_price: float
    size: float
    direction: str
    target_delta: float = 0.20
    stop_loss_delta: float = 0.20
    fee_rate: float | None = None
    open_fee: float = 0.0


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _gross_pnl(position: PositionWatch, current_price: float) -> float:
    """Compute the gross (pre-fee) mark-to-market P&L for a position.

    Positive when the price has moved in our favour; negative when
    against us. ``BUY_YES``: profit when current > entry. ``BUY_NO``:
    profit when current < entry.
    """
    if position.direction == "BUY_YES":
        return (current_price - position.entry_price) * position.size
    if position.direction == "BUY_NO":
        return (position.entry_price - current_price) * position.size
    return 0.0


def _estimated_net_pnl(position: PositionWatch, current_price: float) -> float:
    """Compute the estimated net P&L if the position were closed now.

    Net of the open-leg fee already paid (snapshotted on the watch)
    and the estimated close-leg fee computed via the conservative
    taker-fee model. For pre-fee-tracking positions
    (``fee_rate is None``) the result is just the gross P&L.
    """
    gross = _gross_pnl(position, current_price)
    if position.fee_rate is None:
        return gross
    close_fee = compute_taker_fee(position.size, current_price, position.fee_rate)
    return gross - position.open_fee - close_fee


def _should_exit(position: PositionWatch, current_price: float) -> bool:
    """Check whether the current price warrants a take-profit signal.

    Two checks, both must pass:

    1. **Price target** — for ``BUY_YES`` positions: exit if price
       has risen by at least ``target_delta``. For ``BUY_NO``
       positions: exit if price has fallen by at least
       ``target_delta``.
    2. **Net P&L is positive** — the position is actually
       profitable AFTER fees. We estimate the close-leg fee from
       the position's stored ``fee_rate`` and the current price,
       then subtract it (plus the open-leg fee already paid) from
       the gross mark-to-market. The position only exits if this
       estimate is positive. The rationale: at the conservative
       taker-fee rate (0.05 for weather, 0.07 for crypto), a small
       price move (e.g. 0.025) can be entirely consumed by the
       open + close fees — exiting on the price target alone
       would lock in a small loss for the operator. The fee-aware
       check ensures we never exit a position that is, on net, a
       loss.

    For pre-fee-tracking positions (``fee_rate is None``) the
    fee check is skipped — these are dev artefacts from before the
    fee-tracking migration and should not be fee-aware.
    """
    if position.direction == "BUY_YES":
        price_target_hit = current_price >= position.entry_price + position.target_delta
    elif position.direction == "BUY_NO":
        price_target_hit = current_price <= position.entry_price - position.target_delta
    else:
        return False

    if not price_target_hit:
        return False

    # Fee-aware check: the position must be net profitable.
    if position.fee_rate is None:
        return True
    return _estimated_net_pnl(position, current_price) > 0


def _should_stop_loss(position: PositionWatch, current_price: float) -> bool:
    """Check whether the current price warrants a stop-loss signal.

    For ``BUY_YES`` positions: stop if price has fallen by at least
    ``stop_loss_delta``. For ``BUY_NO`` positions: stop if price has
    risen by at least ``stop_loss_delta``.

    Stop-loss is **price-only**: we want to cut losses fast, not
    wait for fees to "recover" or for the price to swing back.
    The fee on the closing order is paid regardless and is
    accounted for in the position's ``fees_paid`` at close time.
    """
    if position.direction == "BUY_YES":
        return current_price <= position.entry_price - position.stop_loss_delta
    if position.direction == "BUY_NO":
        return current_price >= position.entry_price + position.stop_loss_delta
    return False


# ---------------------------------------------------------------------------
# Service
# ---------------------------------------------------------------------------


class PositionMonitorService(Service):
    """WebSocket-based price monitor for open positions.

    Always-on (registered with the
    :class:`~weather_forecast.services.registry.ServiceRegistry`):
    :meth:`start` refreshes the watch list from the DB and marks
    ``RUNNING``; :meth:`stop` stops the WS sub-task. The WebSocket runs
    as a sub-task gated by the watch list — :meth:`refresh` starts it
    when the first position arrives and stops it when the list empties.
    ``start`` / ``stop`` override the base class directly (the monitor
    manages its own sub-task rather than a long-running ``_run``).
    """

    def __init__(self, config: PriceMonitorConfig) -> None:
        super().__init__("price_monitor", "WebSocket Price Monitor")
        self._config = config
        self._positions: dict[str, PositionWatch] = {}
        self._bus = get_bus()
        self._ws: Any | None = None
        self._ws_task: asyncio.Task[None] | None = None

    # ------------------------------------------------------------------
    # Lifecycle (overrides the base class — see ADR-008)
    # ------------------------------------------------------------------

    async def start(self) -> None:
        """Start the monitor: refresh the watch list, then mark running.

        :meth:`refresh` loads open positions from the DB and starts the
        WS sub-task if there is anything to watch. Overrides the base
        class: the monitor manages its own WS sub-task rather than
        owning a long-running ``_run`` task.
        """
        if self._status in (ServiceStatus.RUNNING, ServiceStatus.STARTING):
            return
        self._mark_starting()
        await self.refresh()
        self._mark_running()
        logger.info("PositionMonitor: started")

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
        """Reload open positions from the DB and gate the WS sub-task.

        Rebuilds ``_positions`` from the current DB state (the single
        source of truth), subscribes any newly-added ``condition_id`` on
        an active connection, and starts / stops the WS sub-task so the
        socket only runs while there is something to watch. A DB error
        is caught and logged — the existing watch list is kept and the
        service stays ``RUNNING``.
        """
        try:
            conn = await async_connection.get_async_connection()
            try:
                rows = await queries_async.get_open_positions_with_metadata(conn)
            finally:
                await conn.close()
        except Exception:
            logger.exception("PositionMonitor: refresh failed; keeping current watch list")
            return

        new_positions: dict[str, PositionWatch] = {}
        for row in rows:
            view = _row_to_position_view(row)
            # Subscribe a newly-added condition on an already-connected socket.
            if view.token_id not in self._positions and self._ws is not None:
                await self._subscribe_condition(view.condition_id)
            new_positions[view.token_id] = PositionWatch(
                token_id=view.token_id,
                condition_id=view.condition_id,
                position_id=view.id,
                entry_price=view.entry_price,
                size=view.size,
                direction="BUY_YES" if view.side == "BUY" else "BUY_NO",
                target_delta=self._config.price_target_delta,
                stop_loss_delta=self._config.stop_loss_delta,
                # Feed the fee-aware exit check: the position's
                # denormalized fee_rate (set by the trading service
                # at open time) and the cumulative open-leg fee
                # already paid (== positions.fees_paid for an open
                # position; the close-leg fee is added at close
                # time and is not the monitor's concern).
                fee_rate=view.fee_rate,
                open_fee=view.fees_paid,
            )

        self._positions = new_positions

        if self._positions and (self._ws_task is None or self._ws_task.done()):
            self._start_ws_loop()
        elif not self._positions and self._ws_task is not None and not self._ws_task.done():
            await self._stop_ws_loop()

        logger.info("PositionMonitor: refresh -> %d position(s)", len(self._positions))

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
                    "PositionMonitor: failed to subscribe %s on active WS (will pick up on reconnect)",
                    condition_id[:8],
                )

    async def _ws_loop(self) -> None:
        """Connect, subscribe the watch list, listen; reconnect with backoff.

        The loop runs as a sub-task that is started / stopped by
        :meth:`refresh`. Cancellation (via :meth:`_stop_ws_loop`)
        propagates at the next ``await`` point.
        """
        backoff = _INITIAL_BACKOFF_SECONDS

        while True:
            try:
                async with websockets.connect(
                    _CLOB_WS_URL,
                    ping_interval=30,
                    ping_timeout=10,
                ) as ws:
                    self._ws = ws
                    condition_ids = {p.condition_id for p in self._positions.values()}
                    for cid in condition_ids:
                        await ws.send(json.dumps({**_SUBSCRIBE_TEMPLATE, "market": cid}))
                    backoff = _INITIAL_BACKOFF_SECONDS
                    async for message in ws:
                        self._handle_message(message)
            except ConnectionClosed as exc:
                logger.warning(
                    "PositionMonitor: WS closed (%s); reconnecting in %.1fs",
                    exc,
                    backoff,
                )
            except Exception:
                logger.exception(
                    "PositionMonitor: WS loop error; reconnecting in %.1fs",
                    backoff,
                )
            finally:
                self._ws = None

            await asyncio.sleep(backoff)
            backoff = min(backoff * _BACKOFF_MULTIPLIER, _MAX_BACKOFF_SECONDS)

    # ------------------------------------------------------------------
    # Message handling
    # ------------------------------------------------------------------

    def _handle_message(self, message: str | bytes) -> None:
        """Parse a WebSocket message and check exit conditions.

        When an exit is detected, emits ``position_exit`` on the bus
        and removes the position from the watch list. The
        ``TradingService`` consumes ``position_exit``, closes the
        position, and emits ``position_closed`` — the watcher forwards
        it to :meth:`refresh`, which realigns the watch list with the DB.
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

        position = self._positions.get(token_id)
        if position is None:
            return

        if _should_exit(position, current_price):
            reason = "take_profit"
            delta = position.target_delta
        elif _should_stop_loss(position, current_price):
            reason = "stop_loss"
            delta = position.stop_loss_delta
        else:
            return

        signal = ExitSignal(
            token_id=position.token_id,
            condition_id=position.condition_id,
            position_id=position.position_id,
            entry_price=position.entry_price,
            current_price=current_price,
            target_delta=delta,
            direction=position.direction,
            reason=reason,
        )
        logger.info(
            "PositionMonitor: %s signal token=%s entry=%.4f current=%.4f delta=%.4f direction=%s",
            reason,
            position.token_id[:8],
            position.entry_price,
            current_price,
            delta,
            position.direction,
        )
        try:
            self._on_exit(signal)
        except Exception:
            logger.exception("PositionMonitor: exit callback raised an exception")
        self._positions.pop(token_id, None)

    def _on_exit(self, signal: ExitSignal) -> None:
        """Emit ``position_exit`` on the bus for the ``TradingService``."""
        self._bus.emit(
            "position_exit",
            {
                "position_id": signal.position_id,
                "token_id": signal.token_id,
                "exit_price": signal.current_price,
            },
        )


__all__ = [
    "ExitSignal",
    "PositionMonitorService",
    "PositionWatch",
    "PriceMonitorConfig",
    "_should_exit",
    "_should_stop_loss",
]
