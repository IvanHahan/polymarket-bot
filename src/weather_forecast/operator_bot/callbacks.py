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


class ConfirmCallback(CallbackData, prefix="confirm"):
    """Callback data for the destructive-action confirmation.

    Variants:
        ``confirm:yes:<action>`` — proceed with the action
        ``confirm:no`` — cancel
    """

    action: str  # "close_all" | "close_profitable" | "noop"
    yes: bool = True


__all__ = ["ConfirmCallback", "PositionsCallback"]
