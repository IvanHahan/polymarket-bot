"""Global scheduler for the weather forecast trading bot.

Manages a registry of domain :class:`Job` objects and uses APScheduler
as the underlying trigger engine. Provides in-memory pause/resume,
execution status snapshots, and module-level singleton accessors so
other parts of the process (e.g. the Telegram operator bot) can inspect
scheduler state without a database table.
"""

from __future__ import annotations

import contextlib
import logging
import signal
import sys
import threading
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, cast

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger

from weather_forecast.config import get_settings
from weather_forecast.scheduler.job import Job, JobContext, Schedule
from weather_forecast.scheduler.jobs.trading_pipeline import TradingPipelineJob

if TYPE_CHECKING:
    from collections.abc import Callable
    from datetime import datetime

logger = logging.getLogger(__name__)

_global_scheduler: GlobalScheduler | None = None
_scheduler_lock = threading.Lock()


def get_global_scheduler() -> GlobalScheduler:
    """Return the global scheduler singleton.

    Raises:
        RuntimeError: If the singleton has not been set.
    """
    if _global_scheduler is None:
        raise RuntimeError("Global scheduler not initialized")
    return _global_scheduler


def set_global_scheduler(scheduler: GlobalScheduler) -> None:
    """Set the global scheduler singleton."""
    global _global_scheduler
    with _scheduler_lock:
        _global_scheduler = scheduler


def reset_global_scheduler() -> None:
    """Reset the global scheduler singleton (useful in tests)."""
    global _global_scheduler
    with _scheduler_lock:
        _global_scheduler = None


@dataclass
class JobSnapshot:
    """Read-only snapshot of a job's scheduler state."""

    job_id: str
    name: str
    status: str
    is_paused: bool
    last_run: datetime | None
    next_run: datetime | None
    last_error: str | None
    schedule: list[tuple[int, int]]


class GlobalScheduler:
    """Global scheduler that manages scheduled jobs.

    Responsibilities:
        - Register/deregister domain jobs.
        - Map each job to APScheduler cron triggers.
        - Run jobs in a background thread pool.
        - Track execution status, last run, and next run in memory.
        - Support pause/resume and manual trigger.
    """

    def __init__(self, timezone: str = "UTC") -> None:
        """Initialize the scheduler.

        Args:
            timezone: Timezone for cron evaluation (default UTC).
        """
        self._timezone = timezone
        self._jobs: dict[str, Job] = {}
        self._apscheduler: BackgroundScheduler | None = None
        self._shutdown_event = threading.Event()
        self._trigger_ids: dict[str, list[str]] = {}

    def register(self, job: Job) -> None:
        """Register a job with the scheduler.

        Args:
            job: The job to register.

        Raises:
            ValueError: If a job with the same id is already registered.
        """
        if job.job_id in self._jobs:
            raise ValueError(f"Job {job.job_id} already registered")
        self._jobs[job.job_id] = job
        self._trigger_ids[job.job_id] = []

    def deregister(self, job_id: str) -> None:
        """Deregister a job.

        Args:
            job_id: The job id to deregister.
        """
        self._remove_triggers(job_id)
        self._jobs.pop(job_id, None)
        self._trigger_ids.pop(job_id, None)

    def start(self) -> None:
        """Start the background scheduler and install signal handlers."""
        if self._apscheduler is not None and self._apscheduler.running:
            logger.warning("GlobalScheduler already running")
            return

        self._apscheduler = BackgroundScheduler(timezone=self._timezone)
        self._install_signal_handlers()

        for job in self._jobs.values():
            if not job.is_paused:
                self._schedule_job(job)

        self._apscheduler.start()
        for job in self._jobs.values():
            self._update_next_run(job)
        logger.info("GlobalScheduler started with %d job(s)", len(self._jobs))

    def shutdown(self, wait: bool = True) -> None:
        """Shut down the scheduler gracefully.

        Args:
            wait: If True, waits for the currently executing job to finish.
        """
        self._shutdown_event.set()
        if self._apscheduler is not None:
            self._apscheduler.shutdown(wait=wait)
            self._apscheduler = None
        logger.info("GlobalScheduler shut down (wait=%s)", wait)

    def run_job_now(self, job_id: str) -> None:
        """Trigger a job immediately.

        Args:
            job_id: The job id to run.

        Raises:
            ValueError: If the job is not registered.
        """
        job = self._jobs.get(job_id)
        if job is None:
            raise ValueError(f"Job {job_id} not registered")
        self._create_runner(job)()

    def pause_job(self, job_id: str) -> None:
        """Pause a registered job.

        Args:
            job_id: The job id to pause.

        Raises:
            ValueError: If the job is not registered.
        """
        job = self._jobs.get(job_id)
        if job is None:
            raise ValueError(f"Job {job_id} not registered")
        job.pause()
        self._remove_triggers(job_id)
        job.set_next_run(None)
        logger.info("Job %s paused", job_id)

    def resume_job(self, job_id: str) -> None:
        """Resume a paused job.

        Args:
            job_id: The job id to resume.

        Raises:
            ValueError: If the job is not registered.
        """
        job = self._jobs.get(job_id)
        if job is None:
            raise ValueError(f"Job {job_id} not registered")
        job.resume()
        if self._apscheduler is not None and self._apscheduler.running:
            self._schedule_job(job)
        logger.info("Job %s resumed", job_id)

    def get_status(self) -> list[JobSnapshot]:
        """Return a snapshot of every registered job's scheduler state."""
        for job in self._jobs.values():
            self._update_next_run(job)
        return [
            JobSnapshot(
                job_id=j.job_id,
                name=j.name,
                status=j.status.value,
                is_paused=j.is_paused,
                last_run=j.last_run,
                next_run=j.next_run,
                last_error=(
                    j.last_result.error
                    if j.last_result is not None and not j.last_result.success
                    else None
                ),
                schedule=j.schedule.trigger_times,
            )
            for j in self._jobs.values()
        ]

    @property
    def is_running(self) -> bool:
        """Whether the scheduler is currently active."""
        return self._apscheduler is not None and self._apscheduler.running

    @property
    def next_run_time(self) -> datetime | None:
        """UTC datetime of the next scheduled run, or None if not running."""
        if self._apscheduler is None:
            return None
        jobs = self._apscheduler.get_jobs()
        if not jobs:
            return None
        times = [j.next_run_time for j in jobs if j.next_run_time is not None]
        if not times:
            return None
        return cast("datetime", min(times))

    def _schedule_job(self, job: Job) -> None:
        """Add APScheduler triggers for a job."""
        if self._apscheduler is None:
            return
        trigger_ids: list[str] = []
        for hour, minute in job.schedule.trigger_times:
            trigger_id = f"{job.job_id}_{hour:02d}{minute:02d}"
            trigger = CronTrigger(hour=hour, minute=minute)
            self._apscheduler.add_job(
                func=self._create_runner(job),
                trigger=trigger,
                id=trigger_id,
                replace_existing=True,
                max_instances=1,
            )
            trigger_ids.append(trigger_id)
        self._trigger_ids[job.job_id] = trigger_ids
        if self._apscheduler.running:
            self._update_next_run(job)

    def _remove_triggers(self, job_id: str) -> None:
        """Remove all APScheduler triggers for a job."""
        if self._apscheduler is None:
            return
        with contextlib.suppress(Exception):
            for trigger_id in self._trigger_ids.get(job_id, []):
                self._apscheduler.remove_job(trigger_id)
        self._trigger_ids[job_id] = []

    def _create_runner(self, job: Job) -> Callable[[], None]:
        """Return a callable that runs the job in an asyncio loop."""

        def runner() -> None:
            if self._shutdown_event.is_set() or job.is_paused:
                return
            logger.info("Triggering job %s", job.job_id)
            import asyncio

            asyncio.run(job.run(JobContext()))
            self._update_next_run(job)

        return runner

    def _update_next_run(self, job: Job) -> None:
        """Refresh the job's next_run from APScheduler."""
        if self._apscheduler is None:
            return
        next_times = []
        for trigger_id in self._trigger_ids.get(job.job_id, []):
            ap_job = self._apscheduler.get_job(trigger_id)
            if ap_job is not None and ap_job.next_run_time is not None:
                next_times.append(ap_job.next_run_time)
        job.set_next_run(min(next_times) if next_times else None)

    def _install_signal_handlers(self) -> None:
        """Install SIGTERM and SIGINT handlers for clean shutdown."""

        def _handler(signum: int, _frame: object) -> None:
            sig_name = signal.Signals(signum).name
            logger.info("Received %s — shutting down global scheduler", sig_name)
            self.shutdown(wait=True)
            sys.exit(0)

        signal.signal(signal.SIGTERM, _handler)
        signal.signal(signal.SIGINT, _handler)


def start_scheduler() -> GlobalScheduler:
    """Create, configure, and start the global scheduler from settings.

    Returns:
        A running GlobalScheduler instance with the trading pipeline registered.
    """
    settings = get_settings()
    schedule_cfg = settings.schedule
    trigger_times = [
        (h, schedule_cfg.pipeline_delay_minutes) for h in schedule_cfg.model_update_hours
    ]
    job = TradingPipelineJob(schedule=Schedule(trigger_times=trigger_times))
    scheduler = GlobalScheduler(timezone="UTC")
    scheduler.register(job)
    scheduler.start()
    set_global_scheduler(scheduler)
    return scheduler


def main() -> None:
    """Run the scheduler as a standalone process.

    Keeps the main thread alive until interrupted.
    """
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    scheduler = start_scheduler()
    try:
        while scheduler.is_running:
            next_run = scheduler.next_run_time
            if next_run:
                logger.info("Next scheduled run at %s UTC", next_run)
            time.sleep(300)
    except KeyboardInterrupt:
        logger.info("Keyboard interrupt received")
    finally:
        scheduler.shutdown(wait=True)
