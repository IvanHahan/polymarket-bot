"""Unit tests for the WebSocket price monitor service (T-049, T-052).

The monitor owns the WebSocket lifecycle and the watch list, both driven
by :meth:`PositionMonitorService.refresh` (a DB reload + WS sub-task
gate). The event-bus subscription lives in the companion
:class:`~weather_forecast.services.position_watcher.PositionWatcher`
(see ``test_position_watcher.py``).
"""

from __future__ import annotations

import asyncio
import json
import os
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from websockets.exceptions import ConnectionClosed

os.environ["_WEATHER_BOT_SKIP_IMPORT_VALIDATION"] = "1"

from weather_forecast.events import reset_bus
from weather_forecast.services import ServiceStatus
from weather_forecast.services.position_monitor import (
    PositionMonitorService,
    PositionWatch,
    PriceMonitorConfig,
    _should_exit,
    _should_stop_loss,
)

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _reset_bus_each_test() -> None:
    reset_bus()


# ---------------------------------------------------------------------------
# Fake WebSocket
# ---------------------------------------------------------------------------


class FakeWS:
    """Async context manager + async iterator used to drive the WS loop."""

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
    """Build a ``websockets.connect`` factory that returns FakeWS in order."""
    queue: list[list[str]] = list(scripts)

    def factory(*_args: Any, **_kwargs: Any) -> FakeWS:
        if queue:
            return FakeWS(queue.pop(0))
        return FakeWS([])

    return factory


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _watch(
    *,
    token_id: str = "tk",
    condition_id: str = "cond-1",
    position_id: int = 1,
    entry_price: float = 0.20,
    size: float = 1.0,
    direction: str = "BUY_YES",
    target_delta: float = 0.20,
    stop_loss_delta: float = 0.20,
    fee_rate: float | None = None,
    open_fee: float = 0.0,
) -> PositionWatch:
    return PositionWatch(
        token_id=token_id,
        condition_id=condition_id,
        position_id=position_id,
        entry_price=entry_price,
        size=size,
        direction=direction,
        target_delta=target_delta,
        stop_loss_delta=stop_loss_delta,
        fee_rate=fee_rate,
        open_fee=open_fee,
    )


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
        "market_question": "Will the highest temp in London be 20C or below?",
    }


class _FakeCursor:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self._rows = list(rows)

    async def fetchall(self) -> list[dict[str, Any]]:
        return list(self._rows)


class _FakeConn:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self._rows = rows

    async def execute(self, _sql: str, _params: Any = None) -> _FakeCursor:
        return _FakeCursor(self._rows)

    async def close(self) -> None:
        return None


def _patched_db(rows: list[dict[str, Any]]) -> Any:
    """Patch the async DB layer the monitor uses in ``refresh()``."""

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


def _patched_db_raising() -> Any:
    """Patch the async DB layer to raise (simulates a DB outage)."""

    async def raising(*_args: Any, **_kwargs: Any) -> None:
        raise RuntimeError("db down")

    class _CM:
        def __enter__(self) -> _CM:
            self._conn_patcher = patch(
                "weather_forecast.services.position_monitor.async_connection.get_async_connection",
                raising,
            )
            self._conn_patcher.__enter__()
            return self

        def __exit__(self, *exc: Any) -> None:
            self._conn_patcher.__exit__(*exc)

    return _CM()


def _ws_cm(scripts: list[list[str]] | None = None) -> Any:
    """Context manager that patches ``websockets.connect`` with FakeWS."""
    factory = make_fake_ws_factory(scripts or [[]])

    class _CM:
        def __enter__(self) -> _CM:
            self._patcher = patch(
                "weather_forecast.services.position_monitor.websockets.connect", factory
            )
            self._patcher.__enter__()
            return self

        def __exit__(self, *exc: Any) -> None:
            self._patcher.__exit__(*exc)

    return _CM()


# ---------------------------------------------------------------------------
# _should_exit / _should_stop_loss
# ---------------------------------------------------------------------------


class TestShouldExit:
    def test_buy_yes_exit_when_price_rises(self) -> None:
        pos = _watch(entry_price=0.20, direction="BUY_YES", target_delta=0.20)
        assert _should_exit(pos, 0.40) is True
        assert _should_exit(pos, 0.41) is True
        assert _should_exit(pos, 0.39) is False
        assert _should_exit(pos, 0.20) is False

    def test_buy_no_exit_when_price_falls(self) -> None:
        pos = _watch(entry_price=0.80, direction="BUY_NO", target_delta=0.20)
        assert _should_exit(pos, 0.60) is True
        assert _should_exit(pos, 0.59) is True
        assert _should_exit(pos, 0.61) is False
        assert _should_exit(pos, 0.80) is False

    def test_default_target_delta(self) -> None:
        pos = _watch(entry_price=0.30, direction="BUY_YES")
        assert pos.target_delta == 0.20
        assert _should_exit(pos, 0.50) is True

    def test_unknown_direction_never_exits(self) -> None:
        pos = _watch(entry_price=0.30, direction="BUY_WHATEVER")  # type: ignore[arg-type]
        assert _should_exit(pos, 0.99) is False
        assert _should_exit(pos, 0.01) is False


class TestShouldExitFeeAware:
    """``_should_exit`` is fee-aware: a price-target hit does NOT trigger
    if the position would be net unprofitable after fees. This is the
    whole point of the refactor — without it, a small price move can
    be entirely consumed by the open + close fees, locking in a
    small loss for the operator.
    """

    def test_price_target_hit_but_net_negative_does_not_exit(self) -> None:
        """Entry 0.50, target +0.05 (price 0.55) on a 100-share position with
        fee_rate=0.05.

        Gross P&L at 0.55 = 5.00
        Open fee (at entry 0.50) = 100 * 0.05 * 0.5 * 0.5 = 1.25
        Close fee (at exit 0.55) = 100 * 0.05 * 0.55 * 0.45 = 1.2375
        Net P&L = 5.00 - 1.25 - 1.2375 = 2.5125 (still positive)

        A 0.01 price target is too small to fully cover the fees:
        Gross at 0.51 = 1.00
        Open fee 1.25
        Close fee at 0.51 = 100 * 0.05 * 0.51 * 0.49 = 1.2495
        Net = 1.00 - 1.25 - 1.2495 = -1.4995 (negative -> no exit)
        """
        pos = _watch(
            entry_price=0.50,
            size=100.0,
            direction="BUY_YES",
            target_delta=0.01,
            fee_rate=0.05,
            open_fee=1.25,  # already paid at open
        )
        # Price hits the (tiny) target but net P&L is negative.
        assert _should_exit(pos, 0.51) is False
        # Larger move: net P&L is positive -> exit fires.
        assert _should_exit(pos, 0.60) is True

    def test_exit_fires_when_price_target_and_fees_both_covered(self) -> None:
        """Standard happy path: target 0.20 hit, fees are small relative
        to the gross profit, net is comfortably positive -> exit.
        """
        pos = _watch(
            entry_price=0.50,
            size=100.0,
            direction="BUY_YES",
            target_delta=0.20,
            fee_rate=0.05,
            open_fee=1.25,
        )
        # At exit 0.70: gross 20, open fee 1.25, close fee 1.05, net 17.70
        assert _should_exit(pos, 0.70) is True

    def test_zero_fee_rate_skips_fee_check(self) -> None:
        """``fee_rate is None`` (pre-fee-tracking) or ``0`` (geopolitics): the
        fee check is skipped and only the price target matters.
        """
        pos = _watch(
            entry_price=0.50,
            size=100.0,
            direction="BUY_YES",
            target_delta=0.05,
            fee_rate=None,
            open_fee=0.0,
        )
        # Price target hit, no fees -> exit.
        assert _should_exit(pos, 0.55) is True
        # With fee_rate=0 also no fees.
        pos_zero = _watch(
            entry_price=0.50,
            size=100.0,
            direction="BUY_YES",
            target_delta=0.05,
            fee_rate=0.0,
            open_fee=0.0,
        )
        assert _should_exit(pos_zero, 0.55) is True

    def test_buy_no_direction_also_fee_aware(self) -> None:
        """SELL-side positions (BUY_NO) check net P&L the same way."""
        pos = _watch(
            entry_price=0.80,
            size=100.0,
            direction="BUY_NO",
            target_delta=0.01,
            fee_rate=0.05,
            # open fee at p=0.80: 100 * 0.05 * 0.8 * 0.2 = 0.80
            open_fee=0.80,
        )
        # Price drops to 0.79 (target hit, gross = 1.00). Close fee at
        # p=0.79: 100 * 0.05 * 0.79 * 0.21 = 0.8295. Net = 1.00 - 0.80
        # - 0.8295 = -0.6295. Negative -> no exit.
        assert _should_exit(pos, 0.79) is False
        # Larger drop: net positive.
        assert _should_exit(pos, 0.50) is True

    def test_high_size_makes_fees_meaningful(self) -> None:
        """A small price target on a large position can be eaten by fees
        even when the percentage move seems fine.
        """
        pos = _watch(
            entry_price=0.50,
            size=10000.0,  # 100x larger than the unit tests
            direction="BUY_YES",
            target_delta=0.01,
            fee_rate=0.05,
            # open fee at p=0.50: 10000 * 0.05 * 0.5 * 0.5 = 125
            open_fee=125.0,
        )
        # Gross at 0.51 = (0.51-0.50)*10000 = 100. Open 125, close at
        # 0.51 = 10000*0.05*0.51*0.49 = 124.95. Net = 100 - 125 -
        # 124.95 = -149.95 (negative -> no exit).
        assert _should_exit(pos, 0.51) is False
        # At 0.55: gross 500, close at 0.55 = 10000*0.05*0.55*0.45
        # = 123.75. Net = 500 - 125 - 123.75 = 251.25 (positive -> exit).
        assert _should_exit(pos, 0.55) is True


class TestShouldStopLoss:
    def test_buy_yes_stop_when_price_falls(self) -> None:
        pos = _watch(entry_price=0.50, direction="BUY_YES", stop_loss_delta=0.20)
        assert _should_stop_loss(pos, 0.30) is True
        assert _should_stop_loss(pos, 0.29) is True
        assert _should_stop_loss(pos, 0.31) is False
        assert _should_stop_loss(pos, 0.50) is False

    def test_buy_no_stop_when_price_rises(self) -> None:
        pos = _watch(entry_price=0.50, direction="BUY_NO", stop_loss_delta=0.20)
        assert _should_stop_loss(pos, 0.70) is True
        assert _should_stop_loss(pos, 0.71) is True
        assert _should_stop_loss(pos, 0.69) is False
        assert _should_stop_loss(pos, 0.50) is False

    def test_default_stop_loss_delta(self) -> None:
        pos = _watch(entry_price=0.50, direction="BUY_YES")
        assert pos.stop_loss_delta == 0.20
        assert _should_stop_loss(pos, 0.30) is True

    def test_unknown_direction_never_stops(self) -> None:
        pos = _watch(entry_price=0.50, direction="BUY_WHATEVER")  # type: ignore[arg-type]
        assert _should_stop_loss(pos, 0.01) is False
        assert _should_stop_loss(pos, 0.99) is False


# ---------------------------------------------------------------------------
# PositionWatch
# ---------------------------------------------------------------------------


class TestPositionWatch:
    def test_default_target_delta(self) -> None:
        assert _watch().target_delta == 0.20

    def test_explicit_target_delta(self) -> None:
        assert _watch(target_delta=0.42).target_delta == 0.42

    def test_default_stop_loss_delta(self) -> None:
        assert _watch().stop_loss_delta == 0.20

    def test_explicit_stop_loss_delta(self) -> None:
        assert _watch(stop_loss_delta=0.15).stop_loss_delta == 0.15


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

    def test_empty_watch_list_at_construction(self) -> None:
        svc = PositionMonitorService(PriceMonitorConfig())
        assert not svc.has_positions
        assert svc._positions == {}

    def test_default_deltas(self) -> None:
        assert PositionMonitorService(PriceMonitorConfig())._config.price_target_delta == 0.20

    def test_custom_deltas(self) -> None:
        svc = PositionMonitorService(
            PriceMonitorConfig(price_target_delta=0.42, stop_loss_delta=0.15)
        )
        assert svc._config.price_target_delta == 0.42
        assert svc._config.stop_loss_delta == 0.15


# ---------------------------------------------------------------------------
# Service: refresh (DB reload + WS gating)
# ---------------------------------------------------------------------------


class TestRefresh:
    async def test_loads_positions_from_db(self) -> None:
        rows = [_row(token_id="tk-1"), _row(token_id="tk-2", side="SELL")]
        svc = PositionMonitorService(PriceMonitorConfig())
        with _patched_db(rows):
            await svc.refresh()
        assert set(svc._positions) == {"tk-1", "tk-2"}

    async def test_buy_maps_to_buy_yes(self) -> None:
        svc = PositionMonitorService(PriceMonitorConfig())
        with _patched_db([_row(side="BUY")]):
            await svc.refresh()
        assert svc._positions["tk-abc"].direction == "BUY_YES"

    async def test_sell_maps_to_buy_no(self) -> None:
        svc = PositionMonitorService(PriceMonitorConfig())
        with _patched_db([_row(side="SELL")]):
            await svc.refresh()
        assert svc._positions["tk-abc"].direction == "BUY_NO"

    async def test_deltas_come_from_config(self) -> None:
        svc = PositionMonitorService(
            PriceMonitorConfig(price_target_delta=0.42, stop_loss_delta=0.15)
        )
        with _patched_db([_row()]):
            await svc.refresh()
        assert svc._positions["tk-abc"].target_delta == 0.42
        assert svc._positions["tk-abc"].stop_loss_delta == 0.15

    async def test_empty_db_clears_watch_list(self) -> None:
        svc = PositionMonitorService(PriceMonitorConfig())
        svc._positions["tk-1"] = _watch(token_id="tk-1")
        with _patched_db([]):
            await svc.refresh()
        assert svc._positions == {}

    async def test_db_error_keeps_existing_watch_list(self) -> None:
        svc = PositionMonitorService(PriceMonitorConfig())
        svc._positions["tk-1"] = _watch(token_id="tk-1")
        with _patched_db_raising():
            await svc.refresh()
        assert "tk-1" in svc._positions  # unchanged

    async def test_starts_ws_when_positions_appear(self) -> None:
        svc = PositionMonitorService(PriceMonitorConfig())
        with _ws_cm():
            with _patched_db([_row()]):
                await svc.refresh()
            assert svc._ws_task is not None and not svc._ws_task.done()
            await svc._stop_ws_loop()
        assert svc._ws_task is None

    async def test_stops_ws_when_list_empties(self) -> None:
        svc = PositionMonitorService(PriceMonitorConfig())
        with _ws_cm():
            with _patched_db([_row()]):
                await svc.refresh()
            assert svc._ws_task is not None
            with _patched_db([]):
                await svc.refresh()
            assert svc._ws_task is None

    async def test_subscribes_new_condition_on_active_connection(self) -> None:
        svc = PositionMonitorService(PriceMonitorConfig())
        svc._ws = FakeWS()  # pretend an active WS connection
        svc._positions["tk-old"] = _watch(token_id="tk-old", condition_id="cond-old")
        rows = [
            _row(token_id="tk-abc", condition_id="cond-new"),
            _row(token_id="tk-old", condition_id="cond-old"),
        ]
        with _patched_db(rows):
            await svc.refresh()
        sent = [json.loads(m)["market"] for m in svc._ws.sent]
        assert "cond-new" in sent  # newly added → subscribed
        assert "cond-old" not in sent  # already present → not re-subscribed


# ---------------------------------------------------------------------------
# Service: lifecycle (overridden start / stop)
# ---------------------------------------------------------------------------


class TestLifecycle:
    async def test_start_marks_running_and_refreshes(self) -> None:
        svc = PositionMonitorService(PriceMonitorConfig())
        with _patched_db([]):
            await svc.start()
            assert svc.status == ServiceStatus.RUNNING
            assert svc._positions == {}  # refresh ran (empty DB)
            await svc.stop()
        assert svc.status == ServiceStatus.STOPPED

    async def test_start_loads_positions_from_db(self) -> None:
        with _patched_db([_row(token_id="tk-1")]), _ws_cm():
            svc = PositionMonitorService(PriceMonitorConfig())
            await svc.start()
            assert svc.status == ServiceStatus.RUNNING
            assert "tk-1" in svc._positions
            await svc.stop()
        assert svc.status == ServiceStatus.STOPPED

    async def test_stop_before_start_is_noop(self) -> None:
        svc = PositionMonitorService(PriceMonitorConfig())
        await svc.stop()
        assert svc.status == ServiceStatus.STOPPED

    async def test_start_is_idempotent(self) -> None:
        svc = PositionMonitorService(PriceMonitorConfig())
        with _patched_db([]):
            await svc.start()
            await svc.start()  # second start is a no-op
            assert svc.status == ServiceStatus.RUNNING
            await svc.stop()
        assert svc.status == ServiceStatus.STOPPED

    async def test_stop_is_idempotent(self) -> None:
        svc = PositionMonitorService(PriceMonitorConfig())
        await svc.stop()
        await svc.stop()
        assert svc.status == ServiceStatus.STOPPED


# ---------------------------------------------------------------------------
# Service: reconnection
# ---------------------------------------------------------------------------


class TestReconnection:
    async def test_reconnect_after_connection_closed(self) -> None:
        """A ConnectionClosed from the first socket triggers a reconnect."""
        svc = PositionMonitorService(PriceMonitorConfig())
        svc._positions["tk-1"] = _watch(token_id="tk-1")
        connect_calls: list[int] = []

        def factory(*_a: Any, **_k: Any) -> FakeWS:
            connect_calls.append(len(connect_calls) + 1)

            class _ConnClosed(FakeWS):
                async def __anext__(self) -> str:  # type: ignore[override]
                    raise ConnectionClosed(None, None)  # type: ignore[arg-type]

            if connect_calls[-1] == 1:
                return _ConnClosed([])
            return FakeWS([])

        with (
            patch("weather_forecast.services.position_monitor.websockets.connect", factory),
            patch("weather_forecast.services.position_monitor._INITIAL_BACKOFF_SECONDS", 0.01),
        ):
            svc._start_ws_loop()
            for _ in range(50):
                await asyncio.sleep(0.02)
                if len(connect_calls) >= 2:
                    break
            assert len(connect_calls) >= 2
            await svc._stop_ws_loop()


# ---------------------------------------------------------------------------
# Service: _handle_message
# ---------------------------------------------------------------------------


class TestHandleMessage:
    """Message handling tests — call ``_handle_message`` directly."""

    def _build(self) -> PositionMonitorService:
        svc = PositionMonitorService(PriceMonitorConfig())
        svc._positions["tk-abc"] = PositionWatch(
            token_id="tk-abc",
            condition_id="cond-1",
            position_id=1,
            entry_price=0.25,
            size=10.0,
            direction="BUY_YES",
        )
        return svc

    def _mock_exit_bus(self, svc: PositionMonitorService) -> MagicMock:
        handler = MagicMock()
        svc._bus.on("position_exit", handler)
        return handler

    def test_emits_exit_signal_and_removes_position(self) -> None:
        svc = self._build()
        handler = self._mock_exit_bus(svc)
        svc._handle_message(json.dumps({"asset_id": "tk-abc", "price": "0.46"}))
        handler.assert_called_once()
        payload = handler.call_args[0][0]
        assert payload["token_id"] == "tk-abc"
        assert payload["exit_price"] == 0.46
        assert "tk-abc" not in svc._positions

    def test_emits_stop_loss_signal_and_removes_position(self) -> None:
        svc = self._build()
        handler = self._mock_exit_bus(svc)
        svc._handle_message(json.dumps({"asset_id": "tk-abc", "price": "0.04"}))
        handler.assert_called_once()
        payload = handler.call_args[0][0]
        assert payload["token_id"] == "tk-abc"
        assert payload["exit_price"] == 0.04
        assert "tk-abc" not in svc._positions

    def test_ignores_unknown_token(self) -> None:
        svc = self._build()
        handler = self._mock_exit_bus(svc)
        svc._handle_message(json.dumps({"asset_id": "tk-other", "price": "0.99"}))
        handler.assert_not_called()
        assert "tk-abc" in svc._positions

    def test_ignores_non_json(self) -> None:
        svc = self._build()
        handler = self._mock_exit_bus(svc)
        svc._handle_message("not json")
        handler.assert_not_called()

    def test_ignores_missing_price(self) -> None:
        svc = self._build()
        handler = self._mock_exit_bus(svc)
        svc._handle_message(json.dumps({"asset_id": "tk-abc", "other": "data"}))
        handler.assert_not_called()

    def test_ignores_missing_token_id(self) -> None:
        svc = self._build()
        handler = self._mock_exit_bus(svc)
        svc._handle_message(json.dumps({"price": "0.50"}))
        handler.assert_not_called()

    def test_ignores_non_numeric_price(self) -> None:
        svc = self._build()
        handler = self._mock_exit_bus(svc)
        svc._handle_message(json.dumps({"asset_id": "tk-abc", "price": "oops"}))
        handler.assert_not_called()

    def test_accepts_mid_field(self) -> None:
        svc = self._build()
        handler = self._mock_exit_bus(svc)
        svc._handle_message(json.dumps({"asset_id": "tk-abc", "mid": "0.46"}))
        handler.assert_called_once()

    def test_no_signal_when_target_not_met(self) -> None:
        svc = self._build()
        handler = self._mock_exit_bus(svc)
        svc._handle_message(json.dumps({"asset_id": "tk-abc", "price": "0.30"}))
        handler.assert_not_called()
        assert "tk-abc" in svc._positions

    def test_on_exit_exception_still_removes_position(self) -> None:
        svc = self._build()

        def bad_emit(_event: str, _payload: object) -> None:
            raise RuntimeError("bus error")

        svc._bus.emit = bad_emit  # type: ignore[method-assign]
        svc._handle_message(json.dumps({"asset_id": "tk-abc", "price": "0.46"}))
        assert "tk-abc" not in svc._positions
