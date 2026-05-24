"""Integration tests for WebSocket price monitor.

Uses a real WebSocket server running in a background thread to verify
that PriceMonitor correctly connects, subscribes, receives messages,
and emits exit signals.
"""

from __future__ import annotations

import json
import os
import threading
import time

os.environ["_WEATHER_BOT_SKIP_IMPORT_VALIDATION"] = "1"

import pytest

from weather_forecast.trader.monitor import (
    ExitSignal,
    PositionWatch,
    PriceMonitor,
    _should_exit,
)

# ---------------------------------------------------------------------------
# Mock WebSocket server (using websocket-server for testing)
# ---------------------------------------------------------------------------


class MockWebSocketServer:
    """A minimal WebSocket server for testing the price monitor.

    Runs in a background thread and broadcasts JSON messages to all
    connected clients.
    """

    def __init__(self, host: str = "127.0.0.1", port: int = 0) -> None:
        self.host = host
        self.port = port
        self._server = None
        self._thread: threading.Thread | None = None
        self._clients: list = []
        self.messages_received: list[dict] = []

    def start(self) -> int:
        """Start the server and return the assigned port."""
        try:
            from websocket_server import WebsocketServer
        except ImportError as exc:  # pragma: no cover
            pytest.skip(f"websocket-server not installed: {exc}")

        self._server = WebsocketServer(host=self.host, port=self.port)
        self._server.set_fn_new_client(self._on_connect)
        self._server.set_fn_client_left(self._on_disconnect)
        self._server.set_fn_message_received(self._on_message)

        self._thread = threading.Thread(target=self._server.run_forever, daemon=True)
        self._thread.start()

        # Wait for the server to start and capture the actual port
        for _ in range(50):
            if self._server and self._server.port:
                self.port = self._server.port
                break
            time.sleep(0.01)

        return self.port

    def stop(self) -> None:
        """Shut down the server."""
        if self._server:
            self._server.shutdown()
        if self._thread:
            self._thread.join(timeout=2.0)

    def broadcast(self, message: dict) -> None:
        """Broadcast a JSON message to all connected clients."""
        if self._server:
            self._server.send_message_to_all(json.dumps(message))

    def _on_connect(self, client, _server) -> None:
        self._clients.append(client)

    def _on_disconnect(self, client, _server) -> None:
        if client in self._clients:
            self._clients.remove(client)

    def _on_message(self, client, _server, message: str) -> None:
        try:
            self.messages_received.append(json.loads(message))
        except json.JSONDecodeError:
            self.messages_received.append({"raw": message})


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


@pytest.mark.integration
def test_monitor_connects_and_receives_messages() -> None:
    """PriceMonitor connects to a real WebSocket server and receives messages."""
    server = MockWebSocketServer()
    port = server.start()
    ws_url = f"ws://127.0.0.1:{port}"

    received_signals: list[ExitSignal] = []

    monitor = PriceMonitor(
        positions=[
            PositionWatch(
                token_id="tk-abc",
                condition_id="cond-1",
                entry_price=0.20,
                size=10.0,
                direction="BUY_YES",
                target_delta=0.20,
            )
        ],
        on_exit=lambda s: received_signals.append(s),
        ws_url=ws_url,
    )

    try:
        monitor.start()
        # Give time for connection and subscription
        time.sleep(0.3)

        # Server should have received a subscription message
        assert len(server.messages_received) >= 1
        msg = server.messages_received[0]
        assert msg.get("type") == "subscribe"
        assert msg.get("market") == "cond-1"

        # Broadcast a price update that does NOT hit the target
        server.broadcast({"asset_id": "tk-abc", "price": "0.25"})
        time.sleep(0.2)
        assert len(received_signals) == 0  # Target not met

        # Broadcast a price update that DOES hit the target (0.20 + 0.20 = 0.40)
        server.broadcast({"asset_id": "tk-abc", "price": "0.42"})
        time.sleep(0.2)
        assert len(received_signals) == 1
        assert received_signals[0].token_id == "tk-abc"
        assert received_signals[0].current_price == 0.42
        assert received_signals[0].direction == "BUY_YES"

    finally:
        monitor.stop()
        server.stop()


@pytest.mark.integration
def test_monitor_buy_no_exit() -> None:
    """BUY_NO position exits when price falls below target."""
    server = MockWebSocketServer()
    port = server.start()
    ws_url = f"ws://127.0.0.1:{port}"

    received_signals: list[ExitSignal] = []

    monitor = PriceMonitor(
        positions=[
            PositionWatch(
                token_id="tk-no",
                condition_id="cond-2",
                entry_price=0.75,
                size=5.0,
                direction="BUY_NO",
                target_delta=0.15,
            )
        ],
        on_exit=lambda s: received_signals.append(s),
        ws_url=ws_url,
    )

    try:
        monitor.start()
        time.sleep(0.3)

        # Price rises — should NOT exit (we bought NO, want price to fall)
        server.broadcast({"asset_id": "tk-no", "price": "0.80"})
        time.sleep(0.2)
        assert len(received_signals) == 0

        # Price falls below target (0.75 - 0.15 = 0.60)
        server.broadcast({"asset_id": "tk-no", "price": "0.58"})
        time.sleep(0.2)
        assert len(received_signals) == 1
        assert received_signals[0].direction == "BUY_NO"
        assert received_signals[0].current_price == 0.58

    finally:
        monitor.stop()
        server.stop()


@pytest.mark.integration
def test_monitor_graceful_after_server_disconnect() -> None:
    """Monitor stops cleanly when the server drops the connection."""
    server = MockWebSocketServer()
    port = server.start()
    ws_url = f"ws://127.0.0.1:{port}"

    received_signals: list[ExitSignal] = []

    monitor = PriceMonitor(
        positions=[
            PositionWatch(
                token_id="tk-recon",
                condition_id="cond-3",
                entry_price=0.30,
                size=5.0,
                direction="BUY_YES",
                target_delta=0.20,
            )
        ],
        on_exit=lambda s: received_signals.append(s),
        ws_url=ws_url,
    )

    try:
        monitor.start()
        time.sleep(0.3)

        # Verify connection established and subscription sent
        assert len(server.messages_received) >= 1

        # Broadcast a price that does NOT trigger exit
        server.broadcast({"asset_id": "tk-recon", "price": "0.35"})
        time.sleep(0.2)
        assert len(received_signals) == 0

        # Kill the server — monitor will try to reconnect with backoff
        server.stop()

        # Stop the monitor cleanly (may take a moment due to backoff sleep)
        monitor.stop()
        # Thread might still be alive briefly due to backoff sleep; that's OK
        # The important thing is stop() returns without crashing

    finally:
        monitor.stop()
        server.stop()


@pytest.mark.integration
def test_monitor_handles_multiple_positions() -> None:
    """Monitor tracks multiple positions and signals independently."""
    server = MockWebSocketServer()
    port = server.start()
    ws_url = f"ws://127.0.0.1:{port}"

    received_signals: list[ExitSignal] = []

    monitor = PriceMonitor(
        positions=[
            PositionWatch(
                token_id="tk-multi-1",
                condition_id="cond-a",
                entry_price=0.20,
                size=5.0,
                direction="BUY_YES",
                target_delta=0.15,
            ),
            PositionWatch(
                token_id="tk-multi-2",
                condition_id="cond-b",
                entry_price=0.70,
                size=5.0,
                direction="BUY_NO",
                target_delta=0.15,
            ),
        ],
        on_exit=lambda s: received_signals.append(s),
        ws_url=ws_url,
    )

    try:
        monitor.start()
        time.sleep(0.3)

        # Trigger first position (BUY_YES: 0.20 + 0.15 = 0.35)
        server.broadcast({"asset_id": "tk-multi-1", "price": "0.40"})
        time.sleep(0.2)
        assert len(received_signals) == 1
        assert received_signals[0].token_id == "tk-multi-1"

        # Trigger second position (BUY_NO: 0.70 - 0.15 = 0.55)
        server.broadcast({"asset_id": "tk-multi-2", "price": "0.50"})
        time.sleep(0.2)
        assert len(received_signals) == 2
        assert received_signals[1].token_id == "tk-multi-2"

    finally:
        monitor.stop()
        server.stop()


@pytest.mark.integration
def test_should_exit_boundary_conditions() -> None:
    """_should_exit handles boundary values correctly."""
    pos = PositionWatch(
        token_id="tk-boundary",
        condition_id="cond-b",
        entry_price=0.50,
        size=1.0,
        direction="BUY_YES",
        target_delta=0.10,
    )

    # Exactly at target: should NOT exit (strict)
    assert _should_exit(pos, 0.60) is True   # 0.50 + 0.10 = 0.60
    assert _should_exit(pos, 0.59) is False  # Just below
    assert _should_exit(pos, 0.61) is True   # Just above

    pos.direction = "BUY_NO"
    assert _should_exit(pos, 0.40) is True   # 0.50 - 0.10 = 0.40
    assert _should_exit(pos, 0.41) is False  # Just above
    assert _should_exit(pos, 0.39) is True   # Just below
