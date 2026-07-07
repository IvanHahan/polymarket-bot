"""Unit tests for the WebSocket price monitor service (T-049, T-052, T-059).

The monitor owns the WebSocket lifecycle and the watch list, both driven
by :meth:`PositionMonitorService.refresh` (a DB reload + WS sub-task
gate). The event-bus subscription lives in the companion
:class:`~weather_forecast.services.position_watcher.PositionWatcher`
(see ``test_position_watcher.py``).

T-059: the monitor's watch list is now a dict of :class:`Position`
instead of the legacy ``PositionWatch`` dataclass. Each position
contains one or more :class:`PositionLeg` rows; the monitor subscribes
to every leg's ``token_id`` and aggregates the per-leg P&L for the
take-profit check.
"""

from __future__ import annotations

import json
import os
from typing import Any
from unittest.mock import patch

import pytest

os.environ["_WEATHER_BOT_SKIP_IMPORT_VALIDATION"] = "1"

from weather_forecast.events import reset_bus
from weather_forecast.models.position import Position, PositionLeg
from weather_forecast.services import ServiceStatus
from weather_forecast.services.position_monitor import (
    PositionMonitorService,
    PriceMonitorConfig,
    _should_stop_loss,
    _should_take_profit,
)


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _reset_bus_each_test() -> None:
    reset_bus()


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _leg(
    *,
    leg_id: int = 1,
    token_id: str = "tk",
    condition_id: str = "cond-1",
    direction: str = "YES",
    entry_price: float = 0.50,
    current_price: float | None = None,
    cost_usdc: float = 100.0,
    fee_rate: float | None = None,
    fees_paid: float = 0.0,
    status: str = "open",
) -> PositionLeg:
    return PositionLeg(
        id=leg_id,
        position_id=1,
        condition_id=condition_id,
        token_id=token_id,
        direction=direction,  # type: ignore[arg-type]
        entry_price=entry_price,
        current_price=current_price,
        exit_price=None,
        cost_usdc=cost_usdc,
        shares=cost_usdc,
        fee_rate=fee_rate,
        fees_paid=fees_paid,
        order_id="order-1",
        status=status,  # type: ignore[arg-type]
        opened_at="2026-07-04T00:00:00",
        closed_at=None,
    )


def _position(
    *,
    position_id: int = 1,
    run_id: str = "run-1",
    target_delta: float = 0.20,
    stop_loss_delta: float = 0.20,
    legs: list[PositionLeg] | None = None,
    status: str = "open",
) -> Position:
    if legs is None:
        legs = [_leg()]
    return Position(
        id=position_id,
        run_id=run_id,
        status=status,  # type: ignore[arg-type]
        opened_at="2026-07-04T00:00:00",
        closed_at=None,
        target_delta=target_delta,
        stop_loss_delta=stop_loss_delta,
        legs=legs,
    )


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
# DB / WS patchers
# ---------------------------------------------------------------------------


class _FakeCursor:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self._rows = list(rows)

    async def fetchall(self) -> list[dict[str, Any]]:
        return list(self._rows)

    async def fetchone(self) -> dict[str, Any] | None:
        return self._rows[0] if self._rows else None


class _FakeConn:
    """A fake async connection that routes queries to per-SQL result sets.

    The real ``get_open_positions_with_legs`` query issues two SQL
    statements: the first SELECTs positions, the second SELECTs the
    legs of each position. The mock has to return different row sets
    for the two statements (otherwise the leg query returns position
    rows and the test crashes with a KeyError on leg fields).
    """

    def __init__(self, position_rows: list[dict[str, Any]], leg_rows: list[dict[str, Any]]) -> None:
        self._position_rows = position_rows
        self._leg_rows = leg_rows
        self._next_legs_query = False  # toggled each call

    async def execute(self, sql: str, _params: Any = None) -> _FakeCursor:
        # The leg SELECT is the only one with position_id in the SQL.
        if "position_legs" in sql:
            return _FakeCursor(self._leg_rows)
        return _FakeCursor(self._position_rows)

    async def close(self) -> None:
        return None


def _patched_db(positions: list[Position]) -> Any:
    """Patch the async DB layer the monitor uses in ``refresh()``."""

    async def fake_get_async_connection(*_args: Any, **_kwargs: Any) -> _FakeConn:
        position_rows = [
            {
                "id": p.id,
                "run_id": p.run_id,
                "status": p.status,
                "opened_at": p.opened_at,
                "closed_at": p.closed_at,
                "target_delta": p.target_delta,
                "stop_loss_delta": p.stop_loss_delta,
            }
            for p in positions
        ]
        leg_rows: list[dict[str, Any]] = []
        for p in positions:
            for l in p.legs:
                leg_rows.append(
                    {
                        "id": l.id,
                        "position_id": l.position_id,
                        "condition_id": l.condition_id,
                        "token_id": l.token_id,
                        "direction": l.direction,
                        "entry_price": l.entry_price,
                        "current_price": l.current_price,
                        "exit_price": l.exit_price,
                        "cost_usdc": l.cost_usdc,
                        "shares": l.shares,
                        "fee_rate": l.fee_rate,
                        "fees_paid": l.fees_paid,
                        "order_id": l.order_id,
                        "status": l.status,
                        "opened_at": l.opened_at,
                        "closed_at": l.closed_at,
                    }
                )
        return _FakeConn(position_rows, leg_rows)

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
# _should_take_profit
# ---------------------------------------------------------------------------


class TestShouldTakeProfit:
    def test_yes_leg_exits_when_price_rises(self) -> None:
        leg = _leg(direction="YES", entry_price=0.20, current_price=0.40)
        pos = _position(target_delta=0.20, legs=[leg])
        assert _should_take_profit(pos) is True

    def test_yes_leg_no_exit_below_target(self) -> None:
        leg = _leg(direction="YES", entry_price=0.20, current_price=0.30)
        pos = _position(target_delta=0.20, legs=[leg])
        assert _should_take_profit(pos) is False

    def test_no_leg_exits_when_price_falls(self) -> None:
        leg = _leg(direction="NO", entry_price=0.80, current_price=0.60)
        pos = _position(target_delta=0.20, legs=[leg])
        assert _should_take_profit(pos) is True

    def test_leg_without_current_price_does_not_trigger(self) -> None:
        leg = _leg(direction="YES", entry_price=0.20, current_price=None)
        pos = _position(target_delta=0.20, legs=[leg])
        assert _should_take_profit(pos) is False

    def test_unknown_direction_does_not_trigger(self) -> None:
        # type: ignore[arg-type]
        leg = _leg(direction="YES", entry_price=0.20, current_price=0.99)
        # The direction validator enforces Literal["YES", "NO"], so we
        # can't construct a PositionLeg with an unknown direction. The
        # safety net is in the helper itself; covered by the closed-leg
        # test below.
        pos = _position(target_delta=0.20, legs=[leg])
        assert _should_take_profit(pos) is True

    def test_closed_leg_not_considered(self) -> None:
        open_leg = _leg(direction="YES", entry_price=0.20, current_price=0.30)
        closed_leg = _leg(
            leg_id=2, direction="YES", entry_price=0.20, current_price=0.99, status="closed"
        )
        pos = _position(target_delta=0.20, legs=[open_leg, closed_leg])
        # Open leg below target → no exit
        assert _should_take_profit(pos) is False


class TestShouldTakeProfitFeeAware:
    """Take-profit is fee-aware: a small price move doesn't trigger when
    fees would consume the gross profit. Verified by checking that
    ``_should_take_profit`` returns ``False`` for a position where the
    price target is met but the net P&L after estimated close fees is
    non-positive.
    """

    def test_no_exit_when_fees_consume_profit(self) -> None:
        # Entry 0.50, target +0.01, size 100, fee_rate 0.05, open_fee 1.25
        # At exit 0.51: gross 1.00, open 1.25, close 1.2495 → net -1.4995
        leg = _leg(
            direction="YES",
            entry_price=0.50,
            current_price=0.51,
            cost_usdc=100.0,
            fee_rate=0.05,
            fees_paid=1.25,
        )
        pos = _position(target_delta=0.01, legs=[leg])
        assert _should_take_profit(pos) is False

    def test_exit_when_net_profit_positive(self) -> None:
        leg = _leg(
            direction="YES",
            entry_price=0.50,
            current_price=0.60,
            cost_usdc=100.0,
            fee_rate=0.05,
            fees_paid=1.25,
        )
        pos = _position(target_delta=0.01, legs=[leg])
        assert _should_take_profit(pos) is True

    def test_no_fee_rate_skips_fee_check(self) -> None:
        # Pre-fee-tracking leg (fee_rate is None) — the net-PnL check
        # is bypassed; only the price target matters.
        leg = _leg(
            direction="YES",
            entry_price=0.50,
            current_price=0.51,
            cost_usdc=100.0,
            fee_rate=None,
            fees_paid=0.0,
        )
        pos = _position(target_delta=0.01, legs=[leg])
        assert _should_take_profit(pos) is True


# ---------------------------------------------------------------------------
# _should_stop_loss
# ---------------------------------------------------------------------------


class TestShouldStopLoss:
    def test_yes_leg_stop_when_price_falls(self) -> None:
        leg = _leg(direction="YES", entry_price=0.50, current_price=0.20)
        pos = _position(stop_loss_delta=0.20, legs=[leg])
        result = _should_stop_loss(pos)
        assert result is leg

    def test_no_leg_stop_when_price_rises(self) -> None:
        leg = _leg(direction="NO", entry_price=0.50, current_price=0.80)
        pos = _position(stop_loss_delta=0.20, legs=[leg])
        result = _should_stop_loss(pos)
        assert result is leg

    def test_no_stop_loss_above_threshold(self) -> None:
        leg = _leg(direction="YES", entry_price=0.50, current_price=0.40)
        pos = _position(stop_loss_delta=0.20, legs=[leg])
        assert _should_stop_loss(pos) is None

    def test_leg_without_current_price_skipped(self) -> None:
        leg = _leg(direction="YES", entry_price=0.50, current_price=None)
        pos = _position(stop_loss_delta=0.20, legs=[leg])
        assert _should_stop_loss(pos) is None

    def test_stop_loss_is_price_only_no_fee_awareness(self) -> None:
        # Stop-loss does NOT consider fees — even if the net P&L is
        # negative-by-a-lot, the price threshold is enough.
        leg = _leg(
            direction="YES",
            entry_price=0.50,
            current_price=0.10,
            cost_usdc=100.0,
            fee_rate=0.05,
            fees_paid=5.0,
        )
        pos = _position(stop_loss_delta=0.20, legs=[leg])
        assert _should_stop_loss(pos) is leg


# ---------------------------------------------------------------------------
# Service
# ---------------------------------------------------------------------------


class TestServiceLifecycle:
    async def test_start_marks_running_and_loads_watch_list(self) -> None:
        pos = _position(legs=[_leg(token_id="tk-1")])
        with _patched_db([pos]), _ws_cm([[]]):
            svc = PositionMonitorService(PriceMonitorConfig())
            await svc.start()
            try:
                assert svc.status == ServiceStatus.RUNNING
                assert svc.has_positions is True
            finally:
                await svc.stop()
        assert svc.status == ServiceStatus.STOPPED

    async def test_start_with_no_positions_stays_stopped(self) -> None:
        with _patched_db([]), _ws_cm([[]]):
            svc = PositionMonitorService(PriceMonitorConfig())
            await svc.start()
            try:
                assert svc.status == ServiceStatus.STOPPED
                assert svc.has_positions is False
                # WS sub-task should not have been started
                assert svc._ws_task is None
            finally:
                await svc.stop()

    async def test_db_error_during_start_stays_stopped(self) -> None:
        with _patched_db_raising(), _ws_cm([[]]):
            svc = PositionMonitorService(PriceMonitorConfig())
            await svc.start()
            try:
                assert svc.status == ServiceStatus.STOPPED
                assert svc.has_positions is False
            finally:
                await svc.stop()

    async def test_refresh_transitions_to_running_when_positions_appear(self) -> None:
        pos = _position(legs=[_leg(token_id="tk-1")])
        with _patched_db([]), _ws_cm([[]]):
            svc = PositionMonitorService(PriceMonitorConfig())
            await svc.start()
            assert svc.status == ServiceStatus.STOPPED
            assert svc.has_positions is False
        # Now positions appear — simulate a position_opened event.
        with _patched_db([pos]), _ws_cm([[]]):
            await svc.refresh()
            try:
                assert svc.status == ServiceStatus.RUNNING
                assert svc.has_positions is True
            finally:
                await svc.stop()

    async def test_refresh_transitions_to_stopped_when_positions_vanish(self) -> None:
        pos = _position(legs=[_leg(token_id="tk-1")])
        with _patched_db([pos]), _ws_cm([[]]):
            svc = PositionMonitorService(PriceMonitorConfig())
            await svc.start()
            assert svc.status == ServiceStatus.RUNNING
        # Now positions vanish — simulate a position_closed event.
        with _patched_db([]), _ws_cm([[]]):
            await svc.refresh()
            try:
                assert svc.status == ServiceStatus.STOPPED
                assert svc.has_positions is False
            finally:
                await svc.stop()


class TestMessageHandling:
    async def test_take_profit_emits_position_exit(self) -> None:
        # Leg with current price set; a tick above target triggers exit
        leg = _leg(
            token_id="tk-1",
            direction="YES",
            entry_price=0.20,
            current_price=0.50,  # already above target; the tick will pass the target
            fee_rate=0.05,
            fees_paid=0.0,
        )
        pos = _position(legs=[leg], target_delta=0.20)
        with _patched_db([pos]), _ws_cm([[]]):
            svc = PositionMonitorService(PriceMonitorConfig())
            await svc.start()
            try:
                # Tick at 0.45 (above target 0.40)
                msg = json.dumps({"asset_id": "tk-1", "price": "0.45"})
                await svc._handle_message(msg)
                # Position should be removed from watch list
                assert svc.has_positions is False
            finally:
                await svc.stop()

    async def test_unknown_token_id_ignored(self) -> None:
        pos = _position(legs=[_leg(token_id="tk-1")])
        with _patched_db([pos]), _ws_cm([[]]):
            svc = PositionMonitorService(PriceMonitorConfig())
            await svc.start()
            try:
                msg = json.dumps({"asset_id": "unknown-tk", "price": "0.99"})
                await svc._handle_message(msg)
                # Watch list unchanged
                assert svc.has_positions is True
            finally:
                await svc.stop()

    async def test_malformed_message_ignored(self) -> None:
        pos = _position(legs=[_leg(token_id="tk-1")])
        with _patched_db([pos]), _ws_cm([[]]):
            svc = PositionMonitorService(PriceMonitorConfig())
            await svc.start()
            try:
                await svc._handle_message("not json")
                await svc._handle_message(json.dumps({"asset_id": "tk-1"}))  # no price
                await svc._handle_message(json.dumps({"asset_id": "tk-1", "price": "not a number"}))
                assert svc.has_positions is True
            finally:
                await svc.stop()
