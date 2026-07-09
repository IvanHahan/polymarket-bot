"""Scheduler status handlers for the operator bot.

Navigation flow:

    main menu (/start)            ``Positions`` / ``Status``
        └── Status submenu        ``status:menu``   → ``Scheduler`` / back
              └── Scheduler view  ``status:scheduler``
                    ├── per-job   ``sched:pause|resume|run:<job_id>``
                    ├── refresh   ``status:scheduler``
                    └── back      ``status:menu``

All scheduler state is read from the in-process :class:`GlobalScheduler`
singleton, injected into the dispatcher workflow data by
:func:`weather_forecast.operator_bot.bot.build_dispatcher`. Pause /
resume are synchronous and instant; ``Run now`` triggers the job in a
worker thread (so a long pipeline run does not block the asyncio loop)
and the view is re-rendered once it completes.
"""

from __future__ import annotations

import asyncio

from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message
from loguru import logger

from weather_forecast.jobs import GlobalScheduler
from weather_forecast.operator_bot.callbacks import SchedulerJobCallback, StatusCallback
from weather_forecast.operator_bot.formatting import format_scheduler
from weather_forecast.operator_bot.keyboards import (
    main_menu_keyboard,
    scheduler_keyboard,
    status_menu_keyboard,
)

#: Short prompt shown when returning to the top-level menu via a button.
_MAIN_MENU_TEXT = (
    "*Weather Forecast Operator*\n\n"
    "Use the buttons below to list open positions or inspect scheduler "
    "status\\."
)

#: Short prompt shown on the Status submenu.
_STATUS_MENU_TEXT = "*Status*\n\nChoose a subsystem to inspect\\."


async def cmd_status(message: Message) -> None:
    """Reply to ``/status`` with the status submenu."""
    if message.from_user is None:
        return
    await message.answer(_STATUS_MENU_TEXT, reply_markup=status_menu_keyboard())


def build_scheduler_router() -> Router:
    """Return a fresh Router with the status + scheduler handlers."""
    r = Router(name="operator.scheduler")
    r.message.register(cmd_status, Command("status"))
    r.message.register(cmd_status, F.text == "📊 Status")
    r.callback_query.register(on_status_main, StatusCallback.filter(F.action == "main"))
    r.callback_query.register(on_status_menu, StatusCallback.filter(F.action == "menu"))
    r.callback_query.register(on_scheduler_view, StatusCallback.filter(F.action == "scheduler"))
    r.callback_query.register(on_pause_job, SchedulerJobCallback.filter(F.action == "pause"))
    r.callback_query.register(on_resume_job, SchedulerJobCallback.filter(F.action == "resume"))
    r.callback_query.register(on_run_job_now, SchedulerJobCallback.filter(F.action == "run"))
    return r


def _render_scheduler(scheduler: GlobalScheduler) -> tuple[str, InlineKeyboardMarkup]:
    """Build the (text, keyboard) pair for the scheduler status view."""
    jobs = scheduler.get_status()
    return format_scheduler(jobs), scheduler_keyboard(jobs)


async def _safe_edit(callback: CallbackQuery, text: str, keyboard: InlineKeyboardMarkup) -> None:
    """Edit the callback's message in place; fall back to a fresh message.

    ``edit_text`` can raise if the message is older than 48h, is an
    inaccessible message, or the new text is identical to the old one.
    In the "not modified" case we silently pass; in other failures
    we send a fresh message instead.
    """
    try:
        await callback.message.edit_text(text, reply_markup=keyboard)  # type: ignore[union-attr]
    except TelegramBadRequest as exc:
        if "message is not modified" not in exc.message:
            logger.warning("edit_text failed; sending fresh message")
            await callback.message.answer(text, reply_markup=keyboard)  # type: ignore[union-attr]
    except Exception:  # noqa: BLE001
        logger.warning("edit_text failed; sending fresh message")
        await callback.message.answer(text, reply_markup=keyboard)  # type: ignore[union-attr]


# ---------------------------------------------------------------------------
# Navigation
# ---------------------------------------------------------------------------


async def on_status_main(callback: CallbackQuery) -> None:
    """Return to the top-level menu (``status:main``).

    Sends a **new** message with the reply keyboard because
    :class:`ReplyKeyboardMarkup` cannot be attached to an edited
    inline message. The old inline message remains in the chat.
    """
    if callback.message is None:
        await callback.answer()
        return
    await callback.message.answer(_MAIN_MENU_TEXT, reply_markup=main_menu_keyboard())
    await callback.answer()


async def on_status_menu(callback: CallbackQuery) -> None:
    """Open the Status submenu (``status:menu``)."""
    if callback.message is None:
        await callback.answer()
        return
    await _safe_edit(callback, _STATUS_MENU_TEXT, status_menu_keyboard())
    await callback.answer()


async def on_scheduler_view(callback: CallbackQuery, scheduler: GlobalScheduler) -> None:
    """Open the scheduler status view (``status:scheduler`` / Refresh)."""
    if callback.message is None:
        await callback.answer()
        return
    try:
        text, keyboard = _render_scheduler(scheduler)
    except Exception:  # noqa: BLE001
        logger.exception("on_scheduler_view failed")
        await callback.answer("Operation failed: internal error", show_alert=True)
        return
    await _safe_edit(callback, text, keyboard)
    try:
        await callback.answer()
    except TelegramBadRequest:
        logger.debug("on_scheduler_view: callback query expired, skipping answer")


# ---------------------------------------------------------------------------
# Per-job actions
# ---------------------------------------------------------------------------


async def on_pause_job(
    callback: CallbackQuery, callback_data: SchedulerJobCallback, scheduler: GlobalScheduler
) -> None:
    """Pause a registered job (``sched:pause:<job_id>``)."""
    if callback.message is None:
        await callback.answer()
        return
    job_id = callback_data.job_id
    try:
        scheduler.pause_job(job_id)
    except Exception:  # noqa: BLE001
        logger.exception("pause_job failed for {}", job_id)
        await callback.answer("Pause failed", show_alert=True)
        return
    text, keyboard = _render_scheduler(scheduler)
    await _safe_edit(callback, text, keyboard)
    await callback.answer(f"⏸️ Paused {job_id}")


async def on_resume_job(
    callback: CallbackQuery, callback_data: SchedulerJobCallback, scheduler: GlobalScheduler
) -> None:
    """Resume a paused job (``sched:resume:<job_id>``)."""
    if callback.message is None:
        await callback.answer()
        return
    job_id = callback_data.job_id
    try:
        scheduler.resume_job(job_id)
    except Exception:  # noqa: BLE001
        logger.exception("resume_job failed for {}", job_id)
        await callback.answer("Resume failed", show_alert=True)
        return
    text, keyboard = _render_scheduler(scheduler)
    await _safe_edit(callback, text, keyboard)
    await callback.answer(f"▶️ Resumed {job_id}")


async def on_run_job_now(
    callback: CallbackQuery, callback_data: SchedulerJobCallback, scheduler: GlobalScheduler
) -> None:
    """Trigger a job immediately (``sched:run:<job_id>``).

    The job runs in a worker thread (``asyncio.to_thread``) so a long
    pipeline run does not block the bot's asyncio loop. The callback is
    answered immediately with a "running" toast; the view is re-rendered
    once the run finishes so the operator sees the updated last-run time.
    """
    if callback.message is None:
        await callback.answer()
        return
    job_id = callback_data.job_id
    await callback.answer(f"⏳ Running {job_id}…")
    try:
        await asyncio.to_thread(scheduler.run_job_now, job_id)
    except Exception:  # noqa: BLE001
        logger.exception("run_job_now failed for {}", job_id)
        await callback.answer("Run failed", show_alert=True)
        return
    text, keyboard = _render_scheduler(scheduler)
    await _safe_edit(callback, text, keyboard)
