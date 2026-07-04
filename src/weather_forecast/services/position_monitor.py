"""WebSocket price monitor as a Service (T-049, T-052).

The bot's long-lived price monitor: subscribes to the Polymarket CLOB
WebSocket for the open positions, and emits a ``position_exit`` event
via the :class:`EventBus` when a position's price moves by the configured
delta.

Lifecycle (T-052)
-----------------
The service is an **always-on subscriber**: ``_run`` subscribes to
``position_opened`` and ``position_closed`` events on the bus, marks
``RUNNING``, and blocks until cancelled. The WebSocket loop is a
sub-task that only runs while the ``_positions`` dict is non-empty:

- **Startup:** ``_load_initial_positions`` queries the DB for any open
  positions that predate the process; if any exist, it starts the WS
  sub-task.
- **Open event:** ``_on_position_opened`` adds the token to the watch
  list; if the WS loop is not running, starts it. If the WS is already
  connected, it subscribes the new ``condition_id`` on the open socket.
- **Close event:** ``_on_position_closed`` removes the token from the
  watch list; if the dict is now empty, stops the WS sub-task.
- **Exit signal:** when ``_handle_message`` detects an exit, it emits
  ``position_exit`` on the bus and removes the position from the watch
  list immediately (prevents repeat signals). The trading service
  consumes ``position_exit``, closes the position, and emits
  ``position_closed`` — the monitor receives that as a backup cleanup.
- **Shutdown:** the base class's ``stop()`` cancels the ``_run`` task;
  the ``finally`` block unsubscribes from events and stops the WS
  sub-task.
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
from weather_forecast.events import get_bus
from weather_forecast.operator.service import _row_to_position_view
from weather_forecast.services.service import Service
from weather_forecast.services.trading_service import PositionClosedEvent, PositionOpenedEvent

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------


class PriceMonitorConfig(BaseSettings):
    """Configuration for the WebSocket price monitor service.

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
        entry_price: Price at which the position was opened.
        size: Position size in shares.
        direction: ``"BUY_YES"`` or ``"BUY_NO"``.
        target_delta: Price improvement required to trigger a
            take-profit exit (default 0.20).
        stop_loss_delta: Adverse price move that triggers a
            stop-loss exit (default 0.20).
    """

    token_id: str
    condition_id: str
    position_id: int
    entry_price: float
    size: float
    direction: str
    target_delta: float = 0.20
    stop_loss_delta: float = 0.20


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _should_exit(position: PositionWatch, current_price: float) -> bool:
    """Check whether the current price warrants a take-profit signal.

    For ``BUY_YES`` positions: exit if price has risen by at least
    ``target_delta``. For ``BUY_NO`` positions: exit if price has
    fallen by at least ``target_delta``.

    Args:
        position: The position being monitored.
        current_price: The latest market price.

    Returns:
        True if the take-profit condition is met.
    """
    if position.direction == "BUY_YES":
        return current_price >= position.entry_price + position.target_delta
    if position.direction == "BUY_NO":
        return current_price <= position.entry_price - position.target_delta
    return False


def _should_stop_loss(position: PositionWatch, current_price: float) -> bool:
    """Check whether the current price warrants a stop-loss signal.

    For ``BUY_YES`` positions: stop if price has fallen by at least
    ``stop_loss_delta``. For ``BUY_NO`` positions: stop if price has
    risen by at least ``stop_loss_delta``.

    Args:
        position: The position being monitored.
        current_price: The latest market price.

    Returns:
        True if the stop-loss condition is met.
    """
    if position.direction == "BUY_YES":
        return current_price <= position.entry_price - position.stop_loss_delta
    if position.direction == "BUY_NO":
        return current_price >= position.entry_price + position.stop_loss_delta
    return False


# ---------------------------------------------------------------------------
# Event type constants
# ---------------------------------------------------------------------------

_EVENT_OPENED = "position_opened"
_EVENT_CLOSED = "position_closed"


# ---------------------------------------------------------------------------
# Service
# ---------------------------------------------------------------------------


class PositionMonitorService(Service):
    """WebSocket-based price monitor for open positions.

    Lifecycle (always-on subscriber, T-052):

    - ``_run`` subscribes to ``position_opened`` and ``position_closed``
      on the :class:`EventBus`, marks ``RUNNING``, pre-populates the
      watch list from the DB, and blocks until cancelled.
    - The WebSocket loop runs as a sub-task that is started when the
      first position arrives and stopped when the last one leaves.
    - When an exit condition is detected, the monitor emits
      ``position_exit`` on the bus for the ``TradingService`` to
      consume, and removes the position from its watch list.
    """

    def __init__(self, config: PriceMonitorConfig) -> None:
        super().__init__("price_monitor", "WebSocket Price Monitor")
        self._config = config
        self._positions: dict[str, PositionWatch] = {}
        self._bus = get_bus()
        self._ws_task: asyncio.Task[None] | None = None
        self._ws: Any | None = None
        self._gate = asyncio.Event()

    async def _run(self) -> None:
        """Subscribe, load initial positions, block until cancelled.

        The service stays RUNNING for the lifetime of the process.
        The WS loop sub-task starts/stops based on the watch list.
        """
        self._bus.set_loop()
        self._bus.on(_EVENT_OPENED, self._on_position_opened)
        self._bus.on(_EVENT_CLOSED, self._on_position_closed)

        self._mark_running()
        logger.info("PositionMonitor: subscribed and running")

        await self._load_initial_positions()

        try:
            await self._gate.wait()
        finally:
            self._bus.off(_EVENT_OPENED, self._on_position_opened)
            self._bus.off(_EVENT_CLOSED, self._on_position_closed)
            await self._stop_ws_loop()
            logger.info("PositionMonitor: stopped")

    # ------------------------------------------------------------------
    # Event handlers (called by the bus; each runs as a task)
    # ------------------------------------------------------------------

    async def _on_position_opened(self, payload: Any) -> None:
        """Add a newly opened position to the watch list.

        If the WS loop is not running, starts it. If it is running,
        subscribes the new ``condition_id`` on the open connection.
        """
        try:
            event = PositionOpenedEvent(**payload)
        except Exception as exc:
            logger.warning("PositionMonitor: invalid position_opened: %s", exc)
            return

        if event.token_id in self._positions:
            return

        self._positions[event.token_id] = PositionWatch(
            token_id=event.token_id,
            condition_id=event.condition_id,
            position_id=event.position_id,
            entry_price=event.entry_price,
            size=event.size,
            direction=event.direction,
            target_delta=event.target_delta,
            stop_loss_delta=event.stop_loss_delta,
        )

        logger.info(
            "PositionMonitor: added token=%s (%d watching)",
            event.token_id[:8],
            len(self._positions),
        )

        if self._ws_task is None or self._ws_task.done():
            self._start_ws_loop()
        else:
            await self._subscribe_condition(event.condition_id)

    async def _on_position_closed(self, payload: Any) -> None:
        """Remove a closed position from the watch list.

        If the watch list is now empty, stops the WS loop.
        """
        try:
            event = PositionClosedEvent(**payload)
        except Exception as exc:
            logger.warning("PositionMonitor: invalid position_closed: %s", exc)
            return

        removed = self._positions.pop(event.token_id, None)
        if removed is None:
            if not self._positions:
                await self._stop_ws_loop()
            return

        logger.info(
            "PositionMonitor: removed token=%s (%d remaining)",
            event.token_id[:8],
            len(self._positions),
        )

        if not self._positions:
            await self._stop_ws_loop()

    # ------------------------------------------------------------------
    # Initial load
    # ------------------------------------------------------------------

    async def _load_initial_positions(self) -> None:
        """Query the DB for pre-existing open positions and seed the watch list.

        Starts the WS sub-task if any positions are found.
        """
        conn = await async_connection.get_async_connection()
        try:
            rows = await queries_async.get_open_positions_with_metadata(conn)
        finally:
            await conn.close()

        if not rows:
            return

        for row in rows:
            view = _row_to_position_view(row)
            self._positions[view.token_id] = PositionWatch(
                token_id=view.token_id,
                condition_id=view.condition_id,
                position_id=view.id,
                entry_price=view.entry_price,
                size=view.size,
                direction="BUY_YES" if view.side == "BUY" else "BUY_NO",
                target_delta=self._config.price_target_delta,
                stop_loss_delta=self._config.stop_loss_delta,
            )

        logger.info(
            "PositionMonitor: loaded %d initial open position(s)",
            len(self._positions),
        )

        self._start_ws_loop()

    # ------------------------------------------------------------------
    # WS loop management
    # ------------------------------------------------------------------

    def _start_ws_loop(self) -> None:
        """Start the WS sub-task if not already running."""
        if self._ws_task is not None and not self._ws_task.done():
            return
        self._ws_task = asyncio.create_task(self._ws_loop(), name="position_monitor_ws")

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
        """Connect, subscribe, listen; reconnect with exponential backoff.

        The loop runs as a sub-task that is started/stopped based on the
        watch list. Cancellation (via ``_stop_ws_loop``) propagates at
        the next ``await`` point.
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
        and removes the position from the watch list. The ``TradingService``
        consumes ``position_exit``, closes the position, and emits
        ``position_closed`` — which this service receives as a backup
        cleanup (the inline pop prevents repeat signals for the same tick).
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
        """Emit ``position_exit`` on the bus for the ``TradingService``.

        The trading service will close the position and emit
        ``position_closed``, which this service subscribes to as a
        backup cleanup.
        """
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
    "PositionWatch",
    "PriceMonitorConfig",
    "PositionMonitorService",
    "_should_exit",
    "_should_stop_loss",
]
