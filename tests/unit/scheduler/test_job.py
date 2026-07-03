"""Unit tests for the Job base class."""

from __future__ import annotations

from datetime import UTC, datetime

from weather_forecast.scheduler.job import Job, JobContext, JobResult, JobStatus, Schedule


class ConcreteJob(Job):
    """Test job that returns a fixed result."""

    def __init__(self, result: JobResult, schedule: Schedule | None = None) -> None:
        if schedule is None:
            schedule = Schedule(trigger_times=[(0, 0)])
        super().__init__("test_job", "Test Job", schedule)
        self._result = result

    async def execute(self, context: JobContext) -> JobResult:
        return self._result


class TestJobStatus:
    """Tests for job lifecycle status."""

    def test_initial_status_is_idle(self) -> None:
        job = ConcreteJob(JobResult(success=True))
        assert job.status == JobStatus.IDLE

    def test_pause_and_resume(self) -> None:
        job = ConcreteJob(JobResult(success=True))
        assert not job.is_paused
        job.pause()
        assert job.is_paused
        job.resume()
        assert not job.is_paused


class TestJobRun:
    """Tests for job execution."""

    async def test_run_updates_last_run(self) -> None:
        job = ConcreteJob(JobResult(success=True))
        result = await job.run(JobContext())
        assert result.success
        assert job.last_run is not None
        assert job.last_run <= datetime.now(UTC)
        assert job.status == JobStatus.IDLE

    async def test_failed_run_sets_failed_status(self) -> None:
        job = ConcreteJob(JobResult(success=False, error="boom"))
        result = await job.run(JobContext())
        assert not result.success
        assert job.status == JobStatus.FAILED

    async def test_run_exception_becomes_failed_result(self) -> None:
        class BadJob(Job):
            def __init__(self) -> None:
                super().__init__("bad", "Bad", Schedule(trigger_times=[]))

            async def execute(self, context: JobContext) -> JobResult:
                raise RuntimeError("boom")

        job = BadJob()
        result = await job.run(JobContext())
        assert not result.success
        assert "boom" in (result.error or "")
        assert job.status == JobStatus.FAILED

    async def test_run_leaves_result_accessible(self) -> None:
        job = ConcreteJob(JobResult(success=True, data={"k": "v"}))
        await job.run(JobContext())
        assert job.last_result is not None
        assert job.last_result.data == {"k": "v"}
