"""WebSocket price monitor for open positions.

Connects to the Polymarket CLOB WebSocket, subscribes to live price updates
for tokens corresponding to open positions, and emits exit signals when
prices move favourably toward a configurable target delta.
"""

from __future__ import annotations

import json
import logging
import signal
import threading
import time
from dataclasses import dataclass
from typing import Callable

logger = logging.getLogger(__name__)

# Polymarket CLOB WebSocket endpoint
_CLOB_WS_URL = "wss://ws-subscriptions-clob.polymarket.com/ws/market"

# Reconnection settings
_INITIAL_BACKOFF_SECONDS = 1.0
_MAX_BACKOFF_SECONDS = 60.0
_BACKOFF_MULTIPLIER = 2.0

# Subscription message template
_SUBSCRIBE_TEMPLATE = {"type": "subscribe", "channel": "live_activity", "market": ""}


class MonitorError(Exception):
    """Base exception for monitor errors."""


class ExitSignal:
    """An exit signal emitted when a price target is hit.

    Attributes:
        token_id: The Polymarket token ID.
        condition_id: The market condition ID.
        entry_price: The price at which the position was entered.
        current_price: The current market price.
        target_delta: The price improvement that triggered the signal.
        direction: "BUY_YES" or "BUY_NO" — the side of the original trade.
    """

    def __init__(
        self,
        token_id: str,
        condition_id: str,
        entry_price: float,
        current_price: float,
        target_delta: float,
        direction: str,
    ) -> None:
        self.token_id = token_id
        self.condition_id = condition_id
        self.entry_price = entry_price
        self.current_price = current_price
        self.target_delta = target_delta
        self.direction = direction

    def __repr__(self) -> str:
        return (
            f"ExitSignal(token_id={self.token_id[:8]}..., "
            f"entry={self.entry_price:.4f}, current={self.current_price:.4f}, "
            f"delta={self.target_delta:.4f}, direction={self.direction})"
        )


@dataclass
class PositionWatch:
    """An open position being watched by the monitor.

    Attributes:
        token_id: Polymarket token ID.
        condition_id: Market condition ID.
        entry_price: Price at which the position was opened.
        size: Position size in shares.
        direction: "BUY_YES" or "BUY_NO".
        target_delta: Price improvement required to trigger exit (default 0.20).
    """

    token_id: str
    condition_id: str
    entry_price: float
    size: float
    direction: str
    target_delta: float = 0.20


def _should_exit(position: PositionWatch, current_price: float) -> bool:
    """Check whether the current price warrants an exit signal.

    For BUY_YES positions: exit if price has risen by at least ``target_delta``.
    For BUY_NO positions: exit if price has fallen by at least ``target_delta``.

    Args:
        position: The position being monitored.
        current_price: The latest market price.

    Returns:
        True if the exit condition is met.
    """
    if position.direction == "BUY_YES":
        return current_price >= position.entry_price + position.target_delta
    if position.direction == "BUY_NO":
        return current_price <= position.entry_price - position.target_delta
    return False


class PriceMonitor:
    """WebSocket-based price monitor for open positions.

    Runs in a background thread and emits exit signals via a callback when
    price targets are hit.

    Example::

        monitor = PriceMonitor(
            positions=[PositionWatch(...)],
            on_exit=lambda signal: print(f"Exit: {signal}"),
        )
        monitor.start()
        # ... later ...
        monitor.stop()
    """

    def __init__(
        self,
        positions: list[PositionWatch],
        on_exit: Callable[[ExitSignal], None],
        *,
        ws_url: str = _CLOB_WS_URL,
        reconnect_backoff: float = _INITIAL_BACKOFF_SECONDS,
    ) -> None:
        """Initialise the monitor.

        Args:
            positions: List of open positions to monitor.
            on_exit: Callback invoked when an exit signal is triggered.
            ws_url: WebSocket URL override (for testing).
            reconnect_backoff: Initial reconnection delay in seconds.
        """
        self._positions = {p.token_id: p for p in positions}
        self._on_exit = on_exit
        self._ws_url = ws_url
        self._initial_backoff = reconnect_backoff

        self._thread: threading.Thread | None = None
        self._shutdown_event = threading.Event()
        self._ws = None  # websocket.WebSocketApp or None

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def start(self) -> None:
        """Start the monitor in a background thread."""
        if self._thread is not None and self._thread.is_alive():
            logger.warning("Monitor already running")
            return

        self._shutdown_event.clear()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()
        logger.info(
            "Price monitor started watching %d position(s)",
            len(self._positions),
        )

    def stop(self) -> None:
        """Signal the monitor to shut down gracefully."""
        self._shutdown_event.set()
        if self._ws is not None:
            try:
                self._ws.close()
            except Exception:  # noqa: BLE001
                pass
        if self._thread is not None:
            self._thread.join(timeout=5.0)
            if self._thread.is_alive():
                logger.warning("Monitor thread did not terminate within 5s")
        logger.info("Price monitor stopped")

    # ------------------------------------------------------------------
    # Position management
    # ------------------------------------------------------------------

    def add_position(self, position: PositionWatch) -> None:
        """Add a new position to the watch list."""
        self._positions[position.token_id] = position
        logger.info(
            "Added position: token_id=%s... direction=%s entry=%.4f",
            position.token_id[:8],
            position.direction,
            position.entry_price,
        )

    def remove_position(self, token_id: str) -> None:
        """Remove a position from the watch list."""
        if token_id in self._positions:
            del self._positions[token_id]
            logger.info("Removed position: token_id=%s...", token_id[:8])

    # ------------------------------------------------------------------
    # WebSocket loop
    # ------------------------------------------------------------------

    def _run(self) -> None:
        """Main monitor loop with reconnection."""
        backoff = self._initial_backoff

        while not self._shutdown_event.is_set():
            try:
                self._connect_and_listen()
                # If we return cleanly (shutdown), break the loop.
                if self._shutdown_event.is_set():
                    break
                # Otherwise, attempt reconnection with backoff.
                logger.warning(
                    "WebSocket disconnected. Reconnecting in %.1fs...",
                    backoff,
                )
                time.sleep(backoff)
                backoff = min(backoff * _BACKOFF_MULTIPLIER, _MAX_BACKOFF_SECONDS)
            except Exception:  # noqa: BLE001
                logger.exception("Monitor loop error")
                time.sleep(backoff)
                backoff = min(backoff * _BACKOFF_MULTIPLIER, _MAX_BACKOFF_SECONDS)

    def _connect_and_listen(self) -> None:
        """Establish a WebSocket connection and process messages."""
        # Import websocket-client lazily so the module can be imported even
        # when the library is not installed (e.g. in minimal test envs).
        try:
            import websocket
        except ImportError as exc:  # pragma: no cover
            raise MonitorError(
                "websocket-client is required for PriceMonitor. "
                "Install it with: pip install websocket-client"
            ) from exc

        if not self._positions:
            logger.debug("No positions to watch; sleeping...")
            # Wait for shutdown or new positions.
            self._shutdown_event.wait(timeout=5.0)
            return

        condition_ids = {p.condition_id for p in self._positions.values()}

        def on_open(ws) -> None:
            """Subscribe to all condition IDs on connection open."""
            for cid in condition_ids:
                msg = {**_SUBSCRIBE_TEMPLATE, "market": cid}
                ws.send(json.dumps(msg))
                logger.debug("Subscribed to market: %s", cid[:16])

        def on_message(_ws, message: str) -> None:
            """Process incoming price updates."""
            self._handle_message(message)

        def on_error(_ws, error) -> None:
            """Log WebSocket errors."""
            logger.warning("WebSocket error: %s", error)

        def on_close(_ws, _code, _reason) -> None:
            """Handle connection close."""
            logger.info("WebSocket connection closed")

        self._ws = websocket.WebSocketApp(
            self._ws_url,
            on_open=on_open,
            on_message=on_message,
            on_error=on_error,
            on_close=on_close,
        )

        # Run with ping to keep connection alive.
        self._ws.run_forever(
            ping_interval=30,
            ping_timeout=10,
        )

    # ------------------------------------------------------------------
    # Message handling
    # ------------------------------------------------------------------

    def _handle_message(self, message: str) -> None:
        """Parse a WebSocket message and check exit conditions."""
        try:
            data = json.loads(message)
        except json.JSONDecodeError:
            logger.debug("Received non-JSON message: %s", message[:200])
            return

        # Polymarket WebSocket payloads vary. We look for price updates
        # that contain a token_id and a price.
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
            signal = ExitSignal(
                token_id=position.token_id,
                condition_id=position.condition_id,
                entry_price=position.entry_price,
                current_price=current_price,
                target_delta=position.target_delta,
                direction=position.direction,
            )
            logger.info(
                "Exit signal: %s (entry=%.4f → current=%.4f)",
                signal,
                position.entry_price,
                current_price,
            )
            try:
                self._on_exit(signal)
            except Exception:  # noqa: BLE001
                logger.exception("Exit callback raised an exception")

            # Remove the position so we don't signal again.
            self.remove_position(token_id)


def install_sigterm_handler(monitor: PriceMonitor) -> None:
    """Install a SIGTERM handler that gracefully stops the monitor.

    Args:
        monitor: The PriceMonitor instance to stop on SIGTERM.
    """
    def _handler(_signum, _frame) -> None:
        logger.info("SIGTERM received — stopping price monitor")
        monitor.stop()

    signal.signal(signal.SIGTERM, _handler)
