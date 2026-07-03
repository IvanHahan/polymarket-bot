"""Global scheduler package.

Re-exports the public API: the :class:`GlobalScheduler`, the base
:class:`Job`, the built-in :class:`TradingPipelineJob`, the singleton
accessors, and the ``main`` entry point.
"""

from __future__ import annotations

from weather_forecast.scheduler.job import (
    Job,
    JobContext,
    JobResult,
    JobStatus,
    Schedule,
)
from weather_forecast.scheduler.jobs.trading_pipeline import TradingPipelineJob
from weather_forecast.scheduler.scheduler import (
    GlobalScheduler,
    JobSnapshot,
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
    "JobSnapshot",
    "JobStatus",
    "Schedule",
    "TradingPipelineJob",
    "get_global_scheduler",
    "reset_global_scheduler",
    "set_global_scheduler",
    "start_scheduler",
]
