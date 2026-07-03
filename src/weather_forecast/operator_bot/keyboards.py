"""Inline keyboard builders for the operator Telegram bot.

Telegram inline keyboards are 2D arrays of buttons; each button has a
text label and a ``callback_data`` payload (a packed string from a
:mod:`weather_forecast.operator_bot.callbacks` factory). The keyboards
here are kept in one place so the layout is easy to tweak and the
``callback_data`` size stays under Telegram's 64-byte limit.

Layout policy (matches the menu flow in the plan):
    - Main menu: one button (Positions).
    - Positions list: one row per position ("Close #N"), then a
      bottom row with "Close all", "Close profitable", "Refresh".
    - Confirmation: two buttons ("Yes, do it" / "Cancel").
"""

from __future__ import annotations

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from weather_forecast.operator.models import PositionView
from weather_forecast.operator_bot.callbacks import (
    ConfirmCallback,
    PositionsCallback,
    SchedulerJobCallback,
    StatusCallback,
)
from weather_forecast.scheduler import JobSnapshot


def main_menu_keyboard() -> InlineKeyboardMarkup:
    """Top-level menu: "Positions" and "Status" buttons.

    Returns:
        An :class:`InlineKeyboardMarkup` with two stacked buttons: one
        that fires the "list positions" action and one that opens the
        Status submenu.
    """
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="📋 Positions",
                    callback_data=PositionsCallback(action="list").pack(),
                )
            ],
            [
                InlineKeyboardButton(
                    text="📊 Status",
                    callback_data=StatusCallback(action="menu").pack(),
                )
            ],
        ]
    )


def positions_keyboard(positions: list[PositionView]) -> InlineKeyboardMarkup:
    """Build the per-position close keyboard.

    Layout:
        - one row per position (button: "Close #N <short label>")
        - one row: "🔁 Refresh"  (re-runs the listing)
        - one row: "❌ Close all", "💰 Close profitable"

    Args:
        positions: The positions to render buttons for. The order
            matches the message (most-recent first).

    Returns:
        An :class:`InlineKeyboardMarkup` ready to attach to the
        positions list message.
    """
    rows: list[list[InlineKeyboardButton]] = []

    # Per-position close button. The id is the integer position row id.
    for p in positions:
        # Shorten the label to keep the button readable.
        if p.market_question:
            label = p.market_question.split("?")[0][:24]
            button_text = f"Close #{p.id} {label}"
        else:
            button_text = f"Close #{p.id} {p.condition_id[:8]}"
        # Telegram caps button text at 64 visible chars; trim if needed.
        if len(button_text) > 64:
            button_text = button_text[:61] + "..."
        rows.append(
            [
                InlineKeyboardButton(
                    text=button_text,
                    callback_data=PositionsCallback(action="close", id=p.id).pack(),
                )
            ]
        )

    # Refresh button.
    rows.append(
        [
            InlineKeyboardButton(
                text="🔁 Refresh",
                callback_data=PositionsCallback(action="list").pack(),
            )
        ]
    )
    # Batch actions row.
    rows.append(
        [
            InlineKeyboardButton(
                text="❌ Close all",
                callback_data=PositionsCallback(action="close_all").pack(),
            ),
            InlineKeyboardButton(
                text="💰 Close profitable",
                callback_data=PositionsCallback(action="close_profitable").pack(),
            ),
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def status_menu_keyboard() -> InlineKeyboardMarkup:
    """Status submenu: "Scheduler" + back to the main menu."""
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="🤖 Scheduler",
                    callback_data=StatusCallback(action="scheduler").pack(),
                )
            ],
            [
                InlineKeyboardButton(
                    text="↩️ Main menu",
                    callback_data=StatusCallback(action="main").pack(),
                )
            ],
        ]
    )


def scheduler_keyboard(jobs: list[JobSnapshot]) -> InlineKeyboardMarkup:
    """Build the scheduler status keyboard.

    Layout:
        - one row per job: ``[Pause|Resume] [Run now]``
        - one row: "🔁 Refresh"  (re-renders the view)
        - one row: "↩️ Status menu"  (back to the Status submenu)

    A paused job shows a "Resume" button; an active job shows "Pause".
    ``Run now`` triggers the job immediately regardless of state.

    Args:
        jobs: Scheduler snapshots (from ``GlobalScheduler.get_status()``).

    Returns:
        An :class:`InlineKeyboardMarkup` ready to attach to the
        scheduler status message.
    """
    rows: list[list[InlineKeyboardButton]] = []
    for j in jobs:
        if j.is_paused:
            toggle = InlineKeyboardButton(
                text="▶️ Resume",
                callback_data=SchedulerJobCallback(action="resume", job_id=j.job_id).pack(),
            )
        else:
            toggle = InlineKeyboardButton(
                text="⏸️ Pause",
                callback_data=SchedulerJobCallback(action="pause", job_id=j.job_id).pack(),
            )
        run_now = InlineKeyboardButton(
            text="⚡ Run now",
            callback_data=SchedulerJobCallback(action="run", job_id=j.job_id).pack(),
        )
        rows.append([toggle, run_now])

    rows.append(
        [
            InlineKeyboardButton(
                text="🔁 Refresh",
                callback_data=StatusCallback(action="scheduler").pack(),
            )
        ]
    )
    rows.append(
        [
            InlineKeyboardButton(
                text="↩️ Status menu",
                callback_data=StatusCallback(action="menu").pack(),
            )
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def confirm_keyboard(action: str) -> InlineKeyboardMarkup:
    """Confirmation keyboard for destructive batch actions.

    Args:
        action: One of ``"close_all"`` or ``"close_profitable"`` —
            used in the ``ConfirmCallback.action`` field so the
            handler knows which batch to run.

    Returns:
        A two-button :class:`InlineKeyboardMarkup` (Yes / Cancel).
    """
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="✅ Yes, do it",
                    callback_data=ConfirmCallback(action=action, yes=True).pack(),
                ),
                InlineKeyboardButton(
                    text="↩️ Cancel",
                    callback_data=ConfirmCallback(action="noop", yes=False).pack(),
                ),
            ]
        ]
    )


__all__ = [
    "confirm_keyboard",
    "main_menu_keyboard",
    "positions_keyboard",
    "scheduler_keyboard",
    "status_menu_keyboard",
]
