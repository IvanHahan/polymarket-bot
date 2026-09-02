"""Job abstraction for the global scheduler.

Defines the base ``Job`` class, execution status, result, context,
and schedule configuration.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from loguru import logger
from pydantic import BaseModel, Field


class JobStatus(StrEnum):
    """Execution status of a scheduled job."""

    IDLE = "idle"
    RUNNING = "running"
    PAUSED = "paused"
    FAILED = "failed"
    COMPLETED = "completed"


@dataclass
class JobResult:
    """Result of a single job execution."""

    success: bool
    error: str | None = None
    data: dict[str, Any] | None = None


@dataclass
class JobContext:
    """Context passed to a job on execution."""

    run_id: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass
class Schedule:
    """Cron-like schedule for a job."""

    trigger_times: list[tuple[int, int]]


class JobScheduleConfig(BaseModel):
    """Recurring UTC schedule for a :class:`Job`.

    Trigger times are ``(hour, delay_minutes)`` pairs generated from
    ``start_hour`` stepping by ``frequency_hours`` until midnight.
    """

    frequency_hours: int = Field(ge=1, le=24, default=1)
    delay_minutes: int = Field(ge=0, le=59, default=0)
    start_hour: int = Field(ge=0, le=23, default=0)

    def to_schedule(self) -> Schedule:
        """Materialize APScheduler cron trigger times."""
        trigger_times = [
            (hour, self.delay_minutes)
            for hour in range(self.start_hour, 24, self.frequency_hours)
        ]
        return Schedule(trigger_times=trigger_times)


class Job(ABC):
    """Base class for scheduled jobs.

    A job encapsulates a unit of work that can be scheduled,
    paused, resumed, and inspected.
    """

    def __init__(self, job_id: str, name: str, schedule: Schedule) -> None:
        """Initialize a job.

        Args:
            job_id: Unique identifier.
            name: Human-readable name.
            schedule: Trigger times as (hour, minute) tuples.
        """
        self.job_id = job_id
        self.name = name
        self.schedule = schedule
        self._status = JobStatus.IDLE
        self._paused = False
        self._last_run: datetime | None = None
        self._last_result: JobResult | None = None
        self._next_run: datetime | None = None

    @property
    def status(self) -> JobStatus:
        """Current execution status."""
        return self._status

    @property
    def is_paused(self) -> bool:
        """Whether the job is paused."""
        return self._paused

    @property
    def last_run(self) -> datetime | None:
        """UTC datetime of the last execution, or None."""
        return self._last_run

    @property
    def last_result(self) -> JobResult | None:
        """Result of the last execution, or None."""
        return self._last_result

    @property
    def next_run(self) -> datetime | None:
        """Expected UTC datetime of the next run, or None."""
        return self._next_run

    def pause(self) -> None:
        """Pause the job. Future scheduled runs are skipped."""
        self._paused = True

    def resume(self) -> None:
        """Resume the job. Future scheduled runs are allowed."""
        self._paused = False

    def set_next_run(self, next_run: datetime | None) -> None:
        """Update the expected next run time."""
        self._next_run = next_run

    def _mark_running(self) -> None:
        self._status = JobStatus.RUNNING

    def _mark_done(self, result: JobResult) -> None:
        """Record completion and reset status."""
        self._last_run = datetime.now(UTC)
        self._last_result = result
        self._status = JobStatus.FAILED if not result.success else JobStatus.IDLE

    async def run(self, context: JobContext) -> JobResult:
        """Execute the job with status tracking and error handling.

        Args:
            context: Execution context.

        Returns:
            The job result.
        """
        self._mark_running()
        try:
            result = await self.execute(context)
        except Exception as exc:  # noqa: BLE001
            logger.exception("Job {} failed", self.job_id)
            result = JobResult(success=False, error=str(exc))
        finally:
            self._mark_done(result)
        return result

    @abstractmethod
    async def execute(self, context: JobContext) -> JobResult:
        """Execute the job. Must be implemented by subclasses."""
        ...
