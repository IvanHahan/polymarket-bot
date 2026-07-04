"""WebSocket price monitor as a Service (T-049).

The bot's long-lived price monitor: subscribes to the Polymarket CLOB
WebSocket for the open positions, and emits an :class:`ExitSignal` when
a position's price moves by the configured ``target_delta``.

Architecture
------------
This module collapses the previous ``trader.monitor.PriceMonitor`` and
its :class:`Service` adapter into a single class — :class:`PriceMonitorService`
— registered with the process-level :class:`ServiceRegistry`.

Lifecycles
----------
The service uses the **async** ``websockets`` library (not the sync
``websocket-client``), so the WS loop is a single async coroutine inside
``_run()`` — no worker thread, no dual-event bridge, no
``asyncio.to_thread`` wrappers.

- **Startup:** the base class's default ``start()`` schedules
  :meth:`_run` as a background ``asyncio.Task``. ``_run()`` queries the
  DB for open positions; if any, it marks the service ``RUNNING`` and
  runs the WS reconnect loop forever. If none, it returns immediately
  and the base class's done-callback marks the service ``STOPPED``.
- **Shutdown:** the base class's default ``stop()`` cancels the task.
  Cancellation propagates through the WS loop at the next ``await``
  point; the ``async with websockets.connect(...)`` context manager
  closes the connection. No ``stop()`` override needed.

Reconnection
------------
The WS loop reconnects with exponential backoff (``_INITIAL_BACKOFF_SECONDS``
doubling up to ``_MAX_BACKOFF_SECONDS``) on ``ConnectionClosed`` or any
other exception. Successful connect resets the backoff to its minimum.

Exit signals
------------
When a price target is hit, the service emits an :class:`ExitSignal`
via :meth:`_on_exit` and removes the position from the watch list.
For now the callback is **log-only**; a follow-up will introduce an
in-process :class:`EventBus` and trade manager that actually closes
the position when the signal fires.
"""

from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass

import websockets
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict
from websockets.exceptions import ConnectionClosed

from weather_forecast.db import async_connection, queries_async
from weather_forecast.operator.service import _row_to_position_view
from weather_forecast.services.service import Service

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
        entry_price: float,
        current_price: float,
        target_delta: float,
        direction: str,
        reason: str,
    ) -> None:
        self.token_id = token_id
        self.condition_id = condition_id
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
    entry_price: float
    size: float
    direction: str
    target_delta: float = 0.20
    stop_loss_delta: float = 0.20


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
# Service
# ---------------------------------------------------------------------------


class PositionMonitorService(Service):
    """WebSocket-based price monitor for open positions, as a Service.

    Lifecycle (driven by the base class's default ``start()``):

    - :meth:`_run` queries the DB for open positions.
    - If any: marks the service ``RUNNING`` and runs the WS reconnect
      loop forever (single coroutine — no worker thread).
    - If none: returns immediately; the done-callback marks the
      service ``STOPPED``.

    Shutdown: the base class's default ``stop()`` cancels the task.
    Cancellation propagates through the WS loop; the
    ``async with websockets.connect(...)`` context manager closes the
    connection. No ``stop()`` override needed.

    The exit-signal callback is log-only for now. A follow-up will
    introduce an in-process ``EventBus`` and trade manager that
    actually closes the position when the signal fires.
    """

    def __init__(self, config: PriceMonitorConfig) -> None:
        """Initialise the service.

        Args:
            config: Validated configuration for the price monitor.
        """
        super().__init__("price_monitor", "WebSocket Price Monitor")
        self._config = config
        self._positions: dict[str, PositionWatch] = {}

    async def _run(self) -> None:
        """Long-running body scheduled by the base class's default ``start()``.

        Queries the DB for open positions. If none, returns immediately
        and the done-callback marks the service ``STOPPED``. Otherwise,
        marks ``RUNNING`` and runs the WS reconnect loop until cancelled.
        """
        conn = await async_connection.get_async_connection()
        try:
            rows = await queries_async.get_open_positions_with_metadata(conn)
        finally:
            await conn.close()

        if not rows:
            logger.info("PriceMonitor: no open positions; staying STOPPED")
            return

        for row in rows:
            view = _row_to_position_view(row)
            self._positions[view.token_id] = PositionWatch(
                token_id=view.token_id,
                condition_id=view.condition_id,
                entry_price=view.entry_price,
                size=view.size,
                direction="BUY_YES" if view.side == "BUY" else "BUY_NO",
                target_delta=self._config.price_target_delta,
                stop_loss_delta=self._config.stop_loss_delta,
            )

        self._mark_running()
        logger.info(
            "PriceMonitor: watching %d open position(s)",
            len(self._positions),
        )
        await self._ws_loop()

    async def _ws_loop(self) -> None:
        """Connect, subscribe, listen; reconnect with exponential backoff.

        Cancellation (via the base class's ``stop()``) propagates here
        at the next ``await`` point; the ``async with`` closes the
        WebSocket connection cleanly.
        """
        backoff = _INITIAL_BACKOFF_SECONDS
        condition_ids = {p.condition_id for p in self._positions.values()}

        while True:
            try:
                async with websockets.connect(
                    _CLOB_WS_URL,
                    ping_interval=30,
                    ping_timeout=10,
                ) as ws:
                    for cid in condition_ids:
                        await ws.send(json.dumps({**_SUBSCRIBE_TEMPLATE, "market": cid}))
                    backoff = _INITIAL_BACKOFF_SECONDS  # reset on successful connect
                    async for message in ws:
                        self._handle_message(message)
            except ConnectionClosed as exc:
                logger.warning(
                    "PriceMonitor: WS closed (%s); reconnecting in %.1fs",
                    exc,
                    backoff,
                )
            except Exception:
                logger.exception(
                    "PriceMonitor: WS loop error; reconnecting in %.1fs",
                    backoff,
                )

            await asyncio.sleep(backoff)
            backoff = min(backoff * _BACKOFF_MULTIPLIER, _MAX_BACKOFF_SECONDS)

    def _handle_message(self, message: str | bytes) -> None:
        """Parse a WebSocket message and check exit conditions.

        Polymarket WS payloads vary; we look for ``asset_id`` /
        ``token_id`` and ``price`` / ``mid``. Unknown token IDs, missing
        price fields, and non-JSON messages are silently ignored.
        Position is removed after a successful exit signal so the
        monitor doesn't signal the same exit twice.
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
            entry_price=position.entry_price,
            current_price=current_price,
            target_delta=delta,
            direction=position.direction,
            reason=reason,
        )
        logger.info(
            "PriceMonitor: %s signal token=%s entry=%.4f current=%.4f delta=%.4f direction=%s",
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
            logger.exception("PriceMonitor: exit callback raised an exception")
        self._positions.pop(token_id, None)

    def _on_exit(self, signal: ExitSignal) -> None:
        """Handle an exit signal.

        Log-only for now. A follow-up will wire this to an in-process
        ``EventBus`` that the trade manager subscribes to in order to
        actually close the position.
        """
        logger.info("PriceMonitor: _on_exit (no-op for now): %s", signal)


__all__ = [
    "ExitSignal",
    "PositionWatch",
    "PriceMonitorConfig",
    "PositionMonitorService",
    "_should_exit",
    "_should_stop_loss",
]
