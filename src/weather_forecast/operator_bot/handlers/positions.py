"""``/positions`` command and the ``list`` callback.

Both paths render the same message + keyboard. The callback variant
edits the existing message in place (no new message); the command
variant sends a new message.
"""

from __future__ import annotations

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message
from loguru import logger

from weather_forecast.operator import OperatorService
from weather_forecast.operator_bot.callbacks import PositionsCallback
from weather_forecast.operator_bot.formatting import format_positions
from weather_forecast.operator_bot.keyboards import positions_keyboard


def build_positions_router() -> Router:
    """Return a fresh Router with the /positions + list-callback handlers."""
    r = Router(name="operator.positions")
    r.message.register(cmd_positions, Command("positions"))
    r.message.register(cmd_positions, F.text == "📋 Positions")
    r.callback_query.register(on_list_positions, PositionsCallback.filter(F.action == "list"))
    return r


async def _render_positions(
    service: OperatorService,
) -> tuple[str, InlineKeyboardMarkup]:
    """Helper: build the (text, keyboard) pair for the positions view."""
    positions = await service.list_open_positions()
    text = format_positions(positions)
    keyboard = positions_keyboard(positions, profitable_threshold=service.price_target_delta)
    return text, keyboard


async def cmd_positions(message: Message, service: OperatorService) -> None:
    """Reply to ``/positions`` with the current list + keyboard."""
    try:
        text, keyboard = await _render_positions(service)
    except Exception:  # noqa: BLE001
        logger.exception("cmd_positions failed")
        await message.answer("Operation failed: internal error\\.")
        return
    await message.answer(text, reply_markup=keyboard)


async def on_list_positions(callback: CallbackQuery, service: OperatorService) -> None:
    """Handle the "list" / "refresh" callback: re-render the positions view.

    Edits the original message in place (no new message). ``callback.answer()``
    dismisses the loading indicator on the client side.
    """
    if callback.message is None:
        await callback.answer()
        return
    try:
        text, keyboard = await _render_positions(service)
    except Exception:  # noqa: BLE001
        logger.exception("on_list_positions failed")
        await callback.answer("Operation failed: internal error", show_alert=True)
        return
    try:
        # ``edit_text`` is only on ``Message``; ``callback.message`` may
        # be an InaccessibleMessage (older than 48h) or a regular
        # Message. The try/except handles both: if the message is
        # inaccessible, edit_text raises and we fall back to a fresh
        # message.
        await callback.message.edit_text(  # type: ignore[union-attr]
            text, reply_markup=keyboard
        )
    except Exception:  # noqa: BLE001
        # ``edit_text`` can raise if the message is too old or the
        # text hasn't changed; fall back to a fresh message.
        logger.warning("edit_text failed; sending fresh message")
        await callback.message.answer(text, reply_markup=keyboard)
    await callback.answer()
