"""``/start`` and ``/help`` handlers."""

from __future__ import annotations

from aiogram import Router
from aiogram.filters import Command, CommandStart
from aiogram.types import Message

from weather_forecast.operator_bot.keyboards import main_menu_keyboard


def build_start_router() -> Router:
    """Return a fresh Router with the /start and /help handlers."""
    r = Router(name="operator.start")
    r.message.register(cmd_start, CommandStart())
    r.message.register(cmd_help, Command("help"))
    return r


async def cmd_start(message: Message) -> None:
    """Reply to ``/start`` with the top-level menu keyboard."""
    if message.from_user is None:
        return
    text = (
        "*Weather Forecast Operator*\n\n"
        "Use the button below to list open positions\\. "
        "From the list you can close individual positions, close all, "
        "or close only the profitable ones\\.\n\n"
        "_Need help? Send /help\\._"
    )
    await message.answer(text, reply_markup=main_menu_keyboard())


async def cmd_help(message: Message) -> None:
    """Reply to ``/help`` with a short usage note."""
    if message.from_user is None:
        return
    text = (
        "*Commands*\n"
        "\\- /start \\— show the main menu\n"
        "\\- /positions \\— list open positions\n"
        "\\- /statistics \\— P&L statistics\n"
        "\\- /status \\— scheduler / services status\n"
        "\\- /help \\— this message\n\n"
        "*Notes*\n"
        "\\- All close actions are *manual* \\(no auto\\-exit\\) and require confirmation\n"
        '\\- "Close profitable" closes positions with positive net P&L '
        "\\(fees included\\) right now\n"
        "\\- The bot is gated to a chat\\-id allowlist; unauthorised "
        "requests are silently dropped\n"
    )
    await message.answer(text)
