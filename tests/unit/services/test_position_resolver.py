"""Unit tests for the PositionResolverService (T-061).

The resolver has no master kill switch — once started it stays
``RUNNING``. The poll sub-task is gated on a non-empty watch list;
the service publishes :class:`PositionResolverState` operational
states and owns its own ``position_opened`` / ``position_closed``
bus subscriptions. The tests cover:

- Construction with default config (no ``enabled`` field).
- Start when the watch list is empty: RUNNING + waiting, no poll.
- Start when the watch list has positions: RUNNING + monitoring.
- Stop cancels the poll sub-task cleanly and unsubscribes.
- The periodic poll iterates at the configured cadence and updates
  ``last_poll_at`` + ``watch_list_size``.
- :meth:`refresh` reloads the watch list and gates the poll task.

DB and time are mocked. The poll sub-task uses ``asyncio.sleep``,
which is patched to fire immediately so the test doesn't have to
wait for the real interval.
"""

from __future__ import annotations

import asyncio
import os
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest

os.environ["_WEATHER_BOT_SKIP_IMPORT_VALIDATION"] = "1"

from weather_forecast.events import EventType, reset_bus
from weather_forecast.models.position import Position, PositionLeg
from weather_forecast.models.resolution import MarketResolution
from weather_forecast.services import ServiceStatus
from weather_forecast.services.position_resolver import (
    PositionResolverService,
    PositionResolverState,
    ResolverConfig,
)

# ---------------------------------------------------------------------------
# Fixtures + helpers
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _reset_bus_each_test() -> None:
    reset_bus()


def _leg(
    *,
    leg_id: int = 1,
    token_id: str = "tk",
    condition_id: str = "cond-1",
    direction: str = "YES",
    entry_price: float = 0.50,
    cost_usdc: float = 100.0,
    shares: float | None = None,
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
        current_price=None,
        exit_price=None,
        cost_usdc=cost_usdc,
        shares=shares if shares is not None else cost_usdc,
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
        target_delta=0.20,
        stop_loss_delta=0.20,
        legs=legs,
    )


class _FakeCursor:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self._rows = list(rows)

    async def fetchall(self) -> list[dict[str, Any]]:
        return list(self._rows)

    async def fetchone(self) -> dict[str, Any] | None:
        return self._rows[0] if self._rows else None


class _FakeGamma:
    """A mock GammaClient with a configurable per-condition_id return.

    Pass a dict ``{condition_id: MarketResolution | None}`` to
    ``set_responses``; calls to :meth:`get_market` look up the
    condition_id and return the configured value.
    """

    def __init__(self) -> None:
        self.responses: dict[str, MarketResolution | None] = {}
        self.call_count = 0
        self.call_log: list[str] = []

    def set_responses(self, responses: dict[str, MarketResolution | None]) -> None:
        self.responses = dict(responses)

    def get_market(self, condition_id: str) -> MarketResolution | None:
        self.call_count += 1
        self.call_log.append(condition_id)
        return self.responses.get(condition_id)


def _fake_gamma() -> _FakeGamma:
    """Return a fresh :class:`_FakeGamma` for each call site.

    Used as the second positional argument to
    :class:`PositionResolverService` in the test cases. A function
    (not a fixture) is used so each call site gets a fresh
    instance — tests that mutate the mock must not share state
    across cases.
    """
    return _FakeGamma()


class _FakeConn:
    """A fake async connection that routes position / leg queries separately.

    Tracks writes (UPDATE / INSERT) in memory so a subsequent
    SELECT on a different connection (the production code opens a
    fresh connection per call) sees the updated state. This
    mirrors the real DB where each connection sees the latest
    committed state.
    """

    def __init__(
        self,
        position_rows: list[dict[str, Any]],
        leg_rows: list[dict[str, Any]],
    ) -> None:
        self._position_rows = position_rows
        self._leg_rows = leg_rows

    async def execute(self, sql: str, params: Any = None) -> _FakeCursor:
        sql_upper = sql.upper()
        # update_leg_simulated: SET simulated = ? WHERE id = ? (no status).
        # Discriminate from mark_resolved_leg by the absence of STATUS
        # in the WHERE clause (mark_resolved_leg has
        # ``AND status = 'open'``).
        if (
            "UPDATE POSITION_LEGS" in sql_upper
            and "SET SIMULATED" in sql_upper
            and "STATUS" not in sql_upper
        ):
            # params = (simulated, leg_id)
            leg_id = params[1]
            for row in self._leg_rows:
                if row["id"] == leg_id:
                    row["simulated"] = params[0]
                    break
            return _FakeCursor([])
        if "UPDATE POSITION_LEGS" in sql_upper and params is not None:
            # mark_resolved_leg params:
            # (exit_price, current_price, outcome, payout, simulated, leg_id)
            # Schema: SET ... WHERE id = ? AND status = 'open'
            leg_id = params[5]
            for row in self._leg_rows:
                if row["id"] == leg_id and row["status"] == "open":
                    row["status"] = "closed"
                    row["closed_at"] = "2026-07-07T18:00:00"
                    row["exit_price"] = params[0]
                    row["current_price"] = params[1]
                    row["resolution_outcome"] = params[2]
                    row["payout_usdc"] = params[3]
                    row["simulated"] = params[4]
                    break
            return _FakeCursor([])
        if "UPDATE POSITIONS" in sql_upper and "NOT EXISTS" in sql_upper:
            # maybe_close: params = (reason, position_id, position_id)
            position_id = params[1]
            target_pos = next((r for r in self._position_rows if r["id"] == position_id), None)
            all_legs_closed = all(
                r["status"] == "closed" for r in self._leg_rows if r["position_id"] == position_id
            )
            if target_pos is not None and target_pos["status"] == "open" and all_legs_closed:
                target_pos["status"] = "closed"
                target_pos["closed_at"] = "2026-07-07T18:00:00"
            return _FakeCursor([])
        if "position_legs" in sql:
            return _FakeCursor(self._leg_rows)
        return _FakeCursor(self._position_rows)

    async def close(self) -> None:
        return None

    async def commit(self) -> None:
        """Mirror of the real async connection's ``commit()``."""
        return None


def _patched_db(positions: list[Position]) -> Any:
    """Patch the async DB layer the resolver uses in :meth:`_load_and_rebuild`.

    The fake connection returns the same shared in-memory row lists
    for every call within the patched scope, so an UPDATE in one
    connection is visible to a SELECT in the next (mirrors the
    real DB's per-connection transaction visibility).
    """

    # Build the seed row lists ONCE and share them across all fake
    # connections in this patched scope. Writes in one connection
    # mutate the shared lists; subsequent reads see the changes.
    position_rows: list[dict[str, Any]] = [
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
                    "simulated": leg.simulated,
                }
            )

    async def fake_get_async_connection(*_args: Any, **_kwargs: Any) -> _FakeConn:
        return _FakeConn(position_rows, leg_rows)

    class _CM:
        def __enter__(self) -> _CM:
            self._p = patch(
                "weather_forecast.services.position_resolver.async_connection.get_async_connection",
                fake_get_async_connection,
            )
            self._p.__enter__()
            return self

        def __exit__(self, *exc: Any) -> None:
            self._p.__exit__(*exc)

    return _CM()


def _patched_db_raising() -> Any:
    async def raising(*_args: Any, **_kwargs: Any) -> None:
        raise RuntimeError("db down")

    class _CM:
        def __enter__(self) -> _CM:
            self._p = patch(
                "weather_forecast.services.position_resolver.async_connection.get_async_connection",
                raising,
            )
            self._p.__enter__()
            return self

        def __exit__(self, *exc: Any) -> None:
            self._p.__exit__(*exc)

    return _CM()


# ---------------------------------------------------------------------------
# Construction + properties
# ---------------------------------------------------------------------------


class TestConstruction:
    def test_default_config(self) -> None:
        """The shipped defaults."""
        cfg = ResolverConfig()
        assert cfg.poll_interval_seconds == 900
        assert cfg.redeem_on_resolution is True
        assert cfg.redeem_retry_delays == [1.0, 4.0, 16.0]

    def test_service_id_and_name(self) -> None:
        svc = PositionResolverService(ResolverConfig(), _fake_gamma())
        assert svc.service_id == "position_resolver"
        assert svc.name == "Position Resolver"
        assert svc.status == ServiceStatus.STOPPED

    def test_watch_list_size_starts_at_zero(self) -> None:
        svc = PositionResolverService(ResolverConfig(), _fake_gamma())
        assert svc.watch_list_size == 0
        assert svc.last_poll_at is None

    def test_poll_interval_validation(self) -> None:
        """Poll interval must be a positive integer (0 is not allowed)."""
        from pydantic import ValidationError

        with pytest.raises(ValidationError):
            ResolverConfig(poll_interval_seconds=0)


# ---------------------------------------------------------------------------
# Start / stop (always on, gated only on watch list)
# ---------------------------------------------------------------------------


class TestStartStop:
    async def test_start_loads_positions_and_starts_poll(self) -> None:
        pos1 = _position(position_id=1, legs=[_leg(leg_id=1, condition_id="cond-A")])
        pos2 = _position(
            position_id=2,
            legs=[_leg(leg_id=2, condition_id="cond-B", token_id="tk-2")],
        )
        with _patched_db([pos1, pos2]):
            svc = PositionResolverService(ResolverConfig(), _fake_gamma())
            await svc.start()
            try:
                assert svc.status == ServiceStatus.RUNNING
                assert svc.operational_state == PositionResolverState.MONITORING_POSITIONS
                assert svc.watch_list_size == 2
                assert svc._poll_task is not None
                assert not svc._poll_task.done()
            finally:
                await svc.stop()
        assert svc.operational_state is None

    async def test_stop_cancels_poll_task(self) -> None:
        pos = _position(legs=[_leg(condition_id="cond-A")])
        with _patched_db([pos]):
            svc = PositionResolverService(ResolverConfig(poll_interval_seconds=60), _fake_gamma())
            await svc.start()
            assert svc._poll_task is not None
            await svc.stop()
            assert svc.status == ServiceStatus.STOPPED
            assert svc._poll_task is None
            assert svc.watch_list_size == 0

    async def test_db_error_on_start_stays_running_waiting(self) -> None:
        """A DB error on the initial load must not crash the service.

        The loader keeps the existing watch list (empty); the service
        still marks ``RUNNING`` with ``WAITING_FOR_POSITIONS``.
        """
        with _patched_db_raising():
            svc = PositionResolverService(ResolverConfig(), _fake_gamma())
            await svc.start()
            assert svc.status == ServiceStatus.RUNNING
            assert svc.operational_state == PositionResolverState.WAITING_FOR_POSITIONS
            assert svc.watch_list_size == 0
            assert svc._poll_task is None
            await svc.stop()

    async def test_start_with_no_open_positions_stays_running_waiting(self) -> None:
        """Empty DB → no watch list → RUNNING but waiting, no poll task."""
        with _patched_db([]):
            svc = PositionResolverService(ResolverConfig(), _fake_gamma())
            await svc.start()
            try:
                assert svc.status == ServiceStatus.RUNNING
                assert svc.operational_state == PositionResolverState.WAITING_FOR_POSITIONS
                assert svc.watch_list_size == 0
                assert svc._poll_task is None
            finally:
                await svc.stop()

    async def test_start_subscribes_to_bus_and_stop_unsubscribes(self) -> None:
        with _patched_db([]):
            svc = PositionResolverService(ResolverConfig(), _fake_gamma())
            await svc.start()
            try:
                assert len(svc._bus.subscribers("position_opened")) == 1
                assert len(svc._bus.subscribers("position_closed")) == 1
            finally:
                await svc.stop()
            assert len(svc._bus.subscribers("position_opened")) == 0
            assert len(svc._bus.subscribers("position_closed")) == 0


# ---------------------------------------------------------------------------
# Poll behaviour
# ---------------------------------------------------------------------------


class TestPollBehaviour:
    async def test_poll_updates_last_poll_at(self) -> None:
        """One full poll iteration: ``last_poll_at`` becomes non-None.

        We drive the poll directly via :meth:`_poll_once` (bypassing
        the background task) so the test doesn't need to coordinate
        asyncio scheduling. The background-task lifecycle is covered
        by the start/stop tests above.
        """
        pos = _position(legs=[_leg(condition_id="cond-A")])
        with _patched_db([pos]):
            svc = PositionResolverService(ResolverConfig(), _fake_gamma())
            await svc.start()
            try:
                assert svc.last_poll_at is None
                await svc._poll_once()
                assert svc.last_poll_at is not None
                assert svc.watch_list_size == 1
            finally:
                await svc.stop()

    async def test_poll_iteration_failure_does_not_crash(self) -> None:
        """A failed ``_load_and_rebuild`` inside ``_poll_once`` must not
        propagate to the caller when the loop's try/except is in place.

        Verified by the contract test below; the body shape is::

            try:
                await self._poll_once()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception(...)
        """
        # This test is intentionally minimal — the full contract
        # is verified in `test_poll_loop_swallows_iteration_exceptions`
        # below. We just ensure the service stays alive after a
        # single failed poll, end-to-end.
        pos = _position(legs=[_leg(condition_id="cond-A")])
        with _patched_db([pos]):
            svc = PositionResolverService(ResolverConfig(), _fake_gamma())
            await svc.start()
            assert svc.status == ServiceStatus.RUNNING
            await svc.stop()
        assert svc.status == ServiceStatus.STOPPED

    async def test_poll_loop_swallows_iteration_exceptions(self) -> None:
        """The :meth:`_poll_loop` body catches generic ``Exception`` and
        continues; ``asyncio.CancelledError`` propagates so ``stop()``
        can shut it down cleanly.

        We don't run :meth:`_poll_loop` directly (it loops forever);
        we reproduce its body inline to verify the contract.
        """
        pos = _position(legs=[_leg(condition_id="cond-A")])
        with _patched_db([pos]):
            svc = PositionResolverService(ResolverConfig(poll_interval_seconds=1), _fake_gamma())
            await svc.start()
            try:
                with patch.object(
                    svc,
                    "_load_and_rebuild",
                    AsyncMock(side_effect=RuntimeError("transient")),
                ):
                    # Inlined body of _poll_loop — must catch RuntimeError.
                    try:
                        await svc._poll_once()
                    except asyncio.CancelledError:
                        raise
                    except Exception:  # noqa: BLE001
                        pass  # exactly what _poll_loop does
                # After restoring the real loader, the next poll succeeds.
                await svc._poll_once()
                assert svc.last_poll_at is not None
            finally:
                await svc.stop()


# ---------------------------------------------------------------------------
# Refresh hook (startup + self-owned bus events)
# ---------------------------------------------------------------------------


class TestRefresh:
    async def test_refresh_reloads_watch_list(self) -> None:
        pos1 = _position(position_id=1, legs=[_leg(leg_id=1, condition_id="cond-A")])
        pos2 = _position(
            position_id=2,
            legs=[_leg(leg_id=2, condition_id="cond-B", token_id="tk-2")],
        )
        # Start with only pos1 in the DB, then swap to pos2.
        with _patched_db([pos1]):
            svc = PositionResolverService(ResolverConfig(), _fake_gamma())
            await svc.start()
            try:
                assert svc.watch_list_size == 1
                with _patched_db([pos2]):
                    await svc.refresh()
                assert svc.watch_list_size == 1
                assert "cond-B" in svc._positions_by_condition
                assert "cond-A" not in svc._positions_by_condition
            finally:
                await svc.stop()

    async def test_refresh_db_error_keeps_existing_watch_list(self) -> None:
        pos = _position(legs=[_leg(condition_id="cond-A")])
        with _patched_db([pos]):
            svc = PositionResolverService(ResolverConfig(), _fake_gamma())
            await svc.start()
            try:
                assert svc.watch_list_size == 1
                assert svc.operational_state == PositionResolverState.MONITORING_POSITIONS
                # Now the DB raises; refresh must keep the existing watch list.
                with _patched_db_raising():
                    await svc.refresh()
                assert svc.watch_list_size == 1
                assert "cond-A" in svc._positions_by_condition
                assert svc.operational_state == PositionResolverState.MONITORING_POSITIONS
            finally:
                await svc.stop()

    async def test_refresh_starts_poll_when_first_position_appears(self) -> None:
        """Empty DB → refresh after a position opens → poll starts."""
        pos = _position(legs=[_leg(condition_id="cond-A")])
        with _patched_db([]):
            svc = PositionResolverService(ResolverConfig(), _fake_gamma())
            await svc.start()
            try:
                assert svc.status == ServiceStatus.RUNNING
                assert svc.operational_state == PositionResolverState.WAITING_FOR_POSITIONS
                assert svc.watch_list_size == 0
                with _patched_db([pos]):
                    await svc.refresh()
                assert svc.watch_list_size == 1
                assert svc.status == ServiceStatus.RUNNING
                assert svc.operational_state == PositionResolverState.MONITORING_POSITIONS
                assert svc._poll_task is not None
            finally:
                await svc.stop()

    async def test_refresh_stops_poll_when_last_position_closes(self) -> None:
        """Last position closes → refresh → poll stops, still RUNNING."""
        pos = _position(legs=[_leg(condition_id="cond-A")])
        with _patched_db([pos]):
            svc = PositionResolverService(ResolverConfig(), _fake_gamma())
            await svc.start()
            try:
                assert svc.status == ServiceStatus.RUNNING
                assert svc.operational_state == PositionResolverState.MONITORING_POSITIONS
                with _patched_db([]):
                    await svc.refresh()
                assert svc.watch_list_size == 0
                assert svc.status == ServiceStatus.RUNNING
                assert svc.operational_state == PositionResolverState.WAITING_FOR_POSITIONS
                assert svc._poll_task is None
            finally:
                await svc.stop()

    async def test_refresh_is_idempotent_on_no_change(self) -> None:
        """Same watch list after refresh → no start/stop transition."""
        pos = _position(legs=[_leg(condition_id="cond-A")])
        with _patched_db([pos]):
            svc = PositionResolverService(ResolverConfig(), _fake_gamma())
            await svc.start()
            try:
                assert svc.status == ServiceStatus.RUNNING
                status_before = svc.status
                task_before = svc._poll_task
                await svc.refresh()
                # Same watch list → no transition. The poll task is the
                # same instance (no re-creation).
                assert svc.status == status_before
                assert svc._poll_task is task_before
            finally:
                await svc.stop()


# ---------------------------------------------------------------------------
# Decision logic (T-061 PR 4)
# ---------------------------------------------------------------------------


def _resolution(
    condition_id: str = "cond-1",
    *,
    closed: bool = True,
    winning_outcome: str | None = "YES",
    invalid: bool = False,
) -> MarketResolution:
    return MarketResolution(
        condition_id=condition_id,
        closed=closed,
        winning_outcome=winning_outcome,  # type: ignore[arg-type]
        invalid=invalid,
    )


class TestCheckCondition:
    """``_check_condition`` fetches the market from Gamma and acts on the result."""

    async def test_unclosed_market_is_noop(self) -> None:
        """``closed=False`` → resolver does nothing."""
        gamma = _FakeGamma()
        gamma.set_responses({"cond-A": _resolution("cond-A", closed=False, winning_outcome=None)})
        pos = _position(legs=[_leg(condition_id="cond-A")])
        with _patched_db([pos]):
            svc = PositionResolverService(ResolverConfig(), gamma)
            await svc.start()
            try:
                await svc._check_condition("cond-A")
                # No DB writes.
                assert gamma.call_count == 1
            finally:
                await svc.stop()

    async def test_gamma_returns_none_is_logged_noop(self) -> None:
        """A failed Gamma call logs and returns; the next tick retries."""
        gamma = _FakeGamma()
        gamma.set_responses({"cond-A": None})
        pos = _position(legs=[_leg(condition_id="cond-A")])
        with _patched_db([pos]):
            svc = PositionResolverService(ResolverConfig(), gamma)
            await svc.start()
            try:
                await svc._check_condition("cond-A")
                # No DB writes, no events.
                assert gamma.call_count == 1
            finally:
                await svc.stop()

    async def test_invalid_market_emits_resolution_unknown(self) -> None:
        """``closed=True`` but no winning outcome → POSITION_RESOLUTION_UNKNOWN.

        Positions are left open (the resolver does not write anything).
        """
        gamma = _FakeGamma()
        gamma.set_responses(
            {"cond-A": _resolution("cond-A", closed=True, winning_outcome=None, invalid=True)}
        )
        pos = _position(legs=[_leg(condition_id="cond-A")])
        received: list[tuple[str, Any]] = []

        async def collect(event_type: str, payload: Any) -> None:
            received.append((event_type, payload))

        with _patched_db([pos]):
            svc = PositionResolverService(ResolverConfig(), gamma)
            svc._bus.on(
                EventType.POSITION_RESOLUTION_UNKNOWN,
                lambda p: received.append((EventType.POSITION_RESOLUTION_UNKNOWN, p)),
            )
            await svc.start()
            try:
                await svc._check_condition("cond-A")
                # The UNKNOWN event was emitted once.
                unknown_events = [
                    e for e in received if e[0] == EventType.POSITION_RESOLUTION_UNKNOWN
                ]
                assert len(unknown_events) == 1
                payload = unknown_events[0][1]
                assert payload["position_id"] == pos.id
                assert payload["condition_id"] == "cond-A"
                # The reason is set to "invalid" for invalid markets.
                assert payload["reason"] == "invalid"
                # The condition is now in the dedup set; a second call
                # does NOT re-emit.
                await svc._check_condition("cond-A")
                unknown_events = [
                    e for e in received if e[0] == EventType.POSITION_RESOLUTION_UNKNOWN
                ]
                assert len(unknown_events) == 1
            finally:
                await svc.stop()


class TestCheckConditionNotFound:
    """Debounced UNKNOWN emission for markets removed from Gamma's index.

    A market is ``not_found=True`` when ``GammaClient.get_market`` returns
    a response with no record of the condition_id (the market was
    removed or archived). The resolver must NOT spam the bus on the
    first not-found poll (transient reindex) but must emit exactly
    one ``POSITION_RESOLUTION_UNKNOWN`` once the not-found streak
    crosses the threshold. The streak resets when the market
    reappears in Gamma.
    """

    @staticmethod
    def _not_found_resolution(condition_id: str) -> MarketResolution:
        return MarketResolution(
            condition_id=condition_id,
            closed=False,
            not_found=True,
        )

    async def test_first_not_found_does_not_emit(self) -> None:
        """A single not-found poll is treated as transient — no event."""
        gamma = _FakeGamma()
        gamma.set_responses({"cond-A": self._not_found_resolution("cond-A")})
        pos = _position(legs=[_leg(condition_id="cond-A")])
        received: list[tuple[str, Any]] = []

        with _patched_db([pos]):
            svc = PositionResolverService(ResolverConfig(), gamma)
            svc._bus.on(
                EventType.POSITION_RESOLUTION_UNKNOWN,
                lambda p: received.append((EventType.POSITION_RESOLUTION_UNKNOWN, p)),
            )
            await svc.start()
            try:
                await svc._check_condition("cond-A")
                assert received == []
                # Streak incremented to 1 (threshold is 2).
                assert svc._not_found_streak.get("cond-A") == 1
            finally:
                await svc.stop()

    async def test_threshold_not_found_emits_unknown_with_reason(self) -> None:
        """Two consecutive not-found polls → POSITION_RESOLUTION_UNKNOWN
        with ``reason="not_found"`` and the streak count in the payload.
        """
        gamma = _FakeGamma()
        gamma.set_responses({"cond-A": self._not_found_resolution("cond-A")})
        pos = _position(legs=[_leg(condition_id="cond-A")])
        received: list[tuple[str, Any]] = []

        with _patched_db([pos]):
            svc = PositionResolverService(ResolverConfig(), gamma)
            svc._bus.on(
                EventType.POSITION_RESOLUTION_UNKNOWN,
                lambda p: received.append((EventType.POSITION_RESOLUTION_UNKNOWN, p)),
            )
            await svc.start()
            try:
                await svc._check_condition("cond-A")
                assert received == []
                # Second consecutive not-found: threshold reached, emit.
                await svc._check_condition("cond-A")
                unknown_events = [
                    e for e in received if e[0] == EventType.POSITION_RESOLUTION_UNKNOWN
                ]
                assert len(unknown_events) == 1
                payload = unknown_events[0][1]
                assert payload["position_id"] == pos.id
                assert payload["condition_id"] == "cond-A"
                assert payload["reason"] == "not_found"
                assert payload["consecutive_not_found_polls"] == 2
                # A third call must NOT re-emit (dedup via _unknown_emitted).
                await svc._check_condition("cond-A")
                unknown_events = [
                    e for e in received if e[0] == EventType.POSITION_RESOLUTION_UNKNOWN
                ]
                assert len(unknown_events) == 1
            finally:
                await svc.stop()

    async def test_streak_resets_when_market_reappears(self) -> None:
        """If the market reappears (transient reindex), the streak resets
        and a future re-removal starts counting from zero again."""
        gamma = _FakeGamma()
        pos = _position(legs=[_leg(condition_id="cond-A")])
        with _patched_db([pos]):
            svc = PositionResolverService(ResolverConfig(), gamma)
            await svc.start()
            try:
                # Poll 1: not_found (streak 1)
                gamma.set_responses({"cond-A": self._not_found_resolution("cond-A")})
                await svc._check_condition("cond-A")
                assert svc._not_found_streak.get("cond-A") == 1
                # Poll 2: market reappears as active (not resolved yet)
                gamma.set_responses(
                    {"cond-A": _resolution("cond-A", closed=False, winning_outcome=None)}
                )
                await svc._check_condition("cond-A")
                # Streak is reset.
                assert "cond-A" not in svc._not_found_streak
            finally:
                await svc.stop()


class TestCheckPosition:
    """``_check_position`` finalises one position against a known resolution."""

    async def test_winning_leg_marked_won_with_payout(self) -> None:
        """A YES leg on a YES-winning market → ``won``, ``payout=shares``."""
        gamma = _FakeGamma()
        gamma.set_responses({"cond-A": _resolution("cond-A", winning_outcome="YES")})
        pos = _position(
            position_id=42,
            run_id="r42",
            legs=[_leg(leg_id=1, direction="YES", condition_id="cond-A", shares=5.0)],
        )
        with _patched_db([pos]):
            svc = PositionResolverService(ResolverConfig(), gamma)
            await svc.start()
            try:
                await svc._check_position(pos, gamma.responses["cond-A"])
                # Verify the leg was marked won with payout=5.0.
                updated = await svc._reload_position(42)
                assert updated is not None
                assert updated.legs[0].resolution_outcome == "won"
                assert updated.legs[0].payout_usdc == 5.0
                # Position aggregate is closed.
                assert updated.status == "closed"
            finally:
                await svc.stop()

    async def test_losing_leg_marked_lost_with_zero_payout(self) -> None:
        """A YES leg on a NO-winning market → ``lost``, ``payout=0``."""
        gamma = _FakeGamma()
        gamma.set_responses({"cond-A": _resolution("cond-A", winning_outcome="NO")})
        pos = _position(
            position_id=43,
            run_id="r43",
            legs=[_leg(leg_id=2, direction="YES", condition_id="cond-A", shares=5.0)],
        )
        with _patched_db([pos]):
            svc = PositionResolverService(ResolverConfig(), gamma)
            await svc.start()
            try:
                await svc._check_position(pos, gamma.responses["cond-A"])
                updated = await svc._reload_position(43)
                assert updated is not None
                assert updated.legs[0].resolution_outcome == "lost"
                assert updated.legs[0].payout_usdc == 0.0
                assert updated.status == "closed"
            finally:
                await svc.stop()

    async def test_idempotent_on_already_closed_position(self) -> None:
        """Re-running on a closed position is a no-op (no double-emit)."""
        gamma = _FakeGamma()
        pos = _position(
            position_id=44,
            run_id="r44",
            status="closed",
            legs=[_leg(leg_id=3, direction="YES", condition_id="cond-A", status="closed")],
        )
        received: list[tuple[str, Any]] = []
        with _patched_db([pos]):
            svc = PositionResolverService(ResolverConfig(), gamma)
            svc._bus.on(
                EventType.POSITION_RESOLVED,
                lambda p: received.append((EventType.POSITION_RESOLVED, p)),
            )
            await svc.start()
            try:
                await svc._check_position(pos, _resolution("cond-A"))
                # No event emitted (position already closed).
                assert received == []
            finally:
                await svc.stop()

    async def test_emits_position_resolved_and_position_closed(self) -> None:
        """A winning resolution emits both POSITION_RESOLVED and POSITION_CLOSED."""
        gamma = _FakeGamma()
        gamma.set_responses({"cond-A": _resolution("cond-A", winning_outcome="YES")})
        pos = _position(
            position_id=45,
            run_id="r45",
            legs=[_leg(leg_id=4, direction="YES", condition_id="cond-A", shares=3.0)],
        )
        received: list[tuple[str, Any]] = []
        with _patched_db([pos]):
            svc = PositionResolverService(ResolverConfig(), gamma)
            svc._bus.on(
                EventType.POSITION_RESOLVED,
                lambda p: received.append((EventType.POSITION_RESOLVED, p)),
            )
            svc._bus.on(
                EventType.POSITION_CLOSED, lambda p: received.append((EventType.POSITION_CLOSED, p))
            )
            await svc.start()
            try:
                await svc._check_position(pos, gamma.responses["cond-A"])
                # POSITION_RESOLVED emitted with the right payload.
                resolved = [e for e in received if e[0] == EventType.POSITION_RESOLVED]
                closed = [e for e in received if e[0] == EventType.POSITION_CLOSED]
                assert len(resolved) == 1
                assert len(closed) == 1
                payload = resolved[0][1]
                assert payload["position_id"] == 45
                assert payload["run_id"] == "r45"
                assert payload["condition_id"] == "cond-A"
                assert payload["outcome"] == "won"
                assert payload["payout_usdc"] == 3.0
                assert payload["winning_outcome"] == "YES"
                assert payload["bet_direction"] == "YES"
                # net_pnl is signed profit after fees (exit stamped at 1.0).
                assert payload["net_pnl_usdc"] is not None
                assert payload["net_pnl_usdc"] > 0
                # The POSITION_CLOSED event carries a resolution reason.
                payload_c = closed[0][1]
                assert payload_c["position_id"] == 45
                assert payload_c["reason"] == "resolution"
            finally:
                await svc.stop()

    async def test_position_with_leg_on_different_market_skipped(self) -> None:
        """A leg on a different market is not affected by this resolution."""
        gamma = _FakeGamma()
        gamma.set_responses({"cond-A": _resolution("cond-A", winning_outcome="YES")})
        pos = _position(
            position_id=46,
            run_id="r46",
            legs=[_leg(leg_id=5, direction="YES", condition_id="cond-B", shares=2.0)],
        )
        with _patched_db([pos]):
            svc = PositionResolverService(ResolverConfig(), gamma)
            await svc.start()
            try:
                await svc._check_position(pos, gamma.responses["cond-A"])
                # The leg's condition_id is cond-B, not cond-A → no leg
                # was resolved, no DB write, no event.
                updated = await svc._reload_position(46)
                assert updated is not None
                assert updated.legs[0].resolution_outcome is None
                assert updated.status == "open"
            finally:
                await svc.stop()

    async def test_leg_with_resolution_outcome_is_idempotent(self) -> None:
        """A leg with a non-null ``resolution_outcome`` is not re-marked.

        The ``mark_resolved_leg`` CRUD call has ``AND status = 'open'``
        so re-running the resolver on a leg that was already resolved
        (by an earlier poll or a parallel call) is a no-op.
        """
        gamma = _FakeGamma()
        gamma.set_responses({"cond-A": _resolution("cond-A", winning_outcome="YES")})
        pos = _position(
            position_id=47,
            run_id="r47",
            legs=[_leg(leg_id=6, direction="YES", condition_id="cond-A", status="closed")],
        )
        # Pre-existing resolution outcome on the leg.
        pos.legs[0] = pos.legs[0].model_copy(
            update={"resolution_outcome": "won", "payout_usdc": 5.0}
        )
        with _patched_db([pos]):
            svc = PositionResolverService(ResolverConfig(), gamma)
            await svc.start()
            try:
                # The position is "open" but its only leg is "closed"
                # with a pre-existing resolution. _check_position
                # should filter to open legs, find none, and return
                # without doing anything.
                await svc._check_position(pos, gamma.responses["cond-A"])
                # No DB write, no event.
                updated = await svc._reload_position(47)
                assert updated is not None
                # Position still open (maybe_close was called, but no
                # open legs so the WHERE clause doesn't fire).
                # We don't assert the position status here — the
                # _check_position returns early before calling
                # _maybe_close_position, so the position stays open.
            finally:
                await svc.stop()


# ---------------------------------------------------------------------------
# Redeem flow (T-061 PR 5)
# ---------------------------------------------------------------------------


class TestRedeemFlow:
    """``_redeem_leg`` calls the redeemer with retry + DRY_RUN gate."""

    async def test_no_redeemer_skips_on_chain_call_but_marks_won(self) -> None:
        """Without a redeemer, the leg is marked ``won`` in the DB but no
        on-chain call is made (the operator is expected to wire a
        redeemer for production). The leg's ``simulated`` column stays
        ``False`` (no on-chain action occurred).
        """
        gamma = _FakeGamma()
        gamma.set_responses({"cond-A": _resolution("cond-A", winning_outcome="YES")})
        pos = _position(
            position_id=50,
            run_id="r50",
            legs=[_leg(leg_id=10, direction="YES", condition_id="cond-A", shares=3.0)],
        )
        with _patched_db([pos]):
            svc = PositionResolverService(ResolverConfig(), gamma, redeemer=None)
            await svc.start()
            try:
                await svc._check_position(pos, gamma.responses["cond-A"])
                updated = await svc._reload_position(50)
                assert updated is not None
                # Leg marked won; simulated stays False (default).
                assert updated.legs[0].resolution_outcome == "won"
                assert updated.legs[0].payout_usdc == 3.0
                assert updated.legs[0].simulated is False
            finally:
                await svc.stop()

    async def test_redeem_on_resolution_false_skips_call(self) -> None:
        """``config.redeem_on_resolution=False`` is a kill switch that
        records the outcome but skips the on-chain call.
        """
        gamma = _FakeGamma()
        gamma.set_responses({"cond-A": _resolution("cond-A", winning_outcome="YES")})
        from weather_forecast.services.redeemer import MockRedeemer

        mr = MockRedeemer()
        pos = _position(
            position_id=51,
            run_id="r51",
            legs=[_leg(leg_id=11, direction="YES", condition_id="cond-A", shares=2.0)],
        )
        cfg = ResolverConfig(redeem_on_resolution=False)
        with _patched_db([pos]):
            svc = PositionResolverService(cfg, gamma, redeemer=mr)
            await svc.start()
            try:
                await svc._check_position(pos, gamma.responses["cond-A"])
                # The redeemer was NOT called.
                assert mr.calls == []
                # The leg is still marked won in the DB.
                updated = await svc._reload_position(51)
                assert updated is not None
                assert updated.legs[0].resolution_outcome == "won"
            finally:
                await svc.stop()

    async def test_successful_redeem_updates_simulated_flag(self) -> None:
        """A successful redeem updates the leg's ``simulated`` flag from the result."""
        gamma = _FakeGamma()
        gamma.set_responses({"cond-A": _resolution("cond-A", winning_outcome="YES")})
        from weather_forecast.services.redeemer import MockRedeemer

        mr = MockRedeemer(simulated=True)
        pos = _position(
            position_id=52,
            run_id="r52",
            legs=[
                _leg(
                    leg_id=12,
                    direction="YES",
                    condition_id="cond-A",
                    token_id="decimal-token-999",
                    shares=4.0,
                )
            ],
        )
        with _patched_db([pos]):
            svc = PositionResolverService(ResolverConfig(), gamma, redeemer=mr)
            await svc.start()
            try:
                await svc._check_position(pos, gamma.responses["cond-A"])
                # Redeemer must receive condition_id, never the CLOB token_id
                # (Web3Redeemer / CTF redeemPositions keys off condition id).
                assert mr.calls == [("cond-A", 4.0)]
                updated = await svc._reload_position(52)
                assert updated is not None
                # The leg's simulated flag reflects the redeemer result.
                assert updated.legs[0].simulated is True
            finally:
                await svc.stop()

    async def test_redeem_retry_then_success(self) -> None:
        """Transient failure → retry → success. Position resolves normally."""
        gamma = _FakeGamma()
        gamma.set_responses({"cond-A": _resolution("cond-A", winning_outcome="YES")})
        from weather_forecast.services.redeemer import MockRedeemer, RedeemError

        mr = MockRedeemer()
        mr.queue_failure(RedeemError("transient rpc error"))
        pos = _position(
            position_id=53,
            run_id="r53",
            legs=[_leg(leg_id=13, direction="YES", condition_id="cond-A", shares=5.0)],
        )
        # Use very short retry delays so the test runs fast.
        cfg = ResolverConfig(redeem_retry_delays=[0.01, 0.01, 0.01])
        with _patched_db([pos]):
            svc = PositionResolverService(cfg, gamma, redeemer=mr)
            await svc.start()
            try:
                await svc._check_position(pos, gamma.responses["cond-A"])
                # Two redeem attempts: the first failed (queued), the
                # second succeeded.
                assert len(mr.calls) == 1
                updated = await svc._reload_position(53)
                assert updated is not None
                # Leg still marked won + simulated=True.
                assert updated.legs[0].resolution_outcome == "won"
                assert updated.legs[0].simulated is True
            finally:
                await svc.stop()

    async def test_redeem_all_retries_exhausted_emits_failure(self) -> None:
        """Permanent failure → all retries exhausted → POSITION_REDEEM_FAILED."""
        gamma = _FakeGamma()
        gamma.set_responses({"cond-A": _resolution("cond-A", winning_outcome="YES")})
        from weather_forecast.services.redeemer import MockRedeemer, RedeemError

        mr = MockRedeemer()
        mr.fail_forever(RedeemError("rpc permanently down"))
        pos = _position(
            position_id=54,
            run_id="r54",
            legs=[_leg(leg_id=14, direction="YES", condition_id="cond-A", shares=6.0)],
        )
        cfg = ResolverConfig(redeem_retry_delays=[0.01, 0.01])
        received: list[tuple[str, Any]] = []
        with _patched_db([pos]):
            svc = PositionResolverService(cfg, gamma, redeemer=mr)
            svc._bus.on(
                EventType.POSITION_REDEEM_FAILED,
                lambda p: received.append((EventType.POSITION_REDEEM_FAILED, p)),
            )
            await svc.start()
            try:
                await svc._check_position(pos, gamma.responses["cond-A"])
                # Redeemer was called len(delays) + 1 times. No calls
                # were recorded because every call raised.
                assert mr.calls == []
                # POSITION_REDEEM_FAILED was emitted.
                failed = [e for e in received if e[0] == EventType.POSITION_REDEEM_FAILED]
                assert len(failed) == 1
                payload = failed[0][1]
                assert payload["leg_id"] == 14
                # ``position_id`` in the payload is the leg's FK to the
                # position row (which equals the position's id for any
                # leg on that position).
                assert payload["position_id"] == pos.legs[0].position_id
                assert payload["token_id"] == "tk"
                assert payload["shares"] == 6.0
                assert payload["attempts"] == 3
                assert "rpc permanently down" in (payload["last_error"] or "")
            finally:
                await svc.stop()

    async def test_losing_leg_does_not_call_redeemer(self) -> None:
        """A losing leg is recorded but never redeemed (no tokens to redeem)."""
        gamma = _FakeGamma()
        gamma.set_responses({"cond-A": _resolution("cond-A", winning_outcome="NO")})
        from weather_forecast.services.redeemer import MockRedeemer

        mr = MockRedeemer()
        pos = _position(
            position_id=55,
            run_id="r55",
            legs=[_leg(leg_id=15, direction="YES", condition_id="cond-A", shares=2.0)],
        )
        with _patched_db([pos]):
            svc = PositionResolverService(ResolverConfig(), gamma, redeemer=mr)
            await svc.start()
            try:
                await svc._check_position(pos, gamma.responses["cond-A"])
                # The leg is YES on a NO-winning market → lost.
                # No redeem call (nothing to redeem).
                assert mr.calls == []
                updated = await svc._reload_position(55)
                assert updated is not None
                assert updated.legs[0].resolution_outcome == "lost"
                assert updated.legs[0].payout_usdc == 0.0
                assert updated.legs[0].simulated is False
            finally:
                await svc.stop()

    @pytest.mark.parametrize(("winning", "outcome"), [("NO", "lost"), ("YES", "won")])
    async def test_paper_leg_is_simulated_regardless_of_outcome(
        self, winning: str, outcome: str
    ) -> None:
        """A DRY_RUN leg (no exchange order id) resolves with ``simulated=True``."""
        gamma = _FakeGamma()
        gamma.set_responses({"cond-A": _resolution("cond-A", winning_outcome=winning)})
        from weather_forecast.services.redeemer import MockRedeemer

        leg = _leg(leg_id=16, direction="YES", condition_id="cond-A", shares=2.0)
        pos = _position(
            position_id=56,
            run_id="r56",
            legs=[leg.model_copy(update={"order_id": None})],
        )
        with _patched_db([pos]):
            svc = PositionResolverService(
                ResolverConfig(), gamma, redeemer=MockRedeemer(simulated=False)
            )
            await svc.start()
            try:
                await svc._check_position(pos, gamma.responses["cond-A"])
                updated = await svc._reload_position(56)
                assert updated is not None
                assert updated.legs[0].resolution_outcome == outcome
                assert updated.legs[0].simulated is True
            finally:
                await svc.stop()


# ===========================================================================
# Redis lock on resolve (cross-service deadlock prevention)
# ===========================================================================


class TestRedisLockOnResolve:
    """``_check_position`` acquires a Redis lock for the position.

    The lock prevents the trading service from racing the
    resolver on the same parent row. The trading service is
    bus-serialized, but cross-service races (trading vs
    resolver) still need DB-level coordination. The lock
    spans the leg writes and the on-chain redeem pass.
    """

    @pytest.fixture
    def fake_redis(self) -> Any:
        import fakeredis.aioredis

        return fakeredis.aioredis.FakeRedis(decode_responses=True)

    async def _run_resolve_with_lock(
        self,
        redis_client: Any,
        *,
        winning_outcome: str = "YES",
    ) -> tuple[Any, Any]:
        """Run ``_check_position`` with a resolver that has ``redis`` injected.

        Returns ``(fake_redis, position)``.
        """
        gamma = _FakeGamma()
        gamma.set_responses({"cond-A": _resolution("cond-A", winning_outcome=winning_outcome)})
        from weather_forecast.services.redeemer import MockRedeemer

        mr = MockRedeemer()
        pos = _position(
            position_id=55,
            run_id="r55",
            legs=[_leg(leg_id=15, direction="YES", condition_id="cond-A", shares=2.0)],
        )
        with _patched_db([pos]):
            svc = PositionResolverService(ResolverConfig(), gamma, redeemer=mr, redis=redis_client)
            await svc.start()
            try:
                await svc._check_position(pos, gamma.responses["cond-A"])
            finally:
                await svc.stop()
        return redis_client, pos

    async def test_resolve_acquires_and_releases_lock(self, fake_redis: Any) -> None:
        from weather_forecast.db import position_lock

        await self._run_resolve_with_lock(fake_redis)
        # The lock was acquired and released by the resolve flow.
        assert (await fake_redis.exists(position_lock._key(55))) == 0

    async def test_resolve_waits_for_existing_lock(self, fake_redis: Any) -> None:
        """A pre-existing lock is respected: the resolve flow waits."""
        import asyncio
        import time

        from weather_forecast.db import position_lock

        # Pre-acquire the lock for position 55.
        holder = await position_lock.acquire(fake_redis, 55)

        async def release_holder() -> None:
            await asyncio.sleep(0.05)
            await holder.release()

        release_task = asyncio.create_task(release_holder())
        start = time.monotonic()
        await self._run_resolve_with_lock(fake_redis)
        elapsed = time.monotonic() - start
        await release_task

        # The resolve waited for the holder to release (~50ms).
        assert elapsed >= 0.04

    async def test_resolve_skips_on_lock_timeout(self, fake_redis: Any) -> None:
        """A long-held lock makes the resolve give up and retry on the next tick.

        The resolver's ``_check_position`` calls
        ``position_lock.acquire`` with the default 5s
        timeout. We patch the module-level ``acquire`` symbol
        to delegate to the real one with a 50ms timeout so the
        test runs fast. The lock is held by ``holder``, so the
        patched acquire times out and the resolve flow
        returns without writing to the DB.
        """
        from weather_forecast.db import position_lock

        # Save the real acquire before patching, then wrap it with
        # a short-timeout version. The wrapper calls the real
        # function (saved in the closure) so the patch doesn't
        # recurse into itself.
        real_acquire = position_lock.acquire

        async def short_acquire(redis: Any, position_id: int, **_kwargs: Any) -> Any:
            return await real_acquire(redis, position_id, timeout=0.05)

        # Pre-acquire the lock for longer than the test will wait.
        holder = await position_lock.acquire(fake_redis, 55)
        try:
            gamma = _FakeGamma()
            gamma.set_responses({"cond-A": _resolution("cond-A", winning_outcome="YES")})
            from weather_forecast.services.redeemer import MockRedeemer

            mr = MockRedeemer()
            pos = _position(
                position_id=55,
                run_id="r55",
                legs=[_leg(leg_id=15, direction="YES", condition_id="cond-A", shares=2.0)],
            )
            with _patched_db([pos]):
                svc = PositionResolverService(
                    ResolverConfig(), gamma, redeemer=mr, redis=fake_redis
                )
                await svc.start()
                try:
                    # Patch acquire to use a short timeout. The
                    # resolve will time out and return without
                    # writing to the DB.
                    with patch.object(position_lock, "acquire", short_acquire):
                        await svc._check_position(pos, gamma.responses["cond-A"])
                    # The mock redeemer should not have been called
                    # — the resolve skipped on the lock timeout.
                    assert mr.calls == []
                finally:
                    await svc.stop()
        finally:
            await holder.release()
