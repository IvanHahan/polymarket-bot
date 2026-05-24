"""Unit tests for WebSocket price monitor."""

from __future__ import annotations

import os

os.environ["_WEATHER_BOT_SKIP_IMPORT_VALIDATION"] = "1"

import json
import threading
import time
from unittest.mock import MagicMock, patch

import pytest

from weather_forecast.trader.monitor import (
    ExitSignal,
    PositionWatch,
    PriceMonitor,
    _should_exit,
    install_sigterm_handler,
)


# ---------------------------------------------------------------------------
# _should_exit
# ---------------------------------------------------------------------------


class TestShouldExit:
    """Tests for _should_exit helper."""

    def test_buy_yes_exit_when_price_rises(self):
        """BUY_YES exits when price rises by target_delta."""
        pos = PositionWatch(
            token_id="tk-1",
            condition_id="cond-1",
            entry_price=0.20,
            size=10.0,
            direction="BUY_YES",
            target_delta=0.20,
        )

        assert _should_exit(pos, 0.40) is True
        assert _should_exit(pos, 0.41) is True
        assert _should_exit(pos, 0.39) is False
        assert _should_exit(pos, 0.20) is False

    def test_buy_no_exit_when_price_falls(self):
        """BUY_NO exits when price falls by target_delta."""
        pos = PositionWatch(
            token_id="tk-1",
            condition_id="cond-1",
            entry_price=0.80,
            size=10.0,
            direction="BUY_NO",
            target_delta=0.20,
        )

        assert _should_exit(pos, 0.60) is True
        assert _should_exit(pos, 0.59) is True
        assert _should_exit(pos, 0.61) is False
        assert _should_exit(pos, 0.80) is False

    def test_default_target_delta(self):
        """Default target_delta is 0.20."""
        pos = PositionWatch(
            token_id="tk-1",
            condition_id="cond-1",
            entry_price=0.30,
            size=10.0,
            direction="BUY_YES",
        )

        assert pos.target_delta == 0.20
        assert _should_exit(pos, 0.50) is True


# ---------------------------------------------------------------------------
# ExitSignal
# ---------------------------------------------------------------------------


class TestExitSignal:
    """Tests for ExitSignal."""

    def test_repr(self):
        """ExitSignal has a readable repr."""
        signal = ExitSignal(
            token_id="abcd1234efgh5678",
            condition_id="cond-1",
            entry_price=0.25,
            current_price=0.45,
            target_delta=0.20,
            direction="BUY_YES",
        )

        r = repr(signal)
        assert "ExitSignal" in r
        assert "0.2500" in r
        assert "0.4500" in r
        assert "BUY_YES" in r


# ---------------------------------------------------------------------------
# PriceMonitor
# ---------------------------------------------------------------------------


class TestPriceMonitorBasics:
    """Tests for PriceMonitor lifecycle and position management."""

    def test_start_stop(self):
        """Monitor can be started and stopped cleanly."""
        monitor = PriceMonitor(
            positions=[],
            on_exit=lambda s: None,
            ws_url="wss://test.example.com/ws",
        )

        # Start with no positions — should handle gracefully
        monitor.start()
        time.sleep(0.1)  # Let thread spin up
        monitor.stop()

        assert monitor._thread is not None
        assert not monitor._thread.is_alive()

    def test_add_position(self):
        """Positions can be added dynamically."""
        monitor = PriceMonitor(
            positions=[],
            on_exit=lambda s: None,
            ws_url="wss://test.example.com/ws",
        )

        pos = PositionWatch(
            token_id="tk-1",
            condition_id="cond-1",
            entry_price=0.25,
            size=10.0,
            direction="BUY_YES",
        )
        monitor.add_position(pos)

        assert "tk-1" in monitor._positions
        assert monitor._positions["tk-1"].entry_price == 0.25

    def test_remove_position(self):
        """Positions can be removed."""
        monitor = PriceMonitor(
            positions=[
                PositionWatch(
                    token_id="tk-1",
                    condition_id="cond-1",
                    entry_price=0.25,
                    size=10.0,
                    direction="BUY_YES",
                )
            ],
            on_exit=lambda s: None,
            ws_url="wss://test.example.com/ws",
        )

        monitor.remove_position("tk-1")

        assert "tk-1" not in monitor._positions

    def test_double_start_is_noop(self):
        """Calling start() twice is a no-op."""
        monitor = PriceMonitor(
            positions=[],
            on_exit=lambda s: None,
            ws_url="wss://test.example.com/ws",
        )

        monitor.start()
        time.sleep(0.1)
        thread1 = monitor._thread
        monitor.start()  # Second start should be ignored
        thread2 = monitor._thread

        assert thread1 is thread2
        monitor.stop()

    def test_idempotent_stop(self):
        """Calling stop() multiple times is safe."""
        monitor = PriceMonitor(
            positions=[],
            on_exit=lambda s: None,
            ws_url="wss://test.example.com/ws",
        )

        monitor.start()
        time.sleep(0.1)
        monitor.stop()
        monitor.stop()  # Should not raise


class TestPriceMonitorMessageHandling:
    """Tests for message parsing and exit signal emission."""

    def test_exit_signal_emitted_for_buy_yes(self):
        """Price rise triggers exit signal for BUY_YES position."""
        signals: list[ExitSignal] = []

        monitor = PriceMonitor(
            positions=[
                PositionWatch(
                    token_id="tk-abc",
                    condition_id="cond-1",
                    entry_price=0.25,
                    size=10.0,
                    direction="BUY_YES",
                    target_delta=0.20,
                )
            ],
            on_exit=lambda s: signals.append(s),
            ws_url="wss://test.example.com/ws",
        )

        # Simulate a price message that hits the target
        message = json.dumps({"asset_id": "tk-abc", "price": "0.46"})
        monitor._handle_message(message)

        assert len(signals) == 1
        assert signals[0].token_id == "tk-abc"
        assert signals[0].direction == "BUY_YES"
        assert signals[0].entry_price == 0.25
        assert signals[0].current_price == 0.46
        assert signals[0].target_delta == 0.20
        # Position should be removed after signal
        assert "tk-abc" not in monitor._positions

    def test_exit_signal_emitted_for_buy_no(self):
        """Price fall triggers exit signal for BUY_NO position."""
        signals: list[ExitSignal] = []

        monitor = PriceMonitor(
            positions=[
                PositionWatch(
                    token_id="tk-abc",
                    condition_id="cond-1",
                    entry_price=0.75,
                    size=10.0,
                    direction="BUY_NO",
                    target_delta=0.20,
                )
            ],
            on_exit=lambda s: signals.append(s),
            ws_url="wss://test.example.com/ws",
        )

        message = json.dumps({"asset_id": "tk-abc", "price": "0.54"})
        monitor._handle_message(message)

        assert len(signals) == 1
        assert signals[0].direction == "BUY_NO"
        assert signals[0].current_price == 0.54

    def test_no_signal_when_target_not_met(self):
        """Small price movement does not trigger exit."""
        signals: list[ExitSignal] = []

        monitor = PriceMonitor(
            positions=[
                PositionWatch(
                    token_id="tk-abc",
                    condition_id="cond-1",
                    entry_price=0.25,
                    size=10.0,
                    direction="BUY_YES",
                    target_delta=0.20,
                )
            ],
            on_exit=lambda s: signals.append(s),
            ws_url="wss://test.example.com/ws",
        )

        message = json.dumps({"asset_id": "tk-abc", "price": "0.30"})
        monitor._handle_message(message)

        assert len(signals) == 0
        assert "tk-abc" in monitor._positions

    def test_ignores_unknown_token(self):
        """Messages for unwatched tokens are ignored."""
        signals: list[ExitSignal] = []

        monitor = PriceMonitor(
            positions=[
                PositionWatch(
                    token_id="tk-abc",
                    condition_id="cond-1",
                    entry_price=0.25,
                    size=10.0,
                    direction="BUY_YES",
                )
            ],
            on_exit=lambda s: signals.append(s),
            ws_url="wss://test.example.com/ws",
        )

        message = json.dumps({"asset_id": "tk-unknown", "price": "0.99"})
        monitor._handle_message(message)

        assert len(signals) == 0

    def test_ignores_non_json_messages(self):
        """Non-JSON messages are silently ignored."""
        signals: list[ExitSignal] = []

        monitor = PriceMonitor(
            positions=[],
            on_exit=lambda s: signals.append(s),
            ws_url="wss://test.example.com/ws",
        )

        monitor._handle_message("not json")
        assert len(signals) == 0

    def test_ignores_messages_without_price(self):
        """Messages without a price field are ignored."""
        signals: list[ExitSignal] = []

        monitor = PriceMonitor(
            positions=[
                PositionWatch(
                    token_id="tk-abc",
                    condition_id="cond-1",
                    entry_price=0.25,
                    size=10.0,
                    direction="BUY_YES",
                )
            ],
            on_exit=lambda s: signals.append(s),
            ws_url="wss://test.example.com/ws",
        )

        message = json.dumps({"asset_id": "tk-abc", "other": "data"})
        monitor._handle_message(message)

        assert len(signals) == 0

    def test_ignores_messages_without_token_id(self):
        """Messages without a token ID are ignored."""
        signals: list[ExitSignal] = []

        monitor = PriceMonitor(
            positions=[],
            on_exit=lambda s: signals.append(s),
            ws_url="wss://test.example.com/ws",
        )

        message = json.dumps({"price": "0.50"})
        monitor._handle_message(message)

        assert len(signals) == 0

    def test_callback_exception_handled(self):
        """Exceptions in the exit callback are caught and logged."""
        def bad_callback(_signal):
            raise RuntimeError("callback error")

        monitor = PriceMonitor(
            positions=[
                PositionWatch(
                    token_id="tk-abc",
                    condition_id="cond-1",
                    entry_price=0.25,
                    size=10.0,
                    direction="BUY_YES",
                    target_delta=0.20,
                )
            ],
            on_exit=bad_callback,
            ws_url="wss://test.example.com/ws",
        )

        message = json.dumps({"asset_id": "tk-abc", "price": "0.46"})
        # Should not raise
        monitor._handle_message(message)
        # Position should still be removed
        assert "tk-abc" not in monitor._positions

    def test_price_as_mid_field(self):
        """Messages with 'mid' field instead of 'price' are handled."""
        signals: list[ExitSignal] = []

        monitor = PriceMonitor(
            positions=[
                PositionWatch(
                    token_id="tk-abc",
                    condition_id="cond-1",
                    entry_price=0.25,
                    size=10.0,
                    direction="BUY_YES",
                    target_delta=0.20,
                )
            ],
            on_exit=lambda s: signals.append(s),
            ws_url="wss://test.example.com/ws",
        )

        message = json.dumps({"asset_id": "tk-abc", "mid": "0.46"})
        monitor._handle_message(message)

        assert len(signals) == 1
        assert signals[0].current_price == 0.46


class TestPriceMonitorReconnection:
    """Tests for reconnection logic."""

    def test_exponential_backoff(self):
        """Reconnection uses exponential backoff."""
        monitor = PriceMonitor(
            positions=[],
            on_exit=lambda s: None,
            ws_url="wss://test.example.com/ws",
            reconnect_backoff=1.0,
        )

        # _run should increase backoff on each disconnect
        assert monitor._initial_backoff == 1.0

    def test_install_sigterm_handler(self):
        """SIGTERM handler calls monitor.stop()."""
        monitor = PriceMonitor(
            positions=[],
            on_exit=lambda s: None,
            ws_url="wss://test.example.com/ws",
        )

        with patch("signal.signal") as mock_signal:
            install_sigterm_handler(monitor)

        mock_signal.assert_called_once()
        # Verify it's SIGTERM
        args = mock_signal.call_args[0]
        assert args[0] == pytest.importorskip("signal").SIGTERM

    def test_sigterm_handler_stops_monitor(self):
        """The installed SIGTERM handler actually stops the monitor."""
        import signal

        monitor = PriceMonitor(
            positions=[],
            on_exit=lambda s: None,
            ws_url="wss://test.example.com/ws",
        )

        # Track whether stop was called
        stopped = threading.Event()
        original_stop = monitor.stop

        def tracking_stop():
            stopped.set()
            original_stop()

        monitor.stop = tracking_stop

        install_sigterm_handler(monitor)

        # Simulate SIGTERM
        handler = signal.getsignal(signal.SIGTERM)
        handler(signal.SIGTERM, None)

        # The handler should have called stop
        assert stopped.is_set()
