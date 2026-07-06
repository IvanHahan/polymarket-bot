"""Inline keyboard builders for the operator Telegram bot.

Telegram inline keyboards are 2D arrays of buttons; each button has a
text label and a ``callback_data`` payload (a packed string from a
:mod:`weather_forecast.operator_bot.callbacks` factory). The keyboards
here are kept in one place so the layout is easy to tweak and the
``callback_data`` size stays under Telegram's 64-byte limit.

Layout policy (matches the menu flow in the plan):
    - Main menu: three stacked buttons — Positions, Statistics, Status.
    - Positions list: one row per position ("Close #N"), then a
      "Refresh" row, then a bottom row with "Close all" and "Close
      profitable". The batch row is conditional: "Close all" only
      appears when at least one position is open, and "Close
      profitable" only appears when at least one position meets the
      profitability threshold. If neither batch button qualifies the
      row is omitted entirely.
    - Statistics: Refresh + back to the main menu.
    - Confirmation: two buttons ("Yes, do it" / "Cancel").
"""

from __future__ import annotations

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from weather_forecast.jobs import JobSnapshot
from weather_forecast.operator.models import PositionView
from weather_forecast.operator_bot.callbacks import (
    ConfirmCallback,
    PositionsCallback,
    SchedulerJobCallback,
    StatisticsCallback,
    StatusCallback,
)
from weather_forecast.services.service import ServiceSnapshot


def main_menu_keyboard() -> InlineKeyboardMarkup:
    """Top-level menu: "Positions", "Statistics", and "Status" buttons.

    Returns:
        An :class:`InlineKeyboardMarkup` with three stacked buttons: one
        that fires the "list positions" action, one that opens the
        Statistics view, and one that opens the Status submenu.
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
                    text="📈 Statistics",
                    callback_data=StatisticsCallback(action="view").pack(),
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


def positions_keyboard(
    positions: list[PositionView],
    *,
    profitable_threshold: float,
) -> InlineKeyboardMarkup:
    """Build the per-position close keyboard.

    Layout:
        - one row per position (button: "Close #N <short label>")
        - one row: "🔁 Refresh"  (re-runs the listing)
        - one row with the qualified batch buttons: "❌ Close all"
          and/or "💰 Close profitable". Each button is shown only
          when its precondition holds — "Close all" requires at
          least one open position, and "Close profitable" requires
          at least one position to be profitable per
          :meth:`PositionView.is_profitable` with
          ``profitable_threshold``. If neither qualifies the row is
          omitted (Refresh becomes the last row).

    Args:
        positions: The positions to render buttons for. The order
            matches the message (most-recent first).
        profitable_threshold: Minimum price improvement required to
            count a position as profitable. Should match
            ``OperatorService.price_target_delta`` so the visible
            "close profitable" affordance agrees with the action it
            triggers.

    Returns:
        An :class:`InlineKeyboardMarkup` ready to attach to the
        positions list message.
    """
    rows: list[list[InlineKeyboardButton]] = []

    # Per-position close button. The id is the integer position row id.
    # T-059: ``market_question`` is no longer on the position (it lived
    # on the join with ``markets``). We use the first leg's
    # ``condition_id`` prefix as the label.
    for p in positions:
        first_leg_cond = p.legs[0].condition_id if p.legs else ""
        button_text = f"Close #{p.id} {first_leg_cond[:8]}"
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
    # Batch actions row — buttons are conditional on data.
    batch_buttons: list[InlineKeyboardButton] = []
    if positions:
        batch_buttons.append(
            InlineKeyboardButton(
                text="❌ Close all",
                callback_data=PositionsCallback(action="close_all").pack(),
            )
        )
    if any(
        any(p.is_leg_profitable(leg, profitable_threshold) for leg in p.open_legs)
        for p in positions
    ):
        batch_buttons.append(
            InlineKeyboardButton(
                text="💰 Close profitable",
                callback_data=PositionsCallback(action="close_profitable").pack(),
            )
        )
    if batch_buttons:
        rows.append(batch_buttons)
    return InlineKeyboardMarkup(inline_keyboard=rows)


def status_menu_keyboard() -> InlineKeyboardMarkup:
    """Status submenu: "Jobs" + "Services" + back to the main menu.

    The two stacked buttons each open a read-only status view:

    - "Jobs" — registered :class:`Job` snapshots from the
      :class:`GlobalScheduler` (one per cron schedule, with
      pause/resume/run-now controls).
    - "Services" — registered :class:`Service` snapshots from the
      :class:`ServiceRegistry` (one per long-lived service the
      process owns: trading, bot, monitor, watcher, etc.).

    Returns:
        An :class:`InlineKeyboardMarkup` with three stacked rows.
    """
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="🤖 Jobs",
                    callback_data=StatusCallback(action="scheduler").pack(),
                )
            ],
            [
                InlineKeyboardButton(
                    text="🛎 Services",
                    callback_data=StatusCallback(action="services").pack(),
                )
            ],
            [
                InlineKeyboardButton(
                    text="🎧 Listeners",
                    callback_data=StatusCallback(action="listeners").pack(),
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


def services_keyboard(services: list[ServiceSnapshot]) -> InlineKeyboardMarkup:
    """Build the services status keyboard.

    The services view is **read-only** — there are no per-service
    pause/resume/run controls (services are managed by the lifecycle
    supervisor, not the operator). The keyboard therefore carries only
    navigation:

    - one row: "🔁 Refresh"  (re-renders the view)
    - one row: "↩️ Status menu"  (back to the Status submenu)

    Args:
        services: Service snapshots (from
            ``ServiceRegistry.get_status()``). The snapshots are
            accepted (rather than ignored) for symmetry with
            :func:`scheduler_keyboard` — the caller can pass an empty
            list and the navigation rows still render.

    Returns:
        An :class:`InlineKeyboardMarkup` with two rows.
    """
    del services  # read-only view; the parameter is for API symmetry
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="🔁 Refresh",
                    callback_data=StatusCallback(action="services").pack(),
                )
            ],
            [
                InlineKeyboardButton(
                    text="↩️ Status menu",
                    callback_data=StatusCallback(action="menu").pack(),
                )
            ],
        ]
    )


def listeners_keyboard() -> InlineKeyboardMarkup:
    """Build the listeners status keyboard.

    The listeners view is **read-only** — it shows which services are
    subscribed to which event-bus events and when the last event was
    received. The keyboard carries only navigation:

    - one row: "🔁 Refresh"
    - one row: "↩️ Status menu"

    Returns:
        An :class:`InlineKeyboardMarkup` with two rows.
    """
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="🔁 Refresh",
                    callback_data=StatusCallback(action="listeners").pack(),
                )
            ],
            [
                InlineKeyboardButton(
                    text="↩️ Status menu",
                    callback_data=StatusCallback(action="menu").pack(),
                )
            ],
        ]
    )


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


def statistics_keyboard() -> InlineKeyboardMarkup:
    """Build the Statistics view keyboard.

    The statistics view is read-only — Refresh re-fetches the latest
    marks / exit prices, and the second row returns to the main menu
    via the shared ``StatusCallback(action="main")`` navigation
    callback (handled by ``on_status_main`` in the scheduler router).

    Returns:
        A two-row :class:`InlineKeyboardMarkup` (Refresh + Main menu).
    """
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="🔁 Refresh",
                    callback_data=StatisticsCallback(action="view").pack(),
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


__all__ = [
    "confirm_keyboard",
    "listeners_keyboard",
    "main_menu_keyboard",
    "positions_keyboard",
    "scheduler_keyboard",
    "services_keyboard",
    "statistics_keyboard",
    "status_menu_keyboard",
]
