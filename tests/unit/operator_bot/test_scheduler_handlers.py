"""Handler-level tests for the scheduler status handlers.

The handlers are tested by importing them and calling them directly with
MagicMock stand-ins for the Telegram types — the same approach used in
``test_bot.py`` for the positions / close handlers. The scheduler is a
MagicMock so we can assert which methods were called and stub
``get_status()`` to return job snapshots.
"""

from __future__ import annotations

import os
from datetime import UTC, datetime
from typing import Any
from unittest.mock import AsyncMock, MagicMock

os.environ["_WEATHER_BOT_SKIP_IMPORT_VALIDATION"] = "1"

from weather_forecast.jobs import GlobalScheduler, JobSnapshot  # noqa: E402
from weather_forecast.jobs.job import JobResult  # noqa: E402
from weather_forecast.operator_bot.callbacks import SchedulerJobCallback  # noqa: E402

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

#: Sentinel for "argument not passed" (so ``_make_callback(message=None)``
#: can be distinguished from ``_make_callback()``).
_UNSET = object()


def _make_message() -> Any:
    msg = MagicMock()
    msg.answer = AsyncMock()
    msg.edit_text = AsyncMock()
    return msg


def _make_callback(*, message: Any = _UNSET) -> Any:
    """Build a callback; pass ``message=None`` to set ``cb.message = None``.

    The default (``_UNSET``) means "create a fresh message"; an
    explicit ``message=None`` means "the callback has no message"
    (used by the short-circuit tests).
    """
    cb = MagicMock()
    if message is _UNSET:
        cb.message = _make_message()
    else:
        cb.message = message
    cb.from_user = MagicMock(id=111)
    cb.answer = AsyncMock()
    return cb


def _snapshot(
    *,
    job_id: str = "weather_strategy",
    name: str = "Trading Pipeline",
    is_paused: bool = False,
) -> JobSnapshot:
    """Build a JobSnapshot stand-in for handler tests."""
    return JobSnapshot(
        job_id=job_id,
        name=name,
        status="idle",
        is_paused=is_paused,
        last_run=datetime(2026, 7, 3, 12, 15, tzinfo=UTC),
        next_run=datetime(2026, 7, 3, 18, 15, tzinfo=UTC),
        last_error=None,
        schedule=[(0, 15)],
    )


def _make_scheduler(*, jobs: list[JobSnapshot] | None = None) -> Any:
    """A MagicMock scheduler whose get_status() returns the given jobs."""
    sched = MagicMock(spec=GlobalScheduler)
    sched.get_status.return_value = jobs if jobs is not None else [_snapshot()]
    sched.pause_job = MagicMock()
    sched.resume_job = MagicMock()
    sched.run_job_now = AsyncMock(return_value=JobResult(success=True))
    sched.is_running = True
    return sched


# ---------------------------------------------------------------------------
# Navigation
# ---------------------------------------------------------------------------


class TestStatusNavigation:
    """status:main / status:menu navigation re-renders the message in place."""

    async def test_status_menu_shows_submenu_keyboard(self) -> None:
        from weather_forecast.operator_bot.handlers.scheduler import on_status_menu

        callback = _make_callback()
        await on_status_menu(callback)
        callback.message.edit_text.assert_awaited_once()
        kwargs = callback.message.edit_text.await_args.kwargs
        assert "reply_markup" in kwargs
        callback.answer.assert_awaited_once()

    async def test_status_main_sends_new_message_with_reply_keyboard(self) -> None:
        from weather_forecast.operator_bot.handlers.scheduler import on_status_main

        callback = _make_callback()
        await on_status_main(callback)
        callback.message.answer.assert_awaited_once()
        kwargs = callback.message.answer.await_args.kwargs
        assert "reply_markup" in kwargs
        callback.answer.assert_awaited_once()

    async def test_status_menu_handles_no_message(self) -> None:
        from weather_forecast.operator_bot.handlers.scheduler import on_status_menu

        callback = _make_callback(message=None)
        await on_status_menu(callback)
        callback.answer.assert_awaited_once()

    async def test_status_menu_edit_falls_back_to_fresh_message(self) -> None:
        """If edit_text raises, the handler sends a fresh message."""
        from weather_forecast.operator_bot.handlers.scheduler import on_status_menu

        message = _make_message()
        message.edit_text = AsyncMock(side_effect=RuntimeError("edit failed"))
        callback = _make_callback(message=message)
        await on_status_menu(callback)
        message.answer.assert_awaited_once()


# ---------------------------------------------------------------------------
# Scheduler view
# ---------------------------------------------------------------------------


class TestSchedulerView:
    """status:scheduler renders the job list and reads get_status()."""

    async def test_renders_job_list(self) -> None:
        from weather_forecast.operator_bot.handlers.scheduler import on_scheduler_view

        scheduler = _make_scheduler(jobs=[_snapshot()])
        callback = _make_callback()
        await on_scheduler_view(callback, scheduler=scheduler)
        scheduler.get_status.assert_called_once()
        callback.message.edit_text.assert_awaited_once()
        args = callback.message.edit_text.await_args.args
        assert "Trading Pipeline" in args[0]
        callback.answer.assert_awaited_once()

    async def test_refresh_re_reads_status(self) -> None:
        """Refresh == re-invoking the scheduler view; get_status is called again."""
        from weather_forecast.operator_bot.handlers.scheduler import on_scheduler_view

        scheduler = _make_scheduler(jobs=[_snapshot()])
        callback = _make_callback()
        await on_scheduler_view(callback, scheduler=scheduler)
        await on_scheduler_view(callback, scheduler=scheduler)
        assert scheduler.get_status.call_count == 2

    async def test_get_status_failure_shows_alert(self) -> None:
        from weather_forecast.operator_bot.handlers.scheduler import on_scheduler_view

        scheduler = _make_scheduler()
        scheduler.get_status = MagicMock(side_effect=RuntimeError("boom"))
        callback = _make_callback()
        await on_scheduler_view(callback, scheduler=scheduler)
        callback.answer.assert_awaited_once()
        kwargs = callback.answer.await_args.kwargs
        assert kwargs.get("show_alert") is True
        # No edit happened.
        callback.message.edit_text.assert_not_called()

    async def test_no_message_short_circuits(self) -> None:
        from weather_forecast.operator_bot.handlers.scheduler import on_scheduler_view

        scheduler = _make_scheduler()
        callback = _make_callback(message=None)
        await on_scheduler_view(callback, scheduler=scheduler)
        callback.answer.assert_awaited_once()


# ---------------------------------------------------------------------------
# Pause / Resume
# ---------------------------------------------------------------------------


class TestPauseResume:
    """sched:pause / sched:resume call the scheduler and re-render."""

    async def test_pause_calls_pause_job_and_rerenders(self) -> None:
        from weather_forecast.operator_bot.handlers.scheduler import on_pause_job

        scheduler = _make_scheduler(jobs=[_snapshot(is_paused=False)])
        callback = _make_callback()
        callback_data = SchedulerJobCallback(action="pause", job_id="weather_strategy")
        await on_pause_job(callback, callback_data, scheduler=scheduler)
        scheduler.pause_job.assert_called_once_with("weather_strategy")
        callback.message.edit_text.assert_awaited_once()
        callback.answer.assert_awaited_once()
        # The toast mentions the job.
        assert "weather_strategy" in callback.answer.await_args.args[0]

    async def test_resume_calls_resume_job_and_rerenders(self) -> None:
        from weather_forecast.operator_bot.handlers.scheduler import on_resume_job

        scheduler = _make_scheduler(jobs=[_snapshot(is_paused=True)])
        callback = _make_callback()
        callback_data = SchedulerJobCallback(action="resume", job_id="weather_strategy")
        await on_resume_job(callback, callback_data, scheduler=scheduler)
        scheduler.resume_job.assert_called_once_with("weather_strategy")
        callback.message.edit_text.assert_awaited_once()
        callback.answer.assert_awaited_once()

    async def test_pause_failure_shows_alert(self) -> None:
        from weather_forecast.operator_bot.handlers.scheduler import on_pause_job

        scheduler = _make_scheduler()
        scheduler.pause_job = MagicMock(side_effect=ValueError("not registered"))
        callback = _make_callback()
        callback_data = SchedulerJobCallback(action="pause", job_id="ghost")
        await on_pause_job(callback, callback_data, scheduler=scheduler)
        callback.answer.assert_awaited_once()
        kwargs = callback.answer.await_args.kwargs
        assert kwargs.get("show_alert") is True
        callback.message.edit_text.assert_not_called()

    async def test_resume_failure_shows_alert(self) -> None:
        from weather_forecast.operator_bot.handlers.scheduler import on_resume_job

        scheduler = _make_scheduler()
        scheduler.resume_job = MagicMock(side_effect=ValueError("not registered"))
        callback = _make_callback()
        callback_data = SchedulerJobCallback(action="resume", job_id="ghost")
        await on_resume_job(callback, callback_data, scheduler=scheduler)
        kwargs = callback.answer.await_args.kwargs
        assert kwargs.get("show_alert") is True

    async def test_pause_no_message_short_circuits(self) -> None:
        from weather_forecast.operator_bot.handlers.scheduler import on_pause_job

        scheduler = _make_scheduler()
        callback = _make_callback(message=None)
        callback_data = SchedulerJobCallback(action="pause", job_id="weather_strategy")
        await on_pause_job(callback, callback_data, scheduler=scheduler)
        scheduler.pause_job.assert_not_called()


# ---------------------------------------------------------------------------
# Run now
# ---------------------------------------------------------------------------


class TestRunNow:
    """sched:run answers immediately, awaits run_job_now, then re-renders."""

    async def test_run_calls_run_job_now_and_rerenders(self) -> None:
        from weather_forecast.operator_bot.handlers.scheduler import on_run_job_now

        scheduler = _make_scheduler(jobs=[_snapshot()])
        callback = _make_callback()
        callback_data = SchedulerJobCallback(action="run", job_id="weather_strategy")
        await on_run_job_now(callback, callback_data, scheduler=scheduler)
        scheduler.run_job_now.assert_awaited_once_with("weather_strategy")
        callback.message.edit_text.assert_awaited_once()
        # Two answers: the immediate "running" toast and... actually only the
        # toast is answered; the re-render edits the message. Assert the toast.
        callback.answer.assert_awaited()
        toast = callback.answer.await_args.args[0]
        assert "weather_strategy" in toast

    async def test_run_failure_shows_alert(self) -> None:
        from weather_forecast.operator_bot.handlers.scheduler import on_run_job_now

        scheduler = _make_scheduler()
        scheduler.run_job_now = AsyncMock(side_effect=RuntimeError("boom"))
        callback = _make_callback()
        callback_data = SchedulerJobCallback(action="run", job_id="weather_strategy")
        await on_run_job_now(callback, callback_data, scheduler=scheduler)
        # The final answer is an alert (run failed).
        kwargs = callback.answer.await_args.kwargs
        assert kwargs.get("show_alert") is True

    async def test_run_no_message_short_circuits(self) -> None:
        from weather_forecast.operator_bot.handlers.scheduler import on_run_job_now

        scheduler = _make_scheduler()
        callback = _make_callback(message=None)
        callback_data = SchedulerJobCallback(action="run", job_id="weather_strategy")
        await on_run_job_now(callback, callback_data, scheduler=scheduler)
        scheduler.run_job_now.assert_not_awaited()
