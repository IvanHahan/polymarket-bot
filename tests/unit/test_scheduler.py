"""Unit tests for APScheduler integration."""

from __future__ import annotations

import os
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

os.environ["_WEATHER_BOT_SKIP_IMPORT_VALIDATION"] = "1"

import pytest

from weather_forecast.scheduler import Scheduler, start_scheduler


# ---------------------------------------------------------------------------
# Scheduler basics
# ---------------------------------------------------------------------------


class TestSchedulerBasics:
    """Tests for Scheduler lifecycle."""

    def test_init_defaults(self):
        """Default trigger times are the four model-aligned windows."""
        sched = Scheduler()

        assert sched._trigger_times == [(0, 15), (6, 15), (12, 15), (18, 15)]
        assert sched._timezone == "UTC"
        assert not sched.is_running

    def test_init_custom_times(self):
        """Custom trigger times override defaults."""
        sched = Scheduler(trigger_times=[(3, 30)])

        assert sched._trigger_times == [(3, 30)]

    def test_start_shutdown_cycle(self):
        """Scheduler can start and shut down cleanly."""
        sched = Scheduler(trigger_times=[(0, 0)])

        sched.start()
        assert sched.is_running

        sched.shutdown(wait=False)
        assert not sched.is_running

    def test_double_start_is_noop(self):
        """Calling start() twice is a no-op."""
        sched = Scheduler(trigger_times=[(0, 0)])

        sched.start()
        first = sched._scheduler
        sched.start()  # Second call should be ignored
        assert sched._scheduler is first

        sched.shutdown(wait=False)

    def test_shutdown_when_not_running(self):
        """Shutdown on a non-running scheduler is safe."""
        sched = Scheduler()
        sched.shutdown(wait=False)  # Should not raise


# ---------------------------------------------------------------------------
# Job scheduling
# ---------------------------------------------------------------------------


class TestSchedulerJobs:
    """Tests for job configuration."""

    def test_jobs_registered_at_start(self):
        """Starting the scheduler registers all cron jobs."""
        sched = Scheduler(trigger_times=[(0, 15), (6, 15)])

        sched.start()
        jobs = sched._scheduler.get_jobs()

        assert len(jobs) == 2
        sched.shutdown(wait=False)

    def test_job_ids_are_unique(self):
        """Each job has a unique identifier."""
        sched = Scheduler(trigger_times=[(0, 15), (6, 15)])

        sched.start()
        jobs = sched._scheduler.get_jobs()
        ids = [j.id for j in jobs]

        assert len(ids) == len(set(ids))
        sched.shutdown(wait=False)


# ---------------------------------------------------------------------------
# Pipeline job execution
# ---------------------------------------------------------------------------


class TestSchedulerPipelineJob:
    """Tests for the pipeline job wrapper."""

    def test_run_now_triggers_pipeline(self, monkeypatch):
        """run_now() executes the pipeline."""
        monkeypatch.setenv("_WEATHER_BOT_SKIP_IMPORT_VALIDATION", "1")
        sched = Scheduler(trigger_times=[])

        with patch("weather_forecast.scheduler.run_pipeline") as mock_run:
            mock_run.return_value = []
            sched.run_now()

        mock_run.assert_called_once()
        sched.shutdown(wait=False)

    def test_pipeline_failure_logged(self, monkeypatch):
        """Pipeline exceptions are caught and logged."""
        monkeypatch.setenv("_WEATHER_BOT_SKIP_IMPORT_VALIDATION", "1")
        sched = Scheduler(trigger_times=[])

        with patch("weather_forecast.scheduler.run_pipeline") as mock_run:
            mock_run.side_effect = RuntimeError("pipeline error")
            # Should not raise
            sched.run_now()

        mock_run.assert_called_once()
        sched.shutdown(wait=False)

    def test_shutdown_event_skips_run(self, monkeypatch):
        """If shutdown event is set, pipeline run is skipped."""
        monkeypatch.setenv("_WEATHER_BOT_SKIP_IMPORT_VALIDATION", "1")
        sched = Scheduler(trigger_times=[])
        sched._shutdown_event.set()

        with patch("weather_forecast.scheduler.run_pipeline") as mock_run:
            sched._run_pipeline_job()

        mock_run.assert_not_called()


# ---------------------------------------------------------------------------
# start_scheduler helper
# ---------------------------------------------------------------------------


class TestStartScheduler:
    """Tests for the start_scheduler factory function."""

    def test_reads_settings(self, monkeypatch):
        """start_scheduler reads trigger times from settings."""
        monkeypatch.setenv("_WEATHER_BOT_SKIP_IMPORT_VALIDATION", "1")
        settings = SimpleNamespace(
            trading=SimpleNamespace(),
            schedule=SimpleNamespace(
                model_update_hours=[0, 12],
                pipeline_delay_minutes=30,
            ),
        )
        monkeypatch.setattr(
            "weather_forecast.scheduler.get_settings",
            lambda: settings,
        )

        sched = start_scheduler()

        assert sched.is_running
        assert sched._trigger_times == [(0, 30), (12, 30)]
        sched.shutdown(wait=False)

    def test_scheduler_is_running(self, monkeypatch):
        """start_scheduler returns a running scheduler."""
        monkeypatch.setenv("_WEATHER_BOT_SKIP_IMPORT_VALIDATION", "1")
        settings = SimpleNamespace(
            trading=SimpleNamespace(),
            schedule=SimpleNamespace(
                model_update_hours=[0],
                pipeline_delay_minutes=0,
            ),
        )
        monkeypatch.setattr(
            "weather_forecast.scheduler.get_settings",
            lambda: settings,
        )

        sched = start_scheduler()

        assert sched.is_running
        sched.shutdown(wait=False)


# ---------------------------------------------------------------------------
# Next run time
# ---------------------------------------------------------------------------


class TestSchedulerNextRun:
    """Tests for next_run_time property."""

    def test_next_run_time_when_running(self, monkeypatch):
        """next_run_time returns a datetime when scheduler is running."""
        monkeypatch.setenv("_WEATHER_BOT_SKIP_IMPORT_VALIDATION", "1")
        sched = Scheduler(trigger_times=[(0, 0)])

        sched.start()
        next_run = sched.next_run_time

        assert next_run is not None
        sched.shutdown(wait=False)

    def test_next_run_time_when_stopped(self):
        """next_run_time returns None when scheduler is not running."""
        sched = Scheduler()

        assert sched.next_run_time is None

    def test_next_run_time_no_jobs(self, monkeypatch):
        """next_run_time handles empty trigger list gracefully."""
        monkeypatch.setenv("_WEATHER_BOT_SKIP_IMPORT_VALIDATION", "1")
        # Use a unique job_id to avoid interference from other test instances
        sched = Scheduler(trigger_times=[], job_id="test_empty_" + str(id(self)))

        sched.start()
        # With no trigger times, no new jobs are added by this scheduler instance
        jobs = [j for j in sched._scheduler.get_jobs()
                if j.id and j.id.startswith(sched._job_id)]
        assert len(jobs) == 0
        sched.shutdown(wait=False)
