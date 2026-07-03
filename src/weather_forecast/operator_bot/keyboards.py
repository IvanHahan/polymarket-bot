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
)


def main_menu_keyboard() -> InlineKeyboardMarkup:
    """Top-level menu: a single "Positions" button.

    Returns:
        An :class:`InlineKeyboardMarkup` with one button that fires
        the "list positions" action.
    """
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="📋 Positions",
                    callback_data=PositionsCallback(action="list").pack(),
                )
            ]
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


__all__ = ["confirm_keyboard", "main_menu_keyboard", "positions_keyboard"]
