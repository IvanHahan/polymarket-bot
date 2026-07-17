"""Unit tests for the Service base class."""

from __future__ import annotations

import asyncio

from weather_forecast.services import Service, ServiceStatus

# ----------------------------------------------------------------------
# Test doubles
# ----------------------------------------------------------------------


class NoOpService(Service):
    """Service that does nothing (for testing base class behaviour)."""

    def __init__(self, service_id: str = "test") -> None:
        super().__init__(service_id, "Test Service")
        self._is_running = False

    async def _run(self) -> None:
        self._is_running = True
        self._mark_running()
        try:
            await asyncio.sleep(3600)
        except asyncio.CancelledError:
            self._is_running = False
            raise


class ReturnsEarlyService(Service):
    """Service whose ``_run`` returns immediately (no long loop)."""

    def __init__(self, service_id: str = "early") -> None:
        super().__init__(service_id, "Returns Early")
        self.did_run = False

    async def _run(self) -> None:
        self.did_run = True
        self._mark_running()


class FailingService(Service):
    """Service whose ``_run`` raises immediately."""

    def __init__(self, service_id: str = "failing") -> None:
        super().__init__(service_id, "Failing")
        self.raised = False

    async def _run(self) -> None:
        self.raised = True
        raise RuntimeError("something went wrong")


# ---------------------------------------------------------------------------
# Constructor tests
# ---------------------------------------------------------------------------


class TestServiceConstructor:
    """Tests for Service.__init__."""

    def test_default_state(self) -> None:
        svc = NoOpService("svc1")
        assert svc.service_id == "svc1"
        assert svc.name == "Test Service"
        assert svc.status == ServiceStatus.STOPPED
        assert svc.last_error is None
        assert svc.started_at is None
        assert svc.operational_state is None
        assert svc.task is None
        assert not svc.is_paused

    def test_snapshot_matches_state(self) -> None:
        svc = NoOpService("svc2")
        snap = svc.snapshot()
        assert snap.service_id == "svc2"
        assert snap.status == ServiceStatus.STOPPED
        assert not snap.is_paused
        assert snap.last_error is None
        assert snap.started_at is None
        assert snap.operational_state is None

    def test_set_operational_state(self) -> None:
        svc = NoOpService("svc3")
        svc._set_operational_state("waiting_for_positions")
        assert svc.operational_state == "waiting_for_positions"
        assert svc.snapshot().operational_state == "waiting_for_positions"
        svc._set_operational_state(None)
        assert svc.operational_state is None


# ---------------------------------------------------------------------------
# Start / stop tests
# ---------------------------------------------------------------------------


class TestServiceStartStop:
    """Tests for start() and stop() with default asyncio-task behaviour."""

    async def test_start_creates_task(self) -> None:
        svc = NoOpService()
        assert svc.task is None
        await svc.start()
        assert svc.task is not None
        assert not svc.task.done()
        assert svc.status == ServiceStatus.STARTING
        svc.stop()
        await asyncio.sleep(0)

    async def test_task_transitions_to_running(self) -> None:
        svc = NoOpService()
        await svc.start()
        await asyncio.sleep(0)  # allow _run to call _mark_running
        assert svc.status == ServiceStatus.RUNNING
        await svc.stop()

    async def test_stop_cancels_task_and_marks_stopped(self) -> None:
        svc = NoOpService()
        await svc.start()
        await asyncio.sleep(0)
        assert svc.status == ServiceStatus.RUNNING
        await svc.stop()
        assert svc.status == ServiceStatus.STOPPED
        assert svc.task is None

    async def test_start_is_idempotent_when_already_running(self) -> None:
        svc = NoOpService()
        await svc.start()
        await asyncio.sleep(0)
        task_before = svc.task
        await svc.start()  # second start should be no-op
        assert svc.task is task_before
        await svc.stop()

    async def test_returns_early_service_goes_stopped(self) -> None:
        svc = ReturnsEarlyService()
        await svc.start()
        await asyncio.sleep(0)  # let the task complete
        assert svc.did_run
        # The task resolves immediately — by the time we yield control
        # it may already be done. The done-callback sets STOPPED.
        assert svc.status in (ServiceStatus.RUNNING, ServiceStatus.STOPPED)
        if svc.status == ServiceStatus.RUNNING:
            await asyncio.sleep(0)
        assert svc.status == ServiceStatus.STOPPED

    async def test_failing_service_goes_failed(self) -> None:
        svc = FailingService()
        await svc.start()
        await asyncio.sleep(0)  # let _run raise
        await asyncio.sleep(0)  # let the done-callback fire
        assert svc.raised
        assert svc.status == ServiceStatus.FAILED
        assert svc.last_error is not None

    async def test_stop_before_start_is_noop(self) -> None:
        """Stopping a service that was never started should leave it STOPPED."""
        svc = NoOpService()
        await svc.stop()
        assert svc.status == ServiceStatus.STOPPED
        assert svc.task is None


# ---------------------------------------------------------------------------
# Pause / resume tests
# ---------------------------------------------------------------------------


class TestServicePauseResume:
    """Tests for pause() and resume()."""

    async def test_pause_stops_service_and_marks_paused(self) -> None:
        svc = NoOpService()
        await svc.start()
        await asyncio.sleep(0)
        await svc.pause()
        assert svc.status == ServiceStatus.PAUSED
        assert svc.is_paused

    async def test_resume_starts_a_paused_service(self) -> None:
        svc = NoOpService()
        await svc.start()
        await asyncio.sleep(0)
        await svc.pause()
        await svc.resume()
        assert svc.status == ServiceStatus.STARTING
        assert not svc.is_paused
        await svc.stop()

    async def test_pause_on_stopped_service_is_noop(self) -> None:
        svc = NoOpService()
        await svc.pause()
        assert svc.status == ServiceStatus.STOPPED

    async def test_resume_on_non_paused_service_is_noop(self) -> None:
        svc = NoOpService()
        await svc.resume()
        assert svc.status == ServiceStatus.STOPPED


# ---------------------------------------------------------------------------
# Snapshot tests
# ---------------------------------------------------------------------------


class TestServiceSnapshot:
    """Tests for ServiceSnapshot correctness."""

    async def test_snapshot_after_start(self) -> None:
        svc = NoOpService()
        await svc.start()
        await asyncio.sleep(0)
        snap = svc.snapshot()
        assert snap.status == ServiceStatus.RUNNING
        assert snap.started_at is not None
        await svc.stop()

    async def test_snapshot_after_stop(self) -> None:
        svc = NoOpService()
        await svc.start()
        await asyncio.sleep(0)
        svc._set_operational_state("monitoring_positions")
        await svc.stop()
        snap = svc.snapshot()
        assert snap.status == ServiceStatus.STOPPED
        assert snap.started_at is None
        assert snap.operational_state is None

    async def test_snapshot_after_failure(self) -> None:
        svc = FailingService()
        await svc.start()
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        snap = svc.snapshot()
        assert snap.status == ServiceStatus.FAILED
        assert snap.last_error is not None
        assert snap.operational_state is None
