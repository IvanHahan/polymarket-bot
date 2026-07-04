"""Jobs package — scheduled work for the trading bot.

Re-exports the public API: the :class:`GlobalScheduler`, the base
:class:`Job`, the built-in :class:`TradingPipelineJob`, the singleton
accessors, and the ``main`` entry point.
"""

from __future__ import annotations

from weather_forecast.jobs.job import Job, JobContext, JobResult, JobStatus, Schedule
from weather_forecast.jobs.scheduler import (
    GlobalScheduler,
    JobSnapshot,
    SchedulerConfig,
    get_global_scheduler,
    reset_global_scheduler,
    set_global_scheduler,
    start_scheduler,
)
from weather_forecast.jobs.trading_pipeline import TradingPipelineJob

__all__ = [
    "GlobalScheduler",
    "Job",
    "JobContext",
    "JobResult",
    "JobSnapshot",
    "JobStatus",
    "Schedule",
    "SchedulerConfig",
    "TradingPipelineJob",
    "get_global_scheduler",
    "reset_global_scheduler",
    "set_global_scheduler",
    "start_scheduler",
]
