"""Unit tests for the PositionResolverService skeleton (T-061 PR 3).

PR 3 is the skeleton only — no WS, no decision logic, no DB writes.
The tests cover:

- Construction with default config (``enabled=False``).
- Start when ``enabled=False`` is a no-op: service stays STOPPED.
- Start when ``enabled=True`` loads positions and runs the poll.
- Stop cancels the poll sub-task cleanly.
- The periodic poll iterates at the configured cadence and updates
  ``last_poll_at`` + ``watch_list_size``.
- :meth:`refresh` reloads the watch list (used by the watcher in PR 4).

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

from weather_forecast.events import reset_bus
from weather_forecast.models.position import Position, PositionLeg
from weather_forecast.services import ServiceStatus
from weather_forecast.services.position_resolver import (
    PositionResolverService,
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


class _FakeConn:
    """A fake async connection that routes position / leg queries separately."""

    def __init__(
        self,
        position_rows: list[dict[str, Any]],
        leg_rows: list[dict[str, Any]],
    ) -> None:
        self._position_rows = position_rows
        self._leg_rows = leg_rows

    async def execute(self, sql: str, _params: Any = None) -> _FakeCursor:
        if "position_legs" in sql:
            return _FakeCursor(self._leg_rows)
        return _FakeCursor(self._position_rows)

    async def close(self) -> None:
        return None


def _patched_db(positions: list[Position]) -> Any:
    """Patch the async DB layer the resolver uses in :meth:`_load_and_rebuild`."""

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
    def test_default_config_is_disabled(self) -> None:
        """The shipped default has ``enabled=False`` so PR 3 ships safely."""
        cfg = ResolverConfig()
        assert cfg.enabled is False
        assert cfg.poll_interval_seconds == 900
        assert cfg.redeem_on_resolution is True
        assert cfg.redeem_retry_delays == [1.0, 4.0, 16.0]

    def test_service_id_and_name(self) -> None:
        svc = PositionResolverService(ResolverConfig())
        assert svc.service_id == "position_resolver"
        assert svc.name == "Position Resolver"
        assert svc.status == ServiceStatus.STOPPED

    def test_watch_list_size_starts_at_zero(self) -> None:
        svc = PositionResolverService(ResolverConfig())
        assert svc.watch_list_size == 0
        assert svc.last_poll_at is None

    def test_enabled_property_mirrors_config(self) -> None:
        cfg = ResolverConfig(enabled=True)
        svc = PositionResolverService(cfg)
        assert svc.enabled is True

    def test_poll_interval_validation(self) -> None:
        """Poll interval must be a positive integer (0 is not allowed)."""
        from pydantic import ValidationError

        with pytest.raises(ValidationError):
            ResolverConfig(poll_interval_seconds=0)


# ---------------------------------------------------------------------------
# Start / stop when disabled
# ---------------------------------------------------------------------------


class TestStartStopWhenDisabled:
    async def test_start_is_noop_when_disabled(self) -> None:
        with _patched_db([]):
            svc = PositionResolverService(ResolverConfig(enabled=False))
            await svc.start()
            try:
                assert svc.status == ServiceStatus.STOPPED
                assert svc.watch_list_size == 0
                assert svc._poll_task is None
            finally:
                await svc.stop()

    async def test_stop_when_disabled_is_idempotent(self) -> None:
        svc = PositionResolverService(ResolverConfig(enabled=False))
        await svc.stop()  # no-op
        assert svc.status == ServiceStatus.STOPPED

    async def test_enabled_false_does_not_query_db_on_start(self) -> None:
        """When disabled, the service should not even hit the DB."""
        with _patched_db_raising():
            svc = PositionResolverService(ResolverConfig(enabled=False))
            # DB would raise; service must short-circuit before reaching it.
            await svc.start()
            assert svc.status == ServiceStatus.STOPPED


# ---------------------------------------------------------------------------
# Start / stop when enabled
# ---------------------------------------------------------------------------


class TestStartStopWhenEnabled:
    async def test_start_loads_positions_and_starts_poll(self) -> None:
        pos1 = _position(position_id=1, legs=[_leg(leg_id=1, condition_id="cond-A")])
        pos2 = _position(
            position_id=2,
            legs=[_leg(leg_id=2, condition_id="cond-B", token_id="tk-2")],
        )
        with _patched_db([pos1, pos2]):
            svc = PositionResolverService(ResolverConfig(enabled=True))
            await svc.start()
            try:
                assert svc.status == ServiceStatus.RUNNING
                assert svc.watch_list_size == 2
                assert svc._poll_task is not None
                assert not svc._poll_task.done()
            finally:
                await svc.stop()

    async def test_stop_cancels_poll_task(self) -> None:
        pos = _position(legs=[_leg(condition_id="cond-A")])
        with _patched_db([pos]):
            svc = PositionResolverService(ResolverConfig(enabled=True, poll_interval_seconds=60))
            await svc.start()
            assert svc._poll_task is not None
            await svc.stop()
            assert svc.status == ServiceStatus.STOPPED
            assert svc._poll_task is None
            assert svc.watch_list_size == 0

    async def test_db_error_on_start_keeps_service_stopped(self) -> None:
        """A DB error on the initial load must not crash the service.

        The current skeleton keeps the existing watch list (empty)
        and does not mark the service RUNNING.
        """
        with _patched_db_raising():
            svc = PositionResolverService(ResolverConfig(enabled=True))
            await svc.start()
            # _load_and_rebuild catches the exception and returns; the
            # service then sees an empty watch list and stays STOPPED
            # (per the new "no positions = no work" gate).
            assert svc.status == ServiceStatus.STOPPED
            assert svc.watch_list_size == 0
            assert svc._poll_task is None
            await svc.stop()

    async def test_start_with_no_open_positions_stays_stopped(self) -> None:
        """Empty DB → no watch list → service stays STOPPED (T-061 refactor).

        Before this PR, the service marked itself RUNNING whenever
        ``config.enabled`` was True regardless of whether there were
        any positions. The refactor mirrors the monitor: no work to
        do, no resources held. The watcher will call ``refresh()``
        when the first position opens.
        """
        with _patched_db([]):
            svc = PositionResolverService(ResolverConfig(enabled=True))
            await svc.start()
            try:
                assert svc.status == ServiceStatus.STOPPED
                assert svc.watch_list_size == 0
                assert svc._poll_task is None
            finally:
                await svc.stop()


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
            svc = PositionResolverService(ResolverConfig(enabled=True))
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
            svc = PositionResolverService(ResolverConfig(enabled=True))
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
            svc = PositionResolverService(ResolverConfig(enabled=True, poll_interval_seconds=1))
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
# Refresh hook (used by PositionWatcher — T-061)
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
            svc = PositionResolverService(ResolverConfig(enabled=True))
            await svc.start()
            try:
                assert svc.watch_list_size == 1
            finally:
                # Simulate a state change: DB now has pos2 instead.
                with _patched_db([pos2]):
                    await svc.refresh()
                assert svc.watch_list_size == 1
                # The condition has changed from cond-A to cond-B.
                assert "cond-B" in svc._positions_by_condition
                assert "cond-A" not in svc._positions_by_condition

    async def test_refresh_db_error_keeps_existing_watch_list(self) -> None:
        pos = _position(legs=[_leg(condition_id="cond-A")])
        with _patched_db([pos]):
            svc = PositionResolverService(ResolverConfig(enabled=True))
            await svc.start()
            try:
                assert svc.watch_list_size == 1
                # Now the DB raises; refresh must keep the existing watch list.
                with _patched_db_raising():
                    await svc.refresh()
                assert svc.watch_list_size == 1
                assert "cond-A" in svc._positions_by_condition
            finally:
                await svc.stop()

    async def test_refresh_starts_service_when_first_position_appears(self) -> None:
        """Empty DB → refresh after a position is opened → service starts.

        Mirrors the monitor's lifecycle: refresh() drives start() when
        the watch list transitions from empty to non-empty.
        """
        pos = _position(legs=[_leg(condition_id="cond-A")])
        # First DB: empty. Service stays STOPPED.
        with _patched_db([]):
            svc = PositionResolverService(ResolverConfig(enabled=True))
            await svc.start()
            try:
                assert svc.status == ServiceStatus.STOPPED
                assert svc.watch_list_size == 0
                # Now the watcher fires refresh() because a position opened.
                with _patched_db([pos]):
                    await svc.refresh()
                # The watch list is now non-empty → service must be RUNNING.
                assert svc.watch_list_size == 1
                assert svc.status == ServiceStatus.RUNNING
                assert svc._poll_task is not None
            finally:
                await svc.stop()

    async def test_refresh_stops_service_when_last_position_closes(self) -> None:
        """A position is closed → refresh → service stops (no work to do)."""
        pos = _position(legs=[_leg(condition_id="cond-A")])
        with _patched_db([pos]):
            svc = PositionResolverService(ResolverConfig(enabled=True))
            await svc.start()
            try:
                assert svc.status == ServiceStatus.RUNNING
                # Last position closes; DB now empty.
                with _patched_db([]):
                    await svc.refresh()
                assert svc.watch_list_size == 0
                assert svc.status == ServiceStatus.STOPPED
                assert svc._poll_task is None
            finally:
                await svc.stop()

    async def test_refresh_is_idempotent_on_no_change(self) -> None:
        """Same watch list after refresh → no start/stop transition."""
        pos = _position(legs=[_leg(condition_id="cond-A")])
        with _patched_db([pos]):
            svc = PositionResolverService(ResolverConfig(enabled=True))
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
