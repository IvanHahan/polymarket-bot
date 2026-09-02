"""Jobs package — scheduled work for the trading bot.

Re-exports the public API: the :class:`GlobalScheduler`, the base
:class:`Job`, the singleton accessors, and the ``start_scheduler`` factory.
"""

from __future__ import annotations

from weather_forecast.jobs.job import Job, JobContext, JobResult, JobStatus, JobScheduleConfig, Schedule
from weather_forecast.jobs.scheduler import (
    GlobalScheduler,
    JobSnapshot,
    SchedulerConfig,
    get_global_scheduler,
    reset_global_scheduler,
    set_global_scheduler,
    start_scheduler,
)

__all__ = [
    "GlobalScheduler",
    "Job",
    "JobContext",
    "JobResult",
    "JobScheduleConfig",
    "JobSnapshot",
    "JobStatus",
    "Schedule",
    "SchedulerConfig",
    "get_global_scheduler",
    "reset_global_scheduler",
    "set_global_scheduler",
    "start_scheduler",
]
