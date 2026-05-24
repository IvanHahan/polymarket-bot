"""APScheduler integration for the weather forecast trading bot.

Configures a background scheduler that triggers the trading pipeline
at fixed intervals aligned with weather model update times.
"""

from __future__ import annotations

import logging
import signal
import sys
import threading
from typing import TYPE_CHECKING

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger

from weather_forecast.config import get_settings
from weather_forecast.pipeline import run_pipeline

if TYPE_CHECKING:
    from apscheduler.schedulers.base import BaseScheduler

logger = logging.getLogger(__name__)

# Default trigger times: 15 minutes after each model update window.
# Model updates occur at 00:00, 06:00, 12:00, 18:00 UTC.
DEFAULT_TRIGGER_TIMES = [
    (0, 15),   # 00:15 UTC
    (6, 15),   # 06:15 UTC
    (12, 15),  # 12:15 UTC
    (18, 15),  # 18:15 UTC
]


class SchedulerError(Exception):
    """Base exception for scheduler errors."""


class Scheduler:
    """Wraps APScheduler with project-specific configuration.

    Responsible for:
        - Scheduling pipeline runs at model-aligned cron intervals.
        - Running the pipeline in a background thread.
        - Graceful shutdown on SIGTERM / SIGINT.

    Example::

        scheduler = Scheduler()
        scheduler.start()
        # ... runs until interrupted ...
        scheduler.shutdown()
    """

    def __init__(
        self,
        *,
        trigger_times: list[tuple[int, int]] | None = None,
        timezone: str = "UTC",
        job_id: str = "weather_pipeline",
    ) -> None:
        """Initialise the scheduler.

        Args:
            trigger_times: List of (hour, minute) tuples defining when the
                pipeline should fire. Defaults to 15 min after each model update.
            timezone: Timezone for cron expression evaluation (default UTC).
            job_id: Unique identifier for the scheduled job.
        """
        self._trigger_times = trigger_times if trigger_times is not None else DEFAULT_TRIGGER_TIMES
        self._timezone = timezone
        self._job_id = job_id
        self._scheduler: BaseScheduler | None = None
        self._shutdown_event = threading.Event()

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def start(self) -> None:
        """Start the background scheduler and register signal handlers."""
        if self._scheduler is not None and self._scheduler.running:
            logger.warning("Scheduler already running")
            return

        self._scheduler = BackgroundScheduler(timezone=self._timezone)

        # Install signal handlers for graceful shutdown
        self._install_signal_handlers()

        # Register the pipeline job for each trigger time
        for hour, minute in self._trigger_times:
            trigger = CronTrigger(hour=hour, minute=minute)
            job = self._scheduler.add_job(
                func=self._run_pipeline_job,
                trigger=trigger,
                id=f"{self._job_id}_{hour:02d}{minute:02d}",
                replace_existing=True,
                max_instances=1,  # Prevent overlapping runs
            )
            logger.info(
                "Scheduled pipeline job at %02d:%02d %s (job_id=%s)",
                hour,
                minute,
                self._timezone,
                job.id,
            )

        self._scheduler.start()
        logger.info("Scheduler started with %d trigger(s)", len(self._trigger_times))

    def shutdown(self, wait: bool = True) -> None:
        """Shut down the scheduler gracefully.

        Args:
            wait: If True, waits for the currently executing job to finish.
        """
        self._shutdown_event.set()
        if self._scheduler is not None:
            self._scheduler.shutdown(wait=wait)
            logger.info("Scheduler shut down (wait=%s)", wait)
        self._scheduler = None

    def run_now(self) -> None:
        """Trigger the pipeline immediately (for manual testing)."""
        logger.info("Manual pipeline trigger requested")
        self._run_pipeline_job()

    # ------------------------------------------------------------------
    # Signal handlers
    # ------------------------------------------------------------------

    def _install_signal_handlers(self) -> None:
        """Install SIGTERM and SIGINT handlers for clean shutdown."""

        def _handler(signum: int, _frame) -> None:
            sig_name = signal.Signals(signum).name
            logger.info("Received %s — shutting down scheduler", sig_name)
            self.shutdown(wait=True)
            sys.exit(0)

        signal.signal(signal.SIGTERM, _handler)
        signal.signal(signal.SIGINT, _handler)

    # ------------------------------------------------------------------
    # Job wrapper
    # ------------------------------------------------------------------

    def _run_pipeline_job(self) -> None:
        """Execute the trading pipeline asynchronously in the thread pool."""
        if self._shutdown_event.is_set():
            logger.debug("Shutdown event set — skipping pipeline run")
            return

        logger.info("Triggering pipeline run")
        try:
            import asyncio

            asyncio.run(run_pipeline())
        except Exception:  # noqa: BLE001
            logger.exception("Pipeline run failed")

    # ------------------------------------------------------------------
    # Properties
    # ------------------------------------------------------------------

    @property
    def is_running(self) -> bool:
        """Whether the scheduler is currently active."""
        return self._scheduler is not None and self._scheduler.running

    @property
    def next_run_time(self) -> datetime | None:
        """UTC datetime of the next scheduled run, or None if not running."""
        if self._scheduler is None:
            return None
        jobs = self._scheduler.get_jobs()
        if not jobs:
            return None
        times = [j.next_run_time for j in jobs if j.next_run_time is not None]
        if not times:
            return None
        return min(times)


def start_scheduler() -> Scheduler:
    """Create, configure, and start a Scheduler from application settings.

    Reads trigger times from ``settings.schedule`` if available, otherwise
    uses the default 6-hourly schedule.

    Returns:
        A running Scheduler instance.
    """
    settings = get_settings()
    schedule_cfg = settings.schedule

    trigger_times = [
        (h, schedule_cfg.pipeline_delay_minutes)
        for h in schedule_cfg.model_update_hours
    ]

    scheduler = Scheduler(
        trigger_times=trigger_times,
        timezone="UTC",
    )
    scheduler.start()
    return scheduler


# ---------------------------------------------------------------------------
# CLI entry-point
# ---------------------------------------------------------------------------


def main() -> None:
    """Run the scheduler as a standalone process.

    Keeps the main thread alive until interrupted.
    """
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

    scheduler = start_scheduler()

    # Block the main thread so the process stays alive
    try:
        while scheduler.is_running:
            next_run = scheduler.next_run_time
            if next_run:
                logger.info("Next pipeline run scheduled for %s UTC", next_run)
            import time

            time.sleep(300)  # Log every 5 minutes
    except KeyboardInterrupt:
        logger.info("Keyboard interrupt received")
    finally:
        scheduler.shutdown(wait=True)


if __name__ == "__main__":
    main()
