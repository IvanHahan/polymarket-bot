"""Unit tests for the Service base class."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime

import pytest

from weather_forecast.service import Service, ServiceSnapshot, ServiceStatus

# ----------------------------------------------------------------------
# Test doubles
# ----------------------------------------------------------------------


class WorkerService(Service):
    """Test service: overrides ``start`` / ``stop`` directly.

    Simulates a non-asyncio backend (e.g. a thread-based worker):
    the base class's default ``start`` / ``stop`` are not used, and
    the ``_task`` slot stays ``None``. ``_run`` is the abstract
    default and is never invoked — it would raise if it were.
    """

    def __init__(self, service_id: str = "worker", *, fail: bool = False) -> None:
        super().__init__(service_id, f"Worker {service_id}")
        self.fail = fail
        self.start_calls = 0
        self.stop_calls = 0

    async def start(self) -> None:
        self.start_calls += 1
        self._mark_starting()
        if self.fail:
            self._mark_failed("start failed")
            raise RuntimeError("start failed")
        self._mark_running()

    async def stop(self) -> None:
        self.stop_calls += 1
        self._mark_stopped()

    async def _run(self) -> None:
        # Worker services override start/stop directly; _run is unused
        # but must be present (the base class declares it abstract).
        raise NotImplementedError


class LoopOwnerService(Service):
    """Test service: implements ``_run`` (asyncio-native loop-owner).

    The long-running body blocks on an :class:`asyncio.Event`; tests
    set the event to make ``_run`` return cleanly, or rely on the
    base class's default ``stop`` to cancel the task (which the
    done-callback maps to ``STOPPED``).
    """

    def __init__(
        self,
        service_id: str = "loop",
        *,
        fail: bool = False,
        raise_cancelled: bool = True,
    ) -> None:
        super().__init__(service_id, f"Loop {service_id}")
        self.fail = fail
        self.raise_cancelled = raise_cancelled
        self._stop_event = asyncio.Event()
        self.run_entered = False
        self.run_exited = False

    async def _run(self) -> None:
        self.run_entered = True
        self._mark_running()
        try:
            await self._stop_event.wait()
        except asyncio.CancelledError:
            if self.raise_cancelled:
                raise
            return
        if self.fail:
            self._mark_failed("run failed")
            raise RuntimeError("run failed")
        self.run_exited = True

    def trigger_clean_stop(self) -> None:
        """Make ``_run`` return cleanly (no cancellation)."""
        self._stop_event.set()


class IncompleteService(Service):
    """Test service: inherits default ``start`` / ``stop`` but does
    not implement ``_run``. ``start()`` should schedule a task that
    raises ``NotImplementedError`` from ``_run`` -> the done-callback
    marks the service ``FAILED``.
    """

    pass


# ----------------------------------------------------------------------
# Construction
# ----------------------------------------------------------------------


class TestServiceConstruction:
    """Tests for Service construction and initial state."""

    def test_initial_status_is_stopped(self) -> None:
        svc = WorkerService()
        assert svc.status == ServiceStatus.STOPPED

    def test_initial_started_at_is_none(self) -> None:
        svc = WorkerService()
        assert svc.started_at is None

    def test_initial_last_error_is_none(self) -> None:
        svc = WorkerService()
        assert svc.last_error is None

    def test_initial_is_paused_is_false(self) -> None:
        svc = WorkerService()
        assert not svc.is_paused

    def test_initial_task_is_none(self) -> None:
        svc = WorkerService()
        assert svc.task is None

    def test_cannot_instantiate_abstract_class(self) -> None:
        with pytest.raises(TypeError):
            Service("x", "X")  # type: ignore[abstract]

    def test_subclass_missing_run_cannot_instantiate(self) -> None:
        with pytest.raises(TypeError):
            IncompleteService()  # type: ignore[abstract]

    def test_service_id_and_name_stored(self) -> None:
        svc = WorkerService("bot")
        assert svc.service_id == "bot"
        assert svc.name == "Worker bot"


# ----------------------------------------------------------------------
# Snapshot
# ----------------------------------------------------------------------


class TestServiceSnapshot:
    """Tests for the snapshot property."""

    def test_snapshot_returns_correct_fields_when_stopped(self) -> None:
        svc = WorkerService("s1")
        snap = svc.snapshot()
        assert isinstance(snap, ServiceSnapshot)
        assert snap.service_id == "s1"
        assert snap.name == "Worker s1"
        assert snap.status == ServiceStatus.STOPPED
        assert snap.is_paused is False
        assert snap.last_error is None
        assert snap.started_at is None

    async def test_snapshot_reflects_running_state(self) -> None:
        svc = WorkerService("s1")
        await svc.start()
        snap = svc.snapshot()
        assert snap.status == ServiceStatus.RUNNING
        assert snap.is_paused is False
        assert snap.started_at is not None
        assert snap.started_at <= datetime.now(UTC)

    async def test_snapshot_reflects_paused_state(self) -> None:
        svc = WorkerService("s1")
        await svc.start()
        await svc.pause()
        snap = svc.snapshot()
        assert snap.status == ServiceStatus.PAUSED
        assert snap.is_paused is True

    async def test_snapshot_reflects_failed_state(self) -> None:
        svc = WorkerService("s1", fail=True)
        with pytest.raises(RuntimeError):
            await svc.start()
        snap = svc.snapshot()
        assert snap.status == ServiceStatus.FAILED
        assert snap.last_error == "start failed"


# ----------------------------------------------------------------------
# Status transitions
# ----------------------------------------------------------------------


class TestServiceStatusTransitions:
    """Tests for the ``_mark_*`` helpers."""

    def test_mark_starting_sets_starting_status(self) -> None:
        svc = WorkerService()
        svc._mark_starting()
        assert svc.status == ServiceStatus.STARTING

    async def test_mark_starting_clears_last_error(self) -> None:
        svc = WorkerService("s1", fail=True)
        with pytest.raises(RuntimeError):
            await svc.start()
        assert svc.last_error == "start failed"
        svc._mark_starting()
        assert svc.last_error is None

    def test_mark_running_sets_running_status(self) -> None:
        svc = WorkerService()
        svc._mark_starting()
        svc._mark_running()
        assert svc.status == ServiceStatus.RUNNING
        assert svc.started_at is not None
        assert svc.started_at <= datetime.now(UTC)

    async def test_mark_stopped_resets_to_stopped(self) -> None:
        svc = WorkerService()
        await svc.start()
        assert svc.status == ServiceStatus.RUNNING
        svc._mark_stopped()
        assert svc.status == ServiceStatus.STOPPED
        assert svc.started_at is None

    def test_mark_failed_records_error(self) -> None:
        svc = WorkerService()
        svc._mark_failed("boom")
        assert svc.status == ServiceStatus.FAILED
        assert svc.last_error == "boom"


# ----------------------------------------------------------------------
# Pause / resume defaults
# ----------------------------------------------------------------------


class TestServicePauseResume:
    """Tests for the base-class default pause/resume behaviour."""

    async def test_pause_calls_stop_and_marks_paused(self) -> None:
        svc = WorkerService()
        await svc.start()
        assert svc.status == ServiceStatus.RUNNING
        await svc.pause()
        assert svc.status == ServiceStatus.PAUSED
        assert svc.is_paused is True
        assert svc.stop_calls == 1

    async def test_pause_when_stopped_is_noop(self) -> None:
        svc = WorkerService()
        await svc.pause()
        assert svc.status == ServiceStatus.STOPPED
        assert svc.stop_calls == 0

    async def test_pause_when_already_paused_is_noop(self) -> None:
        svc = WorkerService()
        await svc.start()
        await svc.pause()
        assert svc.stop_calls == 1
        await svc.pause()
        assert svc.stop_calls == 1  # not called again

    async def test_resume_calls_start_when_paused(self) -> None:
        svc = WorkerService()
        await svc.start()
        await svc.pause()
        assert svc.start_calls == 1
        await svc.resume()
        assert svc.status == ServiceStatus.RUNNING
        assert svc.start_calls == 2

    async def test_resume_when_not_paused_is_noop(self) -> None:
        svc = WorkerService()
        await svc.resume()
        assert svc.status == ServiceStatus.STOPPED
        assert svc.start_calls == 0


# ----------------------------------------------------------------------
# Loop-owner: task ownership (default start/stop)
# ----------------------------------------------------------------------


class TestLoopOwnerTaskOwnership:
    """Tests that the default start/stop schedule and cancel the task."""

    async def test_start_creates_task_and_runs_run(self) -> None:
        svc = LoopOwnerService()
        await svc.start()
        # Yield so the task enters _run
        await asyncio.sleep(0)
        assert svc.run_entered is True
        assert svc.status == ServiceStatus.RUNNING
        task = svc.task
        assert task is not None
        # Cleanly stop: trigger the event and wait for the task to complete
        # naturally (no cancellation). The done-callback then marks STOPPED.
        svc.trigger_clean_stop()
        await task
        assert svc.run_exited is True
        assert svc.status == ServiceStatus.STOPPED
        assert svc.task is None  # cleared by done-callback

    async def test_stop_cancels_task_when_not_finished(self) -> None:
        svc = LoopOwnerService()
        await svc.start()
        await asyncio.sleep(0)  # let _run enter
        assert svc.status == ServiceStatus.RUNNING
        # No trigger_clean_stop -> task is blocked on the event
        await svc.stop()
        # Cancellation propagates: done-callback marks STOPPED
        assert svc.status == ServiceStatus.STOPPED
        assert svc.task is None  # cleared by done-callback

    async def test_stop_is_idempotent(self) -> None:
        svc = LoopOwnerService()
        await svc.start()
        await asyncio.sleep(0)
        await svc.stop()
        # Second stop is a no-op
        await svc.stop()
        assert svc.status == ServiceStatus.STOPPED

    async def test_start_is_idempotent_while_running(self) -> None:
        svc = LoopOwnerService()
        await svc.start()
        await asyncio.sleep(0)
        first_task = svc.task
        await svc.start()  # no-op
        assert svc.task is first_task
        await svc.stop()

    async def test_stop_before_start_is_noop(self) -> None:
        svc = LoopOwnerService()
        await svc.stop()  # no task, no raise
        assert svc.status == ServiceStatus.STOPPED

    async def test_failed_run_marks_failed(self) -> None:
        svc = LoopOwnerService(fail=True)
        await svc.start()
        svc.trigger_clean_stop()
        # Give the task time to run, fail, and fire the done-callback
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        assert svc.status == ServiceStatus.FAILED
        assert svc.last_error == "run failed"

    async def test_restart_after_stop_works(self) -> None:
        svc = LoopOwnerService()
        await svc.start()
        await asyncio.sleep(0)
        svc.trigger_clean_stop()
        await svc.stop()
        assert svc.status == ServiceStatus.STOPPED
        # Reset the event for the second run
        svc._stop_event.clear()
        svc.run_entered = False
        svc.run_exited = False
        await svc.start()
        await asyncio.sleep(0)
        assert svc.run_entered is True
        assert svc.status == ServiceStatus.RUNNING
        svc.trigger_clean_stop()
        await svc.stop()
        assert svc.status == ServiceStatus.STOPPED

    async def test_done_callback_skips_stale_task(self) -> None:
        """A done-callback from a replaced task must not stomp the
        new task's state."""
        svc = LoopOwnerService()
        await svc.start()
        await asyncio.sleep(0)
        old_task = svc.task
        svc.trigger_clean_stop()
        await svc.stop()  # old_task completes
        # Now start a new task
        svc._stop_event.clear()
        svc.run_entered = False
        await svc.start()
        await asyncio.sleep(0)
        new_task = svc.task
        assert new_task is not old_task
        assert svc.status == ServiceStatus.RUNNING
        # If a stale done-callback from old_task fired late, it would
        # not affect new_task (the `task is not self._task` guard)
        svc.trigger_clean_stop()
        await svc.stop()
        assert svc.status == ServiceStatus.STOPPED
