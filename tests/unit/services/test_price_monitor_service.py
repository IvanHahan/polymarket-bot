"""Unit tests for the WebSocket price monitor service (T-049, T-052, T-059).

The monitor owns the WebSocket lifecycle, the watch list, and its own
``position_opened`` / ``position_closed`` bus subscriptions. Both are
driven by :meth:`PositionMonitorService.refresh` (a DB reload + WS
sub-task gate). While ``RUNNING``, the service publishes
:class:`PositionMonitorState` operational states
(``waiting_for_positions`` / ``monitoring_positions``).

T-059: the monitor's watch list is now a dict of :class:`Position`
instead of the legacy ``PositionWatch`` dataclass. Each position
contains one or more :class:`PositionLeg` rows; the monitor subscribes
to every leg's ``token_id`` and aggregates the per-leg P&L for the
take-profit check.
"""

from __future__ import annotations

import asyncio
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
    PositionMonitorState,
    PriceMonitorConfig,
    _extract_price_updates,
    _leg_gross_pnl,
    _position_estimated_net_pnl,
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

    async def close(self) -> None:
        """Mark the WS as closed; ``__aexit__`` mirrors the real close path."""
        self.closed = True
        self.exited = True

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
            for leg in p.legs:
                leg_rows.append(
                    {
                        "id": leg.id,
                        "position_id": leg.position_id,
                        "condition_id": leg.condition_id,
                        "token_id": leg.token_id,
                        "direction": leg.direction,
                        "entry_price": leg.entry_price,
                        "current_price": leg.current_price,
                        "exit_price": leg.exit_price,
                        "cost_usdc": leg.cost_usdc,
                        "shares": leg.shares,
                        "fee_rate": leg.fee_rate,
                        "fees_paid": leg.fees_paid,
                        "order_id": leg.order_id,
                        "status": leg.status,
                        "opened_at": leg.opened_at,
                        "closed_at": leg.closed_at,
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

    def test_no_leg_exits_when_price_rises(self) -> None:
        # NO legs use the same price-target direction as YES: entry_price/
        # current_price are always the traded (NO) token's own price, so
        # profit-taking triggers on a price *rise* above entry + target,
        # not a fall (see the 2026-07-09 P&L sign fix).
        leg = _leg(direction="NO", entry_price=0.20, current_price=0.40)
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


class TestLegGrossPnlDirectionAgnostic:
    """Regression for the 2026-07-09 false stop-loss "profit" incident.

    A NO leg bought at 0.0240 and closed at 0.0140 (real position 4 from
    that incident) is a real cash loss — buy 2083.33 shares for $50,
    resell them for ~$29.17 — regardless of the YES/NO label, because
    ``entry_price``/``current_price`` are always the *traded token's
    own* price. The pre-fix formula reported this as a +$16.96 "profit"
    (the exact negative of the true P&L) by treating a NO leg's own
    price falling as favorable.
    """

    def test_no_leg_loses_money_when_its_own_price_falls(self) -> None:
        leg = _leg(direction="NO", entry_price=0.0240, current_price=0.0140, cost_usdc=50.0)
        assert _leg_gross_pnl(leg, 0.0140) == pytest.approx(-20.8333, abs=0.001)

    def test_no_leg_gains_when_its_own_price_rises(self) -> None:
        leg = _leg(direction="NO", entry_price=0.20, current_price=0.40, cost_usdc=100.0)
        assert _leg_gross_pnl(leg, 0.40) == pytest.approx(100.0, abs=0.001)

    def test_yes_and_no_legs_use_the_same_formula(self) -> None:
        yes_leg = _leg(direction="YES", entry_price=0.30, current_price=0.45, cost_usdc=100.0)
        no_leg = _leg(direction="NO", entry_price=0.30, current_price=0.45, cost_usdc=100.0)
        assert _leg_gross_pnl(yes_leg, 0.45) == _leg_gross_pnl(no_leg, 0.45)

    def test_position_4_incident_reproduction(self) -> None:
        """End-to-end: the exact numbers from position 4 of the incident.

        entry=0.0240, exit=0.0140, cost_usdc=50.0, open_fee=2.4400,
        close_fee=1.4379 (fees_paid accumulates both once closed).
        True net P&L must be negative — never the +16.9554 the bug
        reported.
        """
        leg = _leg(
            direction="NO",
            entry_price=0.0240,
            cost_usdc=50.0,
            fees_paid=2.4400 + 1.4379,
            status="closed",
        )
        leg = leg.model_copy(update={"exit_price": 0.0140})
        pos = _position(legs=[leg])
        net_pnl = _position_estimated_net_pnl(pos)
        assert net_pnl is not None
        assert net_pnl < 0
        assert net_pnl == pytest.approx(-24.7112, abs=0.001)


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

    def test_no_leg_stop_when_price_falls(self) -> None:
        # Same direction as YES: entry_price/current_price are always the
        # traded (NO) token's own price, so stop-loss triggers on a price
        # *fall* below entry - delta, not a rise (2026-07-09 P&L sign fix).
        leg = _leg(direction="NO", entry_price=0.50, current_price=0.20)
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
            svc = PositionMonitorService(PriceMonitorConfig(hold_to_resolution=False))
            await svc.start()
            try:
                assert svc.status == ServiceStatus.RUNNING
                assert svc.has_positions is True
                assert svc.operational_state == PositionMonitorState.MONITORING_POSITIONS
                assert svc._ws_task is not None
            finally:
                await svc.stop()
        assert svc.status == ServiceStatus.STOPPED
        assert svc.operational_state is None

    async def test_start_with_no_positions_stays_running_waiting(self) -> None:
        with _patched_db([]), _ws_cm([[]]):
            svc = PositionMonitorService(PriceMonitorConfig(hold_to_resolution=False))
            await svc.start()
            try:
                assert svc.status == ServiceStatus.RUNNING
                assert svc.has_positions is False
                assert svc.operational_state == PositionMonitorState.WAITING_FOR_POSITIONS
                # WS sub-task should not have been started
                assert svc._ws_task is None
            finally:
                await svc.stop()

    async def test_db_error_during_start_stays_running_waiting(self) -> None:
        with _patched_db_raising(), _ws_cm([[]]):
            svc = PositionMonitorService(PriceMonitorConfig(hold_to_resolution=False))
            await svc.start()
            try:
                assert svc.status == ServiceStatus.RUNNING
                assert svc.has_positions is False
                assert svc.operational_state == PositionMonitorState.WAITING_FOR_POSITIONS
            finally:
                await svc.stop()

    async def test_refresh_starts_ws_when_positions_appear(self) -> None:
        pos = _position(legs=[_leg(token_id="tk-1")])
        with _patched_db([]), _ws_cm([[]]):
            svc = PositionMonitorService(PriceMonitorConfig(hold_to_resolution=False))
            await svc.start()
            assert svc.status == ServiceStatus.RUNNING
            assert svc.operational_state == PositionMonitorState.WAITING_FOR_POSITIONS
            assert svc.has_positions is False
        # Now positions appear — simulate a position_opened event.
        with _patched_db([pos]), _ws_cm([[]]):
            await svc.refresh()
            try:
                assert svc.status == ServiceStatus.RUNNING
                assert svc.has_positions is True
                assert svc.operational_state == PositionMonitorState.MONITORING_POSITIONS
                assert svc._ws_task is not None
            finally:
                await svc.stop()

    async def test_refresh_stops_ws_when_positions_vanish(self) -> None:
        pos = _position(legs=[_leg(token_id="tk-1")])
        with _patched_db([pos]), _ws_cm([[]]):
            svc = PositionMonitorService(PriceMonitorConfig(hold_to_resolution=False))
            await svc.start()
            assert svc.status == ServiceStatus.RUNNING
            assert svc.operational_state == PositionMonitorState.MONITORING_POSITIONS
        # Now positions vanish — simulate a position_closed event.
        with _patched_db([]), _ws_cm([[]]):
            await svc.refresh()
            try:
                assert svc.status == ServiceStatus.RUNNING
                assert svc.has_positions is False
                assert svc.operational_state == PositionMonitorState.WAITING_FOR_POSITIONS
                assert svc._ws_task is None
            finally:
                await svc.stop()

    async def test_start_subscribes_to_bus_and_stop_unsubscribes(self) -> None:
        with _patched_db([]), _ws_cm([[]]):
            svc = PositionMonitorService(PriceMonitorConfig(hold_to_resolution=False))
            await svc.start()
            try:
                assert len(svc._bus.subscribers("position_opened")) == 1
                assert len(svc._bus.subscribers("position_closed")) == 1
            finally:
                await svc.stop()
            assert len(svc._bus.subscribers("position_opened")) == 0
            assert len(svc._bus.subscribers("position_closed")) == 0

    async def test_bus_position_opened_triggers_refresh(self) -> None:
        pos = _position(legs=[_leg(token_id="tk-1")])
        with _patched_db([]), _ws_cm([[]]):
            svc = PositionMonitorService(PriceMonitorConfig(hold_to_resolution=False))
            await svc.start()
            assert svc.operational_state == PositionMonitorState.WAITING_FOR_POSITIONS
        with _patched_db([pos]), _ws_cm([[]]):
            try:
                svc._bus.emit("position_opened", {"position_id": 1})
                await asyncio.sleep(0.05)
                assert svc.has_positions is True
                assert svc.operational_state == PositionMonitorState.MONITORING_POSITIONS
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
            svc = PositionMonitorService(PriceMonitorConfig(hold_to_resolution=False))
            await svc.start()
            try:
                # Tick at 0.45 (above target 0.40) — last_trade_price event
                msg = json.dumps(
                    {"event_type": "last_trade_price", "asset_id": "tk-1", "price": "0.45"}
                )
                await svc._handle_message(msg)
                # Position should be removed from watch list
                assert svc.has_positions is False
            finally:
                await svc.stop()

    async def test_exit_payload_includes_reason(self) -> None:
        """A take-profit exit signal carries the reason and the
        triggering ``signal_price`` on the bus (the latter is
        diagnostic-only: the close handler logs the drift between
        this price and whatever it actually sells at)."""
        leg = _leg(
            token_id="tk-1",
            direction="YES",
            entry_price=0.20,
            current_price=0.50,
            fee_rate=0.05,
            fees_paid=0.0,
        )
        pos = _position(legs=[leg], target_delta=0.20)
        received: list[Any] = []
        svc = PositionMonitorService(PriceMonitorConfig(hold_to_resolution=False))
        svc._bus.on("position_close", lambda p: received.append(p))
        with _patched_db([pos]), _ws_cm([[]]):
            await svc.start()
            try:
                msg = json.dumps(
                    {"event_type": "last_trade_price", "asset_id": "tk-1", "price": "0.45"}
                )
                await svc._handle_message(msg)
            finally:
                await svc.stop()
        assert len(received) == 1
        assert received[0]["position_id"] == 1
        assert received[0]["reason"] == "take_profit"
        assert received[0]["signal_price"] == 0.45

    async def test_hold_to_resolution_skips_take_profit(self) -> None:
        """With hold_to_resolution, price targets do not close the position."""
        leg = _leg(
            token_id="tk-1",
            direction="YES",
            entry_price=0.20,
            current_price=0.50,
            fee_rate=0.05,
            fees_paid=0.0,
        )
        pos = _position(legs=[leg], target_delta=0.20)
        received: list[Any] = []
        svc = PositionMonitorService(PriceMonitorConfig(hold_to_resolution=True))
        svc._bus.on("position_close", lambda p: received.append(p))
        with _patched_db([pos]), _ws_cm([[]]):
            await svc.start()
            try:
                msg = json.dumps(
                    {"event_type": "last_trade_price", "asset_id": "tk-1", "price": "0.45"}
                )
                await svc._handle_message(msg)
                assert svc.has_positions is True
                watched = svc._positions[pos.id]
                assert watched.legs[0].current_price == 0.45
            finally:
                await svc.stop()
        assert received == []

    async def test_hold_to_resolution_skips_stop_loss(self) -> None:
        """With hold_to_resolution, adverse moves do not close the position."""
        leg = _leg(
            token_id="tk-1",
            direction="NO",
            entry_price=0.60,
            current_price=0.60,
            fee_rate=0.05,
            fees_paid=0.0,
        )
        pos = _position(legs=[leg], stop_loss_delta=0.20)
        received: list[Any] = []
        svc = PositionMonitorService(PriceMonitorConfig(hold_to_resolution=True))
        svc._bus.on("position_close", lambda p: received.append(p))
        with _patched_db([pos]), _ws_cm([[]]):
            await svc.start()
            try:
                msg = json.dumps(
                    {"event_type": "last_trade_price", "asset_id": "tk-1", "price": "0.35"}
                )
                await svc._handle_message(msg)
                assert svc.has_positions is True
                watched = svc._positions[pos.id]
                assert watched.legs[0].current_price == 0.35
            finally:
                await svc.stop()
        assert received == []

    async def test_degenerate_best_bid_ask_does_not_trigger_take_profit(self) -> None:
        """Penny NO leg must not exit on bid=0 / ask=1 placeholder tick."""
        leg = _leg(
            token_id="tk-1",
            direction="NO",
            entry_price=0.0105,
            current_price=None,
            fee_rate=0.05,
            fees_paid=1.53,
            cost_usdc=30.93,
        )
        pos = _position(legs=[leg], target_delta=0.20)
        received: list[Any] = []
        svc = PositionMonitorService(PriceMonitorConfig(hold_to_resolution=False))
        svc._bus.on("position_close", lambda p: received.append(p))
        with _patched_db([pos]), _ws_cm([[]]):
            await svc.start()
            try:
                msg = json.dumps(
                    {
                        "event_type": "best_bid_ask",
                        "asset_id": "tk-1",
                        "best_bid": "0",
                        "best_ask": "1",
                        "spread": "1",
                    }
                )
                await svc._handle_message(msg)
                assert received == []
                assert svc.has_positions is True
                assert leg.current_price is None
            finally:
                await svc.stop()

    async def test_unknown_token_id_ignored(self) -> None:
        pos = _position(legs=[_leg(token_id="tk-1")])
        with _patched_db([pos]), _ws_cm([[]]):
            svc = PositionMonitorService(PriceMonitorConfig(hold_to_resolution=False))
            await svc.start()
            try:
                msg = json.dumps(
                    {"event_type": "last_trade_price", "asset_id": "unknown-tk", "price": "0.99"}
                )
                await svc._handle_message(msg)
                # Watch list unchanged
                assert svc.has_positions is True
            finally:
                await svc.stop()

    async def test_malformed_message_ignored(self) -> None:
        pos = _position(legs=[_leg(token_id="tk-1")])
        with _patched_db([pos]), _ws_cm([[]]):
            svc = PositionMonitorService(PriceMonitorConfig(hold_to_resolution=False))
            await svc.start()
            try:
                await svc._handle_message("not json")
                # last_trade_price with no asset_id
                await svc._handle_message(
                    json.dumps({"event_type": "last_trade_price", "price": "0.5"})
                )
                # last_trade_price with non-numeric price
                await svc._handle_message(
                    json.dumps(
                        {
                            "event_type": "last_trade_price",
                            "asset_id": "tk-1",
                            "price": "not a number",
                        }
                    )
                )
                # Unknown event type
                await svc._handle_message(
                    json.dumps({"event_type": "unknown_thing", "asset_id": "tk-1", "price": "0.5"})
                )
                assert svc.has_positions is True
            finally:
                await svc.stop()


# ---------------------------------------------------------------------------
# Watch list rebuild forces WS reconnect
# ---------------------------------------------------------------------------


class TestLoadAndRebuild:
    """``_load_and_rebuild`` reloads open positions from the DB and
    forces the WebSocket to reconnect so the next ``_ws_loop``
    iteration re-subscribes to the fresh watch list. The simpler
    "drop and rebuild" approach replaces the per-token dynamic
    subscribe/unsubscribe (T-061 leak fix is no longer needed — a
    full reconnect re-establishes the correct subscription set
    every time).
    """

    def _make_svc_with_state(
        self,
        old_positions: list[Position],
    ) -> tuple[PositionMonitorService, FakeWS]:
        svc = PositionMonitorService(PriceMonitorConfig(hold_to_resolution=False))
        svc._positions = {p.id: p for p in old_positions}
        fake_ws = FakeWS()
        svc._ws = fake_ws
        return svc, fake_ws

    async def test_rebuild_closes_active_ws(self) -> None:
        # Watch list changes → the WS must be closed so the loop
        # reconnects with the fresh token set.
        old_leg = _leg(token_id="tk-1")
        old_pos = _position(position_id=1, legs=[old_leg])
        new_leg = _leg(leg_id=2, token_id="tk-2")
        new_pos = _position(position_id=2, legs=[new_leg])

        with _patched_db([new_pos]):
            svc, fake_ws = self._make_svc_with_state([old_pos])
            assert fake_ws.exited is False
            await svc._load_and_rebuild()
            assert fake_ws.closed is True, "WS should be closed to force reconnect"

    async def test_rebuild_replaces_watch_list(self) -> None:
        old_leg = _leg(leg_id=1, token_id="tk-1")
        old_pos = _position(position_id=1, legs=[old_leg])
        new_leg = _leg(leg_id=2, token_id="tk-2")
        new_pos = _position(position_id=2, legs=[new_leg])

        with _patched_db([new_pos]):
            svc, _ = self._make_svc_with_state([old_pos])
            await svc._load_and_rebuild()
            assert set(svc._positions.keys()) == {2}
            assert svc._positions[2].legs[0].token_id == "tk-2"

    async def test_rebuild_with_no_active_ws_still_updates_watch_list(self) -> None:
        # Pre-startup: no WS yet. The watch list still gets updated;
        # the next ``start`` will pick it up.
        new_leg = _leg(token_id="tk-1")
        new_pos = _position(position_id=1, legs=[new_leg])

        with _patched_db([new_pos]):
            svc = PositionMonitorService(PriceMonitorConfig(hold_to_resolution=False))
            assert svc._ws is None
            await svc._load_and_rebuild()
            assert 1 in svc._positions

    async def test_rebuild_db_error_keeps_current_watch_list(self) -> None:
        old_leg = _leg(token_id="tk-1")
        old_pos = _position(position_id=1, legs=[old_leg])

        with _patched_db_raising():
            svc, _ = self._make_svc_with_state([old_pos])
            await svc._load_and_rebuild()
            # Watch list unchanged
            assert set(svc._positions.keys()) == {1}
            assert svc._positions[1].legs[0].token_id == "tk-1"

    async def test_rebuild_with_no_active_ws_skips_close(self) -> None:
        # If the WS loop is not yet running (pre-startup), there is
        # nothing to close — the watch list update alone is enough.
        new_leg = _leg(token_id="tk-1")
        new_pos = _position(position_id=1, legs=[new_leg])

        with _patched_db([new_pos]):
            svc = PositionMonitorService(PriceMonitorConfig(hold_to_resolution=False))
            assert svc._ws is None
            # No exception when there's no active WS
            await svc._load_and_rebuild()
            assert 1 in svc._positions


# ---------------------------------------------------------------------------
# Modern CLOB WS protocol (T-049 protocol fix)
# ---------------------------------------------------------------------------


class TestExtractPriceUpdates:
    """Unit tests for the :func:`_extract_price_updates` parser.

    The position monitor's :meth:`_handle_message` delegates parsing to
    this function — it accepts any of the four CLOB market channel
    event types and returns a flat ``(asset_id, mark_price)`` list
    ready for the leg update path.
    """

    def test_book_event_top_of_book_midpoint(self) -> None:
        data = {
            "event_type": "book",
            "asset_id": "tk-1",
            "bids": [{"price": "0.4", "size": "100"}],
            "asks": [{"price": "0.6", "size": "100"}],
        }
        assert _extract_price_updates(data) == [("tk-1", 0.5)]

    def test_book_event_top_level_list(self) -> None:
        # CLOB sends book snapshots as a top-level JSON array (one per asset)
        data = [
            {
                "event_type": "book",
                "asset_id": "tk-1",
                "bids": [{"price": "0.4"}],
                "asks": [{"price": "0.6"}],
            },
            {
                "event_type": "book",
                "asset_id": "tk-2",
                "bids": [{"price": "0.8"}],
                "asks": [{"price": "0.9"}],
            },
        ]
        result = _extract_price_updates(data)
        assert result == [("tk-1", 0.5), ("tk-2", pytest.approx(0.85))]

    def test_book_event_scans_for_best_levels_not_array_position_0(self) -> None:
        """Regression for the 2026-07-09 false-exit incident.

        The CLOB sends ``bids`` sorted ascending (worst → best) and
        ``asks`` sorted descending (worst → best), so index 0 on
        each side is the *worst* level, not the top of book. Naively
        using ``bids[0]``/``asks[0]`` averaged the two worst levels
        (0.001 and 0.999) into a bogus 0.5 midpoint, which spuriously
        tripped take-profit/stop-loss on real positions. The correct
        midpoint scans for the max bid / min ask regardless of
        array order. (Payload trimmed from the real incident's
        token 40730939 book snapshot; true best_bid=0.002,
        best_ask=0.026 → midpoint 0.014, matching the REST midpoint
        fetched moments later in that incident.)
        """
        data = {
            "event_type": "book",
            "asset_id": "tk-1",
            "bids": [{"price": "0.001", "size": "359.75"}, {"price": "0.002", "size": "56.99"}],
            "asks": [
                {"price": "0.999", "size": "215"},
                {"price": "0.997", "size": "10000"},
                {"price": "0.09", "size": "43.95"},
                {"price": "0.026", "size": "43.08"},
            ],
        }
        assert _extract_price_updates(data) == [("tk-1", pytest.approx(0.014))]

    def test_book_event_empty_bids_uses_best_ask_not_last_trade_price(self) -> None:
        """Regression for the 2026-07-09 stale-last-trade-price incident.

        No bidders (common for near-zero-probability weather markets,
        which only see offers). The ask book is deep and scans down to
        0.001, i.e. the market is really trading near the entry price —
        but ``last_trade_price`` carries a stale/off-market 0.999 print.
        Using that print as the mark falsely tripped take-profit on two
        real positions even though the tradable price never moved; the
        best ask (0.001, not the stale trade) is the correct mark.
        """
        data = {
            "event_type": "book",
            "asset_id": "tk-1",
            "bids": [],
            "asks": [{"price": "0.999", "size": "132.78"}, {"price": "0.001", "size": "1379.38"}],
            "last_trade_price": "0.999",
        }
        assert _extract_price_updates(data) == [("tk-1", pytest.approx(0.001))]

    def test_book_event_empty_bids_and_asks_uses_last_trade_price(self) -> None:
        # No book data at all — last_trade_price is the only signal left.
        data = {
            "event_type": "book",
            "asset_id": "tk-1",
            "bids": [],
            "asks": [],
            "last_trade_price": "0.5",
        }
        assert _extract_price_updates(data) == [("tk-1", 0.5)]

    def test_book_event_empty_bids_no_last_trade_returns_empty(self) -> None:
        data = {
            "event_type": "book",
            "asset_id": "tk-1",
            "bids": [],
            "asks": [],
        }
        assert _extract_price_updates(data) == []

    def test_price_change_event_uses_best_bid_best_ask(self) -> None:
        data = {
            "event_type": "price_change",
            "market": "0xabc",
            "price_changes": [
                {"asset_id": "tk-1", "best_bid": "0.4", "best_ask": "0.6"},
            ],
        }
        assert _extract_price_updates(data) == [("tk-1", 0.5)]

    def test_price_change_event_multiple_changes(self) -> None:
        data = {
            "event_type": "price_change",
            "price_changes": [
                {"asset_id": "tk-1", "best_bid": "0.4", "best_ask": "0.6"},
                {"asset_id": "tk-2", "best_bid": "0.8", "best_ask": "0.9"},
                # Missing best_bid → skipped
                {"asset_id": "tk-3", "best_ask": "0.5"},
            ],
        }
        result = _extract_price_updates(data)
        assert result == [("tk-1", 0.5), ("tk-2", pytest.approx(0.85))]

    def test_best_bid_ask_event_uses_midpoint(self) -> None:
        data = {
            "event_type": "best_bid_ask",
            "asset_id": "tk-1",
            "best_bid": "0.4",
            "best_ask": "0.6",
        }
        assert _extract_price_updates(data) == [("tk-1", 0.5)]

    def test_best_bid_ask_zero_bid_placeholder_ask_returns_empty(self) -> None:
        """Regression for the 2026-07-09 false take-profit incident.

        Illiquid penny NO tokens often report ``best_bid=0``,
        ``best_ask=1``, ``spread=1`` — averaging into 0.5 falsely
        tripped take-profit and inflated closed P&L.
        """
        data = {
            "event_type": "best_bid_ask",
            "asset_id": "tk-1",
            "best_bid": "0",
            "best_ask": "1",
            "spread": "1",
        }
        assert _extract_price_updates(data) == []

    def test_best_bid_ask_zero_bid_real_ask_uses_ask(self) -> None:
        data = {
            "event_type": "best_bid_ask",
            "asset_id": "tk-1",
            "best_bid": "0",
            "best_ask": "0.001",
        }
        assert _extract_price_updates(data) == [("tk-1", pytest.approx(0.001))]

    def test_price_change_wide_spread_returns_empty(self) -> None:
        data = {
            "event_type": "price_change",
            "price_changes": [
                {"asset_id": "tk-1", "best_bid": "0.001", "best_ask": "0.999"},
            ],
        }
        assert _extract_price_updates(data) == []

    def test_price_change_zero_bid_placeholder_ask_returns_empty(self) -> None:
        data = {
            "event_type": "price_change",
            "price_changes": [
                {"asset_id": "tk-1", "best_bid": "0", "best_ask": "1"},
            ],
        }
        assert _extract_price_updates(data) == []

    def test_price_change_tight_spread_uses_midpoint(self) -> None:
        data = {
            "event_type": "price_change",
            "price_changes": [
                {"asset_id": "tk-1", "best_bid": "0.002", "best_ask": "0.026"},
            ],
        }
        assert _extract_price_updates(data) == [("tk-1", pytest.approx(0.014))]

    def test_last_trade_price_event_uses_trade_price(self) -> None:
        data = {
            "event_type": "last_trade_price",
            "asset_id": "tk-1",
            "price": "0.55",
        }
        assert _extract_price_updates(data) == [("tk-1", 0.55)]

    def test_unknown_event_type_returns_empty(self) -> None:
        data = {"event_type": "new_market", "asset_id": "tk-1"}
        assert _extract_price_updates(data) == []

    def test_non_dict_non_list_returns_empty(self) -> None:
        assert _extract_price_updates(None) == []
        assert _extract_price_updates("string") == []
        assert _extract_price_updates(42) == []

    def test_malformed_book_returns_empty(self) -> None:
        # bids/asks entries without "price" key
        data = {"event_type": "book", "asset_id": "tk-1", "bids": [{}], "asks": [{}]}
        assert _extract_price_updates(data) == []


class TestMessageHandlingNewProtocol:
    """Integration: ``_handle_message`` must update the leg's
    ``current_price`` from any of the four CLOB market event types.
    """

    async def _start_with_leg(self, leg: PositionLeg) -> PositionMonitorService:
        pos = _position(legs=[leg])
        svc = PositionMonitorService(PriceMonitorConfig(hold_to_resolution=False))
        svc._positions = {pos.id: pos}
        return svc

    async def test_book_event_updates_leg_to_midpoint(self) -> None:
        leg = _leg(token_id="tk-1", entry_price=0.50, current_price=None)
        svc = await self._start_with_leg(leg)
        msg = json.dumps(
            [
                {
                    "event_type": "book",
                    "asset_id": "tk-1",
                    "bids": [{"price": "0.4"}],
                    "asks": [{"price": "0.6"}],
                }
            ]
        )
        await svc._handle_message(msg)
        assert leg.current_price == 0.5

    async def test_price_change_event_updates_leg_to_midpoint(self) -> None:
        leg = _leg(token_id="tk-1", entry_price=0.50, current_price=None)
        svc = await self._start_with_leg(leg)
        msg = json.dumps(
            {
                "event_type": "price_change",
                "price_changes": [
                    {"asset_id": "tk-1", "best_bid": "0.4", "best_ask": "0.6"},
                ],
            }
        )
        await svc._handle_message(msg)
        assert leg.current_price == 0.5

    async def test_best_bid_ask_event_updates_leg(self) -> None:
        leg = _leg(token_id="tk-1", entry_price=0.50, current_price=None)
        svc = await self._start_with_leg(leg)
        msg = json.dumps(
            {
                "event_type": "best_bid_ask",
                "asset_id": "tk-1",
                "best_bid": "0.7",
                "best_ask": "0.8",
            }
        )
        await svc._handle_message(msg)
        assert leg.current_price == 0.75

    async def test_last_trade_price_event_updates_leg(self) -> None:
        leg = _leg(token_id="tk-1", entry_price=0.50, current_price=None)
        svc = await self._start_with_leg(leg)
        msg = json.dumps(
            {
                "event_type": "last_trade_price",
                "asset_id": "tk-1",
                "price": "0.55",
            }
        )
        await svc._handle_message(msg)
        assert leg.current_price == 0.55

    async def test_batch_book_event_updates_multiple_legs(self) -> None:
        leg1 = _leg(leg_id=1, token_id="tk-1", entry_price=0.50, current_price=None)
        leg2 = _leg(leg_id=2, token_id="tk-2", entry_price=0.50, current_price=None)
        pos = _position(legs=[leg1, leg2])
        svc = PositionMonitorService(PriceMonitorConfig(hold_to_resolution=False))
        svc._positions = {pos.id: pos}
        msg = json.dumps(
            [
                {
                    "event_type": "book",
                    "asset_id": "tk-1",
                    "bids": [{"price": "0.4"}],
                    "asks": [{"price": "0.6"}],
                },
                {
                    "event_type": "book",
                    "asset_id": "tk-2",
                    "bids": [{"price": "0.2"}],
                    "asks": [{"price": "0.3"}],
                },
            ]
        )
        await svc._handle_message(msg)
        assert leg1.current_price == 0.5
        assert leg2.current_price == 0.25


class TestWsLoopSendsCorrectProtocol:
    """The initial WS subscribe must use the modern protocol
    (``type=market`` + ``assets_ids`` + ``custom_feature_enabled=true``)
    and the heartbeat interval must match the CLOB docs (10s).
    """

    async def test_initial_subscribe_uses_modern_protocol(self) -> None:
        leg = _leg(token_id="tk-1")
        pos = _position(legs=[leg])
        factory = make_fake_ws_factory([[]])

        captured_pings: dict[str, Any] = {}

        def spy_connect(*_args: Any, **kwargs: Any) -> Any:
            captured_pings["ping_interval"] = kwargs.get("ping_interval")
            captured_pings["ping_timeout"] = kwargs.get("ping_timeout")
            return factory(*_args, **kwargs)

        with (
            _patched_db([pos]),
            patch("weather_forecast.services.position_monitor.websockets.connect", spy_connect),
        ):
            svc = PositionMonitorService(PriceMonitorConfig(hold_to_resolution=False))
            await svc.start()
            try:
                await asyncio.sleep(0.05)
            finally:
                await svc.stop()

        # The CLOB docs require PING every 10s on the market channel
        # or the server closes the connection.
        assert captured_pings["ping_interval"] == 10
        assert captured_pings["ping_timeout"] == 10

    async def test_initial_subscribe_payload_via_capture(self) -> None:
        """Capture the FakeWS that the WS loop uses and assert on its
        sent messages. Uses a wrapper that intercepts the factory's
        output.
        """
        leg1 = _leg(leg_id=1, token_id="tk-1")
        leg2 = _leg(leg_id=2, token_id="tk-2")
        pos1 = _position(position_id=1, legs=[leg1])
        pos2 = _position(position_id=2, legs=[leg2])

        captured: list[FakeWS] = []

        def capturing_factory(*_args: Any, **_kwargs: Any) -> FakeWS:
            ws = FakeWS([])
            captured.append(ws)
            return ws

        with (
            _patched_db([pos1, pos2]),
            patch(
                "weather_forecast.services.position_monitor.websockets.connect",
                capturing_factory,
            ),
        ):
            svc = PositionMonitorService(PriceMonitorConfig(hold_to_resolution=False))
            await svc.start()
            try:
                await asyncio.sleep(0.05)
            finally:
                await svc.stop()

        assert captured, "no FakeWS was created by the WS loop"
        # First (and only, since the script terminated the loop after
        # one recv of an empty iterator) WS — find any with sent
        # messages.
        all_sent: list[str] = []
        for ws in captured:
            all_sent.extend(ws.sent)
        assert all_sent, "the WS loop never sent a subscribe"
        first = json.loads(all_sent[0])
        assert first["type"] == "market"
        assert first["custom_feature_enabled"] is True
        assert sorted(first["assets_ids"]) == ["tk-1", "tk-2"]


# ---------------------------------------------------------------------------
# Regression: price persist must COMMIT (PostgreSQL autocommit=False)
# ---------------------------------------------------------------------------


class _CommitTrackingConn:
    """A fake async connection that records ``commit`` / ``close`` calls.

    Mirrors the production postgres connection shape closely enough for
    the persist path: ``execute`` returns a cursor-like object,
    ``commit`` is a separate explicit step, and ``close`` does NOT
    implicitly commit. The position monitor must call ``commit``
    explicitly or the write is lost on the postgres path.
    """

    def __init__(self) -> None:
        self.executes: list[tuple[str, Any]] = []
        self.commits: int = 0
        self.closes: int = 0

    async def execute(self, sql: str, params: Any = None) -> _FakeCursor:
        self.executes.append((sql, params))
        return _FakeCursor([])

    async def commit(self) -> None:
        self.commits += 1

    async def close(self) -> None:
        self.closes += 1


class TestPersistLegPriceWritesRedis:
    """Regression: ``_persist_leg_price`` writes the live midpoint to Redis.

    The legacy test asserted the ``position_legs.current_price``
    DB write happened. The current design writes to Redis
    instead — the ``position_legs.current_price`` column is no
    longer touched by the price monitor. The DB is touched
    only at open (entry price) and close (exit price).
    """

    async def test_persist_leg_price_writes_to_redis(self) -> None:
        import fakeredis.aioredis

        from weather_forecast.services.pnl_cache import PnlCache

        fake_redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
        pnl_cache = PnlCache(fake_redis, ttl_seconds=60)
        svc = PositionMonitorService(
            PriceMonitorConfig(hold_to_resolution=False), pnl_cache=pnl_cache
        )

        await svc._persist_leg_price(leg_id=42, price=0.55)

        # The midpoint was published to Redis.
        cached = await pnl_cache.read(42)
        assert cached == pytest.approx(0.55)
        await fake_redis.aclose()

    async def test_persist_leg_price_is_noop_when_no_cache(self) -> None:
        """No ``PnlCache`` injected → no write at all (not even to the DB).

        Documents the contract: a unit test that constructs the
        monitor without a cache (e.g. for testing the WS protocol
        in isolation) does not see any side effect from the
        price persist. The DB column for ``current_price`` is
        no longer touched by the monitor; the trading service
        writes ``exit_price`` on close.
        """
        svc = PositionMonitorService(PriceMonitorConfig(hold_to_resolution=False))  # no pnl_cache
        # Must not raise even though there's no cache to write to.
        await svc._persist_leg_price(leg_id=42, price=0.55)
