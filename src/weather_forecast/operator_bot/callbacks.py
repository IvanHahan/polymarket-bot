"""Typed callback data factories for the operator Telegram bot.

aiogram's ``CallbackData`` factory generates a packed string like
``pos:close:42`` that the bot can match and unpack back into typed
fields. Using factories instead of free-form strings means mypy sees
the shape and renames / refactors are mechanical.

All callback data must fit in 64 bytes (Telegram's hard limit). The
fields here are short by design; ``id`` is the position row id (int).
"""

from __future__ import annotations

from aiogram.filters.callback_data import CallbackData


class PositionsCallback(CallbackData, prefix="pos"):
    """Callback data for the positions menu.

    Variants (compact form):
        ``pos:list`` — refresh the list
        ``pos:close:<id>`` — close a single position by id
        ``pos:close_all`` — start the "close all" confirmation flow
        ``pos:close_profitable`` — start the "close profitable" flow
    """

    action: str  # "list" | "close" | "close_all" | "close_profitable"
    id: int = 0  # only set when action == "close"


class StatusCallback(CallbackData, prefix="status"):
    """Callback data for the Status submenu navigation.

    Variants:
        ``status:main``       — return to the top-level menu
        ``status:menu``       — open the Status submenu (Jobs / Services …)
        ``status:scheduler``  — open the Jobs view (job list)
        ``status:listeners``  — open the Listeners view (EventBus listener snapshot)
        ``status:services``   — open the Services view (ServiceRegistry snapshot)
    """

    action: str  # "main" | "menu" | "scheduler" | "services" | "listeners"


class SchedulerJobCallback(CallbackData, prefix="sched"):
    """Callback data for per-job scheduler actions.

    Variants:
        ``sched:pause:<job_id>``  — pause a job
        ``sched:resume:<job_id>`` — resume a paused job
        ``sched:run:<job_id>``    — trigger a job immediately
    """

    action: str  # "pause" | "resume" | "run"
    job_id: str


class ConfirmCallback(CallbackData, prefix="confirm"):
    """Callback data for the destructive-action confirmation.

    Variants:
        ``confirm:<action>:<yes>:<id>`` — proceed with the action
        ``confirm:noop:0`` — cancel

    When ``action == "close"``, ``id`` is the position row id.
    """

    action: str  # "close" | "close_all" | "close_profitable" | "noop"
    yes: bool = True
    id: int = 0  # only set when action == "close"


class StatisticsCallback(CallbackData, prefix="stats"):
    """Callback data for the Statistics view.

    Variants:
        ``stats:view`` — open (or refresh) the P&L statistics view
    """

    action: str  # "view"


__all__ = [
    "ConfirmCallback",
    "PositionsCallback",
    "SchedulerJobCallback",
    "StatisticsCallback",
    "StatusCallback",
]
