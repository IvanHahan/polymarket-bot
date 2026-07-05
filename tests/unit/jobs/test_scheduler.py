"""Unit tests for GlobalScheduler."""

from __future__ import annotations

import os
from types import SimpleNamespace

os.environ["_WEATHER_BOT_SKIP_IMPORT_VALIDATION"] = "1"

import pytest

from weather_forecast.jobs.job import Job, JobContext, JobResult, JobStatus, Schedule
from weather_forecast.jobs.scheduler import (
    GlobalScheduler,
    SchedulerConfig,
    get_global_scheduler,
    reset_global_scheduler,
    set_global_scheduler,
    start_scheduler,
)


class DummyJob(Job):
    """Test job that returns a configurable result."""

    def __init__(self, job_id: str = "test", result: JobResult | None = None) -> None:
        super().__init__(job_id, f"Test {job_id}", Schedule(trigger_times=[(0, 0)]))
        self.result = result or JobResult(success=True)

    async def execute(self, context: JobContext) -> JobResult:
        return self.result


class TestGlobalSchedulerBasics:
    """Tests for registration and lifecycle."""

    def test_register_and_deregister(self) -> None:
        scheduler = GlobalScheduler(SchedulerConfig())
        job = DummyJob("j1")
        scheduler.register(job)
        assert "j1" in scheduler._jobs
        scheduler.deregister("j1")
        assert "j1" not in scheduler._jobs

    def test_register_duplicate_raises(self) -> None:
        scheduler = GlobalScheduler(SchedulerConfig())
        scheduler.register(DummyJob("j1"))
        with pytest.raises(ValueError):
            scheduler.register(DummyJob("j1"))

    async def test_start_shutdown_cycle(self) -> None:
        scheduler = GlobalScheduler(SchedulerConfig())
        scheduler.register(DummyJob("j1"))
        await scheduler.start()
        assert scheduler.is_running
        scheduler.shutdown(wait=False)
        assert not scheduler.is_running

    async def test_double_start_is_noop(self) -> None:
        scheduler = GlobalScheduler(SchedulerConfig())
        scheduler.register(DummyJob("j1"))
        await scheduler.start()
        first = scheduler._apscheduler
        await scheduler.start()
        assert scheduler._apscheduler is first
        scheduler.shutdown(wait=False)


class TestGlobalSchedulerPauseResume:
    """Tests for pause and resume."""

    async def test_pause_removes_triggers(self) -> None:
        scheduler = GlobalScheduler(SchedulerConfig())
        scheduler.register(DummyJob("j1"))
        await scheduler.start()
        assert scheduler._trigger_ids["j1"]
        scheduler.pause_job("j1")
        assert scheduler._jobs["j1"].is_paused
        assert not scheduler._trigger_ids["j1"]
        scheduler.shutdown(wait=False)

    async def test_resume_adds_triggers(self) -> None:
        scheduler = GlobalScheduler(SchedulerConfig())
        scheduler.register(DummyJob("j1"))
        await scheduler.start()
        scheduler.pause_job("j1")
        scheduler.resume_job("j1")
        assert not scheduler._jobs["j1"].is_paused
        assert scheduler._trigger_ids["j1"]
        scheduler.shutdown(wait=False)

    async def test_paused_job_not_scheduled_at_start(self) -> None:
        scheduler = GlobalScheduler(SchedulerConfig())
        job = DummyJob("j1")
        job.pause()
        scheduler.register(job)
        await scheduler.start()
        assert not scheduler._trigger_ids["j1"]
        scheduler.shutdown(wait=False)

    async def test_pause_sets_next_run_to_none(self) -> None:
        scheduler = GlobalScheduler(SchedulerConfig())
        scheduler.register(DummyJob("j1"))
        await scheduler.start()
        scheduler.pause_job("j1")
        assert scheduler._jobs["j1"].next_run is None
        scheduler.shutdown(wait=False)


class TestGlobalSchedulerRunNow:
    """Tests for manual job trigger."""

    def test_run_now_executes_job(self) -> None:
        scheduler = GlobalScheduler(SchedulerConfig())
        job = DummyJob("j1")
        scheduler.register(job)
        scheduler.run_job_now("j1")
        assert job.last_run is not None
        assert job.status == JobStatus.IDLE

    def test_run_now_marks_failure(self) -> None:
        scheduler = GlobalScheduler(SchedulerConfig())
        job = DummyJob("j1", result=JobResult(success=False, error="boom"))
        scheduler.register(job)
        scheduler.run_job_now("j1")
        assert job.status == JobStatus.FAILED

    def test_run_now_unknown_job_raises(self) -> None:
        scheduler = GlobalScheduler(SchedulerConfig())
        with pytest.raises(ValueError):
            scheduler.run_job_now("missing")


class TestGlobalSchedulerStatus:
    """Tests for status snapshots."""

    def test_get_status(self) -> None:
        scheduler = GlobalScheduler(SchedulerConfig())
        scheduler.register(DummyJob("j1"))
        snapshots = scheduler.get_status()
        assert len(snapshots) == 1
        assert snapshots[0].job_id == "j1"
        assert snapshots[0].status == "idle"
        assert snapshots[0].schedule == [(0, 0)]

    def test_status_after_failed_run(self) -> None:
        scheduler = GlobalScheduler(SchedulerConfig())
        job = DummyJob("j1", result=JobResult(success=False, error="boom"))
        scheduler.register(job)
        scheduler.run_job_now("j1")
        snapshots = scheduler.get_status()
        assert snapshots[0].status == "failed"
        assert snapshots[0].last_error == "boom"

    def test_status_reflects_paused(self) -> None:
        scheduler = GlobalScheduler(SchedulerConfig())
        scheduler.register(DummyJob("j1"))
        scheduler.pause_job("j1")
        snapshots = scheduler.get_status()
        assert snapshots[0].is_paused is True


class TestGlobalSchedulerSingleton:
    """Tests for the module-level singleton."""

    def test_get_before_set_raises(self) -> None:
        reset_global_scheduler()
        with pytest.raises(RuntimeError):
            get_global_scheduler()

    def test_set_and_get(self) -> None:
        scheduler = GlobalScheduler(SchedulerConfig())
        set_global_scheduler(scheduler)
        assert get_global_scheduler() is scheduler
        reset_global_scheduler()

    def test_reset(self) -> None:
        set_global_scheduler(GlobalScheduler(SchedulerConfig()))
        reset_global_scheduler()
        with pytest.raises(RuntimeError):
            get_global_scheduler()


class TestStartScheduler:
    """Tests for the start_scheduler factory."""

    async def test_reads_settings(self, monkeypatch) -> None:
        settings = SimpleNamespace(
            schedule=SimpleNamespace(
                frequency_hours=12,
                pipeline_delay_minutes=30,
            ),
        )
        monkeypatch.setattr(
            "weather_forecast.jobs.scheduler.get_settings",
            lambda: settings,
        )
        reset_global_scheduler()
        scheduler = start_scheduler()
        await scheduler.start()
        assert scheduler.is_running
        assert "weather_strategy" in scheduler._jobs
        job = scheduler._jobs["weather_strategy"]
        assert job.schedule.trigger_times == [(0, 30), (12, 30)]
        scheduler.shutdown(wait=False)
        reset_global_scheduler()

    def test_registers_both_jobs(self, monkeypatch) -> None:
        settings = SimpleNamespace(
            schedule=SimpleNamespace(
                frequency_hours=6,
                pipeline_delay_minutes=15,
            ),
        )
        monkeypatch.setattr(
            "weather_forecast.jobs.scheduler.get_settings",
            lambda: settings,
        )
        reset_global_scheduler()
        scheduler = start_scheduler()
        assert "weather_strategy" in scheduler._jobs
        assert "bias_recalculation" in scheduler._jobs
        bias_job = scheduler._jobs["bias_recalculation"]
        assert bias_job.schedule.trigger_times == [(3, 0)]
        scheduler.shutdown(wait=False)
        reset_global_scheduler()

    def test_sets_singleton(self, monkeypatch) -> None:
        settings = SimpleNamespace(
            schedule=SimpleNamespace(
                frequency_hours=1,
                pipeline_delay_minutes=0,
            ),
        )
        monkeypatch.setattr(
            "weather_forecast.jobs.scheduler.get_settings",
            lambda: settings,
        )
        reset_global_scheduler()
        scheduler = start_scheduler()
        assert get_global_scheduler() is scheduler
        scheduler.shutdown(wait=False)
        reset_global_scheduler()


class TestGlobalSchedulerNextRun:
    """Tests for next_run_time."""

    async def test_next_run_time_when_running(self) -> None:
        scheduler = GlobalScheduler(SchedulerConfig())
        scheduler.register(DummyJob("j1"))
        await scheduler.start()
        next_run = scheduler.next_run_time
        assert next_run is not None
        scheduler.shutdown(wait=False)

    def test_next_run_time_when_stopped(self) -> None:
        scheduler = GlobalScheduler(SchedulerConfig())
        assert scheduler.next_run_time is None

    async def test_next_run_time_no_jobs(self) -> None:
        scheduler = GlobalScheduler(SchedulerConfig())
        await scheduler.start()
        assert scheduler.next_run_time is None
        scheduler.shutdown(wait=False)
