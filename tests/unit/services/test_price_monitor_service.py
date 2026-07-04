"""Unit tests for the WebSocket price monitor service (T-049)."""

from __future__ import annotations

import asyncio
import json
import os
from typing import Any
from unittest.mock import patch

import pytest

os.environ["_WEATHER_BOT_SKIP_IMPORT_VALIDATION"] = "1"

from weather_forecast.services import ServiceStatus
from weather_forecast.services.position_monitor import (
    PositionMonitorService,
    PositionWatch,
    PriceMonitorConfig,
    _should_exit,
    _should_stop_loss,
)

# ---------------------------------------------------------------------------
# Fake WebSocket
# ---------------------------------------------------------------------------


class FakeWS:
    """Async context manager + async iterator used to drive the WS loop.

    The connect factory returns a list of these (one per reconnect
    attempt); each yields a script of messages. After the script is
    exhausted, the next ``__anext__`` raises :class:`StopAsyncIteration`,
    the ``async with`` block exits, and the service enters the
    backoff sleep before reconnecting.
    """

    def __init__(self, messages: list[str] | None = None) -> None:
        self._messages = list(messages or [])
        self.sent: list[str] = []
        self.entered = False
        self.exited = False
        self._i = 0

    async def __aenter__(self) -> FakeWS:
        self.entered = True
        return self

    async def __aexit__(self, *exc_info: Any) -> None:
        self.exited = True

    async def send(self, message: str) -> None:
        self.sent.append(message)

    def __aiter__(self) -> FakeWS:
        return self

    async def __anext__(self) -> str:
        if self._i >= len(self._messages):
            raise StopAsyncIteration
        msg = self._messages[self._i]
        self._i += 1
        return msg


def make_fake_ws_factory(scripts: list[list[str]]) -> Any:
    """Build a ``websockets.connect`` factory that returns FakeWS in order.

    The factory is called once per connect attempt; each call returns
    a new FakeWS with the next script. Stops yielding once the script
    list is exhausted (subsequent calls return an empty FakeWS that
    just exits the context manager — the WS loop sleeps + reconnects).
    """
    queue: list[list[str]] = list(scripts)

    def factory(*_args: Any, **_kwargs: Any) -> FakeWS:
        if queue:
            return FakeWS(queue.pop(0))
        return FakeWS([])

    return factory


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _row(
    *,
    token_id: str = "tk-abc",
    condition_id: str = "cond-1",
    side: str = "BUY",
    entry_price: float = 0.25,
    size: float = 10.0,
    current_price: float | None = 0.30,
) -> dict[str, Any]:
    return {
        "id": 1,
        "trade_id": "t-1",
        "condition_id": condition_id,
        "token_id": token_id,
        "entry_price": entry_price,
        "current_price": current_price,
        "size": size,
        "opened_at": "2026-07-03T00:00:00",
        "trade_side": side,
        "market_question": "Will the highest temp in London be 20°C or below?",
    }


def _patched_db(rows: list[dict[str, Any]]) -> Any:
    """Return a context-manager that patches the DB layer the service uses."""

    async def fake_get_async_connection(*_args: Any, **_kwargs: Any) -> _FakeConn:
        return _FakeConn(rows)

    class _CM:
        def __enter__(self) -> _CM:
            self._conn_patcher = patch(
                "weather_forecast.services.position_monitor.async_connection.get_async_connection",
                fake_get_async_connection,
            )
            self._conn_patcher.__enter__()
            return self

        def __exit__(self, *exc: Any) -> None:
            self._conn_patcher.__exit__(*exc)

    return _CM()


class _FakeConn:
    """Stand-in for an :class:`AsyncConnection`.

    The service does ``conn = await get_async_connection()`` then
    ``await conn.execute(...)`` and ``await conn.close()`` (no
    ``async with``). So we return a plain object with those two
    awaitable methods.
    """

    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self._rows = rows

    async def execute(self, _sql: str, _params: Any = None) -> _FakeCursor:
        return _FakeCursor(self._rows)

    async def close(self) -> None:
        return None


class _FakeCursor:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self._rows = list(rows)

    async def fetchall(self) -> list[dict[str, Any]]:
        return list(self._rows)


# ---------------------------------------------------------------------------
# _should_exit
# ---------------------------------------------------------------------------


class TestShouldExit:
    """Tests for _should_exit helper."""

    def test_buy_yes_exit_when_price_rises(self) -> None:
        pos = PositionWatch(
            token_id="tk-1",
            condition_id="c",
            entry_price=0.20,
            size=1.0,
            direction="BUY_YES",
            target_delta=0.20,
        )
        assert _should_exit(pos, 0.40) is True
        assert _should_exit(pos, 0.41) is True
        assert _should_exit(pos, 0.39) is False
        assert _should_exit(pos, 0.20) is False

    def test_buy_no_exit_when_price_falls(self) -> None:
        pos = PositionWatch(
            token_id="tk-1",
            condition_id="c",
            entry_price=0.80,
            size=1.0,
            direction="BUY_NO",
            target_delta=0.20,
        )
        assert _should_exit(pos, 0.60) is True
        assert _should_exit(pos, 0.59) is True
        assert _should_exit(pos, 0.61) is False
        assert _should_exit(pos, 0.80) is False

    def test_default_target_delta(self) -> None:
        pos = PositionWatch(
            token_id="tk-1",
            condition_id="c",
            entry_price=0.30,
            size=1.0,
            direction="BUY_YES",
        )
        assert pos.target_delta == 0.20
        assert _should_exit(pos, 0.50) is True

    def test_unknown_direction_never_exits(self) -> None:
        pos = PositionWatch(
            token_id="tk-1",
            condition_id="c",
            entry_price=0.30,
            size=1.0,
            direction="BUY_WHATEVER",  # type: ignore[arg-type]
        )
        assert _should_exit(pos, 0.99) is False
        assert _should_exit(pos, 0.01) is False


class TestShouldStopLoss:
    """Tests for _should_stop_loss helper."""

    def test_buy_yes_stop_when_price_falls(self) -> None:
        pos = PositionWatch(
            token_id="tk-1",
            condition_id="c",
            entry_price=0.50,
            size=1.0,
            direction="BUY_YES",
            stop_loss_delta=0.20,
        )
        assert _should_stop_loss(pos, 0.30) is True
        assert _should_stop_loss(pos, 0.29) is True
        assert _should_stop_loss(pos, 0.31) is False
        assert _should_stop_loss(pos, 0.50) is False

    def test_buy_no_stop_when_price_rises(self) -> None:
        pos = PositionWatch(
            token_id="tk-1",
            condition_id="c",
            entry_price=0.50,
            size=1.0,
            direction="BUY_NO",
            stop_loss_delta=0.20,
        )
        assert _should_stop_loss(pos, 0.70) is True
        assert _should_stop_loss(pos, 0.71) is True
        assert _should_stop_loss(pos, 0.69) is False
        assert _should_stop_loss(pos, 0.50) is False

    def test_default_stop_loss_delta(self) -> None:
        pos = PositionWatch(
            token_id="tk-1",
            condition_id="c",
            entry_price=0.50,
            size=1.0,
            direction="BUY_YES",
        )
        assert pos.stop_loss_delta == 0.20
        assert _should_stop_loss(pos, 0.30) is True

    def test_unknown_direction_never_stops(self) -> None:
        pos = PositionWatch(
            token_id="tk-1",
            condition_id="c",
            entry_price=0.50,
            size=1.0,
            direction="BUY_WHATEVER",  # type: ignore[arg-type]
        )
        assert _should_stop_loss(pos, 0.01) is False
        assert _should_stop_loss(pos, 0.99) is False


# ---------------------------------------------------------------------------
# PositionWatch + ExitSignal
# ---------------------------------------------------------------------------


class TestPositionWatch:
    def test_default_target_delta(self) -> None:
        assert (
            PositionWatch(
                token_id="t",
                condition_id="c",
                entry_price=0.5,
                size=1.0,
                direction="BUY_YES",
            ).target_delta
            == 0.20
        )

    def test_explicit_target_delta(self) -> None:
        assert (
            PositionWatch(
                token_id="t",
                condition_id="c",
                entry_price=0.5,
                size=1.0,
                direction="BUY_YES",
                target_delta=0.42,
            ).target_delta
            == 0.42
        )

    def test_default_stop_loss_delta(self) -> None:
        assert (
            PositionWatch(
                token_id="t",
                condition_id="c",
                entry_price=0.5,
                size=1.0,
                direction="BUY_YES",
            ).stop_loss_delta
            == 0.20
        )

    def test_explicit_stop_loss_delta(self) -> None:
        assert (
            PositionWatch(
                token_id="t",
                condition_id="c",
                entry_price=0.5,
                size=1.0,
                direction="BUY_YES",
                stop_loss_delta=0.15,
            ).stop_loss_delta
            == 0.15
        )


# ---------------------------------------------------------------------------
# Service: construction
# ---------------------------------------------------------------------------


class TestServiceConstruction:
    def test_initial_status_is_stopped(self) -> None:
        svc = PositionMonitorService(PriceMonitorConfig())
        assert svc.status == ServiceStatus.STOPPED

    def test_service_id_and_name(self) -> None:
        svc = PositionMonitorService(PriceMonitorConfig())
        assert svc.service_id == "price_monitor"
        assert svc.name == "WebSocket Price Monitor"

    def test_default_price_target_delta(self) -> None:
        assert PositionMonitorService(PriceMonitorConfig())._config.price_target_delta == 0.20

    def test_custom_price_target_delta(self) -> None:
        assert (
            PositionMonitorService(
                PriceMonitorConfig(price_target_delta=0.42)
            )._config.price_target_delta
            == 0.42
        )

    def test_default_stop_loss_delta(self) -> None:
        assert PositionMonitorService(PriceMonitorConfig())._config.stop_loss_delta == 0.20

    def test_custom_stop_loss_delta(self) -> None:
        assert (
            PositionMonitorService(PriceMonitorConfig(stop_loss_delta=0.15))._config.stop_loss_delta
            == 0.15
        )


# ---------------------------------------------------------------------------
# Service: _run with no open positions
# ---------------------------------------------------------------------------


class TestRunNoPositions:
    async def test_returns_immediately_and_marks_stopped(self) -> None:
        with _patched_db([]):
            svc = PositionMonitorService(PriceMonitorConfig())
            await svc._run()
        assert svc.status == ServiceStatus.STOPPED
        assert svc._positions == {}

    async def test_does_not_connect_websockets(self) -> None:
        with (
            _patched_db([]),
            patch(
                "weather_forecast.services.position_monitor.websockets.connect",
            ) as mock_connect,
        ):
            svc = PositionMonitorService(PriceMonitorConfig())
            await svc._run()
        mock_connect.assert_not_called()


# ---------------------------------------------------------------------------
# Service: _run with open positions
# ---------------------------------------------------------------------------


class TestRunWithPositions:
    async def test_marks_running_and_populates_positions(self) -> None:
        rows = [_row(token_id="tk-1"), _row(token_id="tk-2", side="SELL")]
        with _patched_db(rows):
            factory = make_fake_ws_factory([[]])
            with patch(
                "weather_forecast.services.position_monitor.websockets.connect",
                factory,
            ):
                svc = PositionMonitorService(PriceMonitorConfig())
                # Use the base class's start() so the done-callback is wired.
                await svc.start()
                # Wait for RUNNING.
                for _ in range(20):
                    if svc.status == ServiceStatus.RUNNING:
                        break
                    await asyncio.sleep(0.01)
                assert svc.status == ServiceStatus.RUNNING
                assert set(svc._positions) == {"tk-1", "tk-2"}
                # Stop cleanly.
                await svc.stop()
        assert svc.status == ServiceStatus.STOPPED

    async def test_buy_maps_to_buy_yes(self) -> None:
        with _patched_db([_row(side="BUY")]):
            factory = make_fake_ws_factory([[]])
            with patch(
                "weather_forecast.services.position_monitor.websockets.connect",
                factory,
            ):
                svc = PositionMonitorService(PriceMonitorConfig())
                task = asyncio.create_task(svc._run())
                await asyncio.sleep(0.05)
                assert svc._positions["tk-abc"].direction == "BUY_YES"
                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await task

    async def test_sell_maps_to_buy_no(self) -> None:
        with _patched_db([_row(side="SELL")]):
            factory = make_fake_ws_factory([[]])
            with patch(
                "weather_forecast.services.position_monitor.websockets.connect",
                factory,
            ):
                svc = PositionMonitorService(PriceMonitorConfig())
                task = asyncio.create_task(svc._run())
                await asyncio.sleep(0.05)
                assert svc._positions["tk-abc"].direction == "BUY_NO"
                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await task

    async def test_uses_price_target_delta(self) -> None:
        with _patched_db([_row()]):
            factory = make_fake_ws_factory([[]])
            with patch(
                "weather_forecast.services.position_monitor.websockets.connect",
                factory,
            ):
                svc = PositionMonitorService(PriceMonitorConfig(price_target_delta=0.42))
                task = asyncio.create_task(svc._run())
                await asyncio.sleep(0.05)
                assert svc._positions["tk-abc"].target_delta == 0.42
                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await task

    async def test_uses_stop_loss_delta(self) -> None:
        with _patched_db([_row()]):
            factory = make_fake_ws_factory([[]])
            with patch(
                "weather_forecast.services.position_monitor.websockets.connect",
                factory,
            ):
                svc = PositionMonitorService(PriceMonitorConfig(stop_loss_delta=0.15))
                task = asyncio.create_task(svc._run())
                await asyncio.sleep(0.05)
                assert svc._positions["tk-abc"].stop_loss_delta == 0.15
                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await task

    async def test_subscribes_to_each_condition_id(self) -> None:
        rows = [
            _row(token_id="tk-1", condition_id="cond-A"),
            _row(token_id="tk-2", condition_id="cond-B"),
        ]
        with _patched_db(rows):
            captured: list[FakeWS] = []
            queue: list[list[str]] = [[]]
            sent_messages: list[str] = []

            def factory(*_a: Any, **_k: Any) -> FakeWS:
                ws = FakeWS(queue.pop(0) if queue else [])
                captured.append(ws)
                original_send = ws.send

                async def send_capture(msg: str) -> None:
                    sent_messages.append(msg)
                    await original_send(msg)

                ws.send = send_capture  # type: ignore[method-assign]
                return ws

            with patch(
                "weather_forecast.services.position_monitor.websockets.connect",
                factory,
            ):
                svc = PositionMonitorService(PriceMonitorConfig())
                task = asyncio.create_task(svc._run())
                await asyncio.sleep(0.05)
                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await task

        assert len(sent_messages) == 2
        cids = {json.loads(m)["market"] for m in sent_messages}
        assert cids == {"cond-A", "cond-B"}


# ---------------------------------------------------------------------------
# Service: _handle_message
# ---------------------------------------------------------------------------


class TestHandleMessage:
    def _build(self) -> PositionMonitorService:
        svc = PositionMonitorService(PriceMonitorConfig(price_target_delta=0.20))
        svc._positions["tk-abc"] = PositionWatch(
            token_id="tk-abc",
            condition_id="cond-1",
            entry_price=0.25,
            size=10.0,
            direction="BUY_YES",
        )
        return svc

    def test_emits_exit_signal_and_removes_position(self) -> None:
        from weather_forecast.services.position_monitor import ExitSignal

        signals: list[ExitSignal] = []
        svc = self._build()
        svc._on_exit = signals.append  # type: ignore[method-assign]
        svc._handle_message(json.dumps({"asset_id": "tk-abc", "price": "0.46"}))
        assert len(signals) == 1
        assert signals[0].token_id == "tk-abc"
        assert signals[0].entry_price == 0.25
        assert signals[0].current_price == 0.46
        assert signals[0].direction == "BUY_YES"
        assert signals[0].reason == "take_profit"
        assert "tk-abc" not in svc._positions

    def test_emits_stop_loss_signal_and_removes_position(self) -> None:
        from weather_forecast.services.position_monitor import ExitSignal

        signals: list[ExitSignal] = []
        svc = self._build()
        svc._on_exit = signals.append  # type: ignore[method-assign]
        svc._handle_message(json.dumps({"asset_id": "tk-abc", "price": "0.04"}))
        assert len(signals) == 1
        assert signals[0].token_id == "tk-abc"
        assert signals[0].reason == "stop_loss"
        assert signals[0].current_price == 0.04
        assert "tk-abc" not in svc._positions

    def test_ignores_unknown_token(self) -> None:
        from weather_forecast.services.position_monitor import ExitSignal

        signals: list[ExitSignal] = []
        svc = self._build()
        svc._on_exit = signals.append  # type: ignore[method-assign]
        svc._handle_message(json.dumps({"asset_id": "tk-other", "price": "0.99"}))
        assert signals == []
        assert "tk-abc" in svc._positions

    def test_ignores_non_json(self) -> None:
        from weather_forecast.services.position_monitor import ExitSignal

        signals: list[ExitSignal] = []
        svc = self._build()
        svc._on_exit = signals.append  # type: ignore[method-assign]
        svc._handle_message("not json")
        assert signals == []

    def test_ignores_missing_price(self) -> None:
        from weather_forecast.services.position_monitor import ExitSignal

        signals: list[ExitSignal] = []
        svc = self._build()
        svc._on_exit = signals.append  # type: ignore[method-assign]
        svc._handle_message(json.dumps({"asset_id": "tk-abc", "other": "data"}))
        assert signals == []

    def test_ignores_missing_token_id(self) -> None:
        from weather_forecast.services.position_monitor import ExitSignal

        signals: list[ExitSignal] = []
        svc = self._build()
        svc._on_exit = signals.append  # type: ignore[method-assign]
        svc._handle_message(json.dumps({"price": "0.50"}))
        assert signals == []

    def test_ignores_non_numeric_price(self) -> None:
        from weather_forecast.services.position_monitor import ExitSignal

        signals: list[ExitSignal] = []
        svc = self._build()
        svc._on_exit = signals.append  # type: ignore[method-assign]
        svc._handle_message(json.dumps({"asset_id": "tk-abc", "price": "oops"}))
        assert signals == []

    def test_accepts_mid_field(self) -> None:
        from weather_forecast.services.position_monitor import ExitSignal

        signals: list[ExitSignal] = []
        svc = self._build()
        svc._on_exit = signals.append  # type: ignore[method-assign]
        svc._handle_message(json.dumps({"asset_id": "tk-abc", "mid": "0.46"}))
        assert len(signals) == 1

    def test_no_signal_when_target_not_met(self) -> None:
        from weather_forecast.services.position_monitor import ExitSignal

        signals: list[ExitSignal] = []
        svc = self._build()
        svc._on_exit = signals.append  # type: ignore[method-assign]
        svc._handle_message(json.dumps({"asset_id": "tk-abc", "price": "0.30"}))
        assert signals == []
        assert "tk-abc" in svc._positions

    def test_callback_exception_handled(self) -> None:
        from weather_forecast.services.position_monitor import ExitSignal

        def bad_cb(_s: ExitSignal) -> None:
            raise RuntimeError("callback error")

        svc = self._build()
        svc._on_exit = bad_cb  # type: ignore[method-assign]
        # Should not raise
        svc._handle_message(json.dumps({"asset_id": "tk-abc", "price": "0.46"}))
        # Position should still be removed
        assert "tk-abc" not in svc._positions


# ---------------------------------------------------------------------------
# Service: reconnection
# ---------------------------------------------------------------------------


class TestReconnection:
    async def test_reconnect_after_connection_closed(self) -> None:
        """A ConnectionClosed from the first script triggers a reconnect."""
        with _patched_db([_row()]):
            connect_calls: list[int] = []
            queue: list[list[str]] = [[], []]  # two empty scripts (just connect + exit)

            def factory(*_a: Any, **_k: Any) -> FakeWS:
                connect_calls.append(len(connect_calls) + 1)
                # First call: raise ConnectionClosed on first message
                if connect_calls[-1] == 1:

                    class _ConnClosed(FakeWS):
                        async def __anext__(self) -> str:  # type: ignore[override]
                            from websockets.exceptions import ConnectionClosed

                            raise ConnectionClosed(None, None)  # type: ignore[arg-type]

                    return _ConnClosed([])
                return FakeWS(queue.pop(0) if queue else [])

            with (
                patch(
                    "weather_forecast.services.position_monitor.websockets.connect",
                    factory,
                ),
                patch(
                    "weather_forecast.services.position_monitor._INITIAL_BACKOFF_SECONDS",
                    0.01,
                ),
            ):
                svc = PositionMonitorService(PriceMonitorConfig())
                task = asyncio.create_task(svc._run())
                # Wait for at least 2 connect attempts
                for _ in range(50):
                    await asyncio.sleep(0.02)
                    if len(connect_calls) >= 2:
                        break
                assert len(connect_calls) >= 2
                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await task


# ---------------------------------------------------------------------------
# Service: lifecycle via the base class's default start/stop
# ---------------------------------------------------------------------------


class TestLifecycle:
    async def test_no_positions_runs_to_completion_and_marks_stopped(self) -> None:
        with _patched_db([]):
            svc = PositionMonitorService(PriceMonitorConfig())
            await svc.start()
            # Let the task run to completion
            for _ in range(20):
                if svc.task is None or svc.task.done():
                    break
                await asyncio.sleep(0.01)
            assert svc.status == ServiceStatus.STOPPED
            assert svc.task is None or svc.task.done()

    async def test_with_positions_cancellation_closes_ws(self) -> None:
        with _patched_db([_row()]):
            factory = make_fake_ws_factory([[]])
            with (
                patch(
                    "weather_forecast.services.position_monitor.websockets.connect",
                    factory,
                ),
                patch(
                    "weather_forecast.services.position_monitor._INITIAL_BACKOFF_SECONDS",
                    0.01,
                ),
            ):
                svc = PositionMonitorService(PriceMonitorConfig())
                await svc.start()
                # Wait for RUNNING
                for _ in range(20):
                    if svc.status == ServiceStatus.RUNNING:
                        break
                    await asyncio.sleep(0.01)
                assert svc.status == ServiceStatus.RUNNING
                # Stop (cancels the task)
                await svc.stop()
        assert svc.status == ServiceStatus.STOPPED

    async def test_stop_before_start_is_noop(self) -> None:
        svc = PositionMonitorService(PriceMonitorConfig())
        await svc.stop()
        assert svc.status == ServiceStatus.STOPPED
