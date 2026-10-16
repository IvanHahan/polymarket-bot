"""Global scheduler for the weather forecast trading bot.

Manages a registry of domain :class:`Job` objects and uses APScheduler
as the underlying trigger engine. Provides in-memory pause/resume,
execution status snapshots, and module-level singleton accessors so
other parts of the process (e.g. the Telegram operator bot) can inspect
scheduler state without a database table.
"""

from __future__ import annotations

import asyncio
import contextlib
import threading
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, cast

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

from weather_forecast.jobs.job import Job, JobContext, JobResult
from weather_forecast.services.service import Service

if TYPE_CHECKING:
    from collections.abc import Callable, Coroutine
    from datetime import datetime

from loguru import logger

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


class SchedulerConfig(BaseSettings):
    """Configuration for the global scheduler.

    Attributes:
        timezone: Timezone for cron evaluation (default UTC).
    """

    model_config = SettingsConfigDict(extra="ignore", env_prefix="SCHEDULER__")

    timezone: str = Field(default="UTC")


class GlobalScheduler(Service):
    """Global scheduler that manages scheduled jobs.

    Responsibilities:
        - Register/deregister domain jobs.
        - Map each job to APScheduler cron triggers.
        - Run jobs in a background thread pool.
        - Track execution status, last run, and next run in memory.
        - Support pause/resume and manual trigger.
    """

    def __init__(self, config: SchedulerConfig) -> None:
        """Initialize the scheduler.

        Args:
            config: Validated scheduler configuration.
        """
        super().__init__("scheduler", "Global Scheduler")
        self._timezone = config.timezone
        self._jobs: dict[str, Job] = {}
        self._apscheduler: BackgroundScheduler | None = None
        self._shutdown_event = threading.Event()
        self._trigger_ids: dict[str, list[str]] = {}
        # The process's main event loop, captured in start() — see
        # _run_job_coroutine for why job runs must be submitted to it
        # rather than each spinning up their own throwaway loop.
        self._loop: asyncio.AbstractEventLoop | None = None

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

    async def _run(self) -> None:
        """Not used — scheduler is thread-based, managed via start/stop overrides."""
        raise NotImplementedError("GlobalScheduler uses start/stop overrides")

    async def start(self) -> None:
        """Start the background scheduler and register cron triggers.

        Service lifecycle override — APScheduler is thread-based so there
        is no asyncio task to manage. Idempotent: no-op if the engine is
        already running.
        """
        if self._apscheduler is not None and self._apscheduler.running:
            logger.warning("GlobalScheduler already running")
            return
        self._mark_starting()
        self._loop = asyncio.get_running_loop()
        self._apscheduler = BackgroundScheduler(timezone=self._timezone)
        for job in self._jobs.values():
            if not job.is_paused:
                self._schedule_job(job)
        self._apscheduler.start()
        for job in self._jobs.values():
            self._update_next_run(job)
        self._mark_running()
        logger.info("GlobalScheduler started with {} job(s)", len(self._jobs))

    async def stop(self) -> None:
        """Stop the scheduler gracefully.

        Service lifecycle override — shuts down the APScheduler engine
        and marks the service stopped. Idempotent: no-op if already
        stopped.
        """
        if self._apscheduler is None:
            self._mark_stopped()
            return
        self._shutdown_event.set()
        self._apscheduler.shutdown(wait=True)
        self._apscheduler = None
        self._mark_stopped()
        logger.info("GlobalScheduler shut down")

    def shutdown(self, wait: bool = True) -> None:
        """Shut down the scheduler gracefully (sync, backward-compat).

        Prefer the async :meth:`stop` for lifecycle-managed shutdown.
        This method bypasses the Service status tracking.

        Args:
            wait: If True, waits for the currently executing job to finish.
        """
        self._shutdown_event.set()
        if self._apscheduler is not None:
            self._apscheduler.shutdown(wait=wait)
            self._apscheduler = None
        self._mark_stopped()
        logger.info("GlobalScheduler shut down (wait={})", wait)

    async def run_job_now(self, job_id: str) -> JobResult:
        """Trigger a job immediately on the current event loop.

        Args:
            job_id: The job id to run.

        Returns:
            The job result.

        Raises:
            ValueError: If the job is not registered.
        """
        job = self._jobs.get(job_id)
        if job is None:
            raise ValueError(f"Job {job_id} not registered")
        if self._shutdown_event.is_set() or job.is_paused:
            return JobResult(success=False, error="scheduler shutting down or job paused")
        logger.info("Triggering job {}", job.job_id)
        result = await job.run(JobContext())
        self._update_next_run(job)
        return result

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
        logger.info("Job {} paused", job_id)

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
        logger.info("Job {} resumed", job_id)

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
        """Return a callable that runs the job on the process's main loop."""

        def runner() -> None:
            if self._shutdown_event.is_set() or job.is_paused:
                return
            logger.info("Triggering job {}", job.job_id)
            self._run_job_coroutine(job.run(JobContext()))
            self._update_next_run(job)

        return runner

    def _run_job_coroutine(self, coro: Coroutine[Any, Any, JobResult]) -> None:
        """Run *coro* to completion, blocking the calling (worker) thread.

        APScheduler's ``BackgroundScheduler`` fires each job on its own
        thread-pool worker thread, which has no asyncio loop of its
        own. Job code awaits shared async resources — most notably the
        Redis client backing the event bus (``RedisEventBus.publish``)
        — that are bound to whichever loop first opened their
        connections: the process's single main loop, driven by
        ``asyncio.run(amain())`` in ``main.py``. Naively wrapping each
        run in its own ``asyncio.run(...)`` would execute the job on a
        brand-new, throwaway loop every time; the shared Redis client's
        connections belong to the main loop, so the very next Redis
        call inside the job raises ``RuntimeError: ... Future ...
        attached to a different loop`` (see AGENTS.md — this bit us in
        production). Submitting the coroutine to the main loop via
        ``run_coroutine_threadsafe`` keeps every awaited call inside
        the job on the loop its shared resources actually live on.

        Falls back to a private ``asyncio.run`` loop if the main loop
        hasn't been captured yet (``start()`` was never called) or has since
        stopped running.
        """
        loop = self._loop
        if loop is None or not loop.is_running():
            asyncio.run(coro)
            return
        future = asyncio.run_coroutine_threadsafe(coro, loop)
        future.result()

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


def start_scheduler() -> GlobalScheduler:
    """Create, configure, and register domain jobs.

    Registers:
      - :class:`WeatherStrategy` (schedule from ``weather_strategy.schedule``)
      - :class:`CityDiscoveryJob` (schedule from ``city_discovery.schedule``)

    Sets the module-level singleton. The scheduler is **not started**
    here — the Service lifecycle (via :meth:`ServiceRegistry.start_all`)
    handles starting.

    Returns:
        A configured GlobalScheduler instance (not yet running).
    """
    # Deferred imports: jobs.scheduler is imported by services.telegrambot
    # (via operator_bot.bot), and the strategies package transitively
    # imports config — pulling config in at module load would create a
    # cycle. The lookups run at start_scheduler() call time, by which
    # point the process is fully bootstrapped.
    from weather_forecast.city_registry import get_city_registry
    from weather_forecast.config import get_settings
    from weather_forecast.fetcher.open_meteo import OpenMeteoClient
    from weather_forecast.jobs.city_discovery import build_city_discovery_job
    from weather_forecast.strategies import WeatherStrategy

    settings = get_settings()
    registry = get_city_registry()
    open_meteo = OpenMeteoClient(settings.open_meteo)
    # Strategy knobs live on ``settings.weather_strategy`` (YAML section).
    # Always inject the process-wide CLOB config so dry-run / keys stay
    # consistent with TradingService, and require the bought side's asks
    # to fill the stake TradingService will actually spend.
    weather_config = settings.weather_strategy.model_copy(
        update={
            "clob": settings.clob,
            "min_fill_usdc": settings.trading.position_budget
            * settings.weather_strategy.fixed_position_ratio,
        }
    )
    weather_job = WeatherStrategy(
        registry=registry,
        open_meteo=open_meteo,
        config=weather_config,
        portfolio_cap=settings.trading.max_open_positions,
    )
    discovery_job = build_city_discovery_job(registry, settings)
    config = SchedulerConfig(timezone="UTC")
    scheduler = GlobalScheduler(config)
    scheduler.register(weather_job)
    scheduler.register(discovery_job)
    set_global_scheduler(scheduler)
    return scheduler
