"""Trading pipeline job for the global scheduler."""

from __future__ import annotations

import logging

from weather_forecast.jobs.job import Job, JobContext, JobResult, Schedule
from weather_forecast.pipeline import run_pipeline

logger = logging.getLogger(__name__)

DEFAULT_TRIGGER_TIMES = [
    (0, 15),
    (6, 15),
    (12, 15),
    (18, 15),
]


class TradingPipelineJob(Job):
    """Scheduled job that discovers opportunities and places orders.

    Wraps the full trading pipeline so it can be registered,
    paused, resumed, and inspected by the global scheduler.
    """

    def __init__(
        self,
        schedule: Schedule | None = None,
    ) -> None:
        """Initialize the trading pipeline job.

        Args:
            schedule: Optional custom schedule. Defaults to the
                6-hourly model-aligned windows.
        """
        if schedule is None:
            schedule = Schedule(trigger_times=DEFAULT_TRIGGER_TIMES)
        super().__init__(
            job_id="trading_pipeline",
            name="Trading Pipeline",
            schedule=schedule,
        )

    async def execute(self, context: JobContext) -> JobResult:
        """Run the trading pipeline and return a summary result.

        Args:
            context: Execution context.

        Returns:
            A result summarising pipeline success and counts.
        """
        logger.info("Running trading pipeline job")
        results = await run_pipeline()
        success = all(r.success for r in results) if results else True
        data = {
            "cities": len(results),
            "signals": sum(r.signals_found for r in results),
            "trades": sum(r.trades_placed for r in results),
        }
        return JobResult(success=success, data=data)
