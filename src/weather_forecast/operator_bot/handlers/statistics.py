"""Statistics handler for the operator bot.

Navigation flow:

    main menu (/start)            ``Positions`` / ``Statistics`` / ``Status``
        └── Statistics view     ``stats:view``
              ├── refresh       ``stats:view``
              └── back          ``status:main`` (handled by scheduler router)

The statistics view shows a four-line P&L summary (PnL, unrealized,
realized profit, realized loss) computed by
:meth:`OperatorService.compute_statistics`. The view is read-only — the
underlying positions are owned by the trading pipeline; the operator
inspects them but the bot doesn't expose any "recompute" or "lock" knobs
that would race the auto-exit monitor.
"""

from __future__ import annotations

import logging

from aiogram import F, Router
from aiogram.types import CallbackQuery, InlineKeyboardMarkup

from weather_forecast.operator import OperatorService
from weather_forecast.operator_bot.callbacks import StatisticsCallback
from weather_forecast.operator_bot.formatting import format_statistics
from weather_forecast.operator_bot.keyboards import statistics_keyboard

logger = logging.getLogger(__name__)


def build_statistics_router() -> Router:
    """Return a fresh Router with the statistics view handler."""
    r = Router(name="operator.statistics")
    r.callback_query.register(on_statistics_view, StatisticsCallback.filter(F.action == "view"))
    return r


async def _render_statistics(service: OperatorService) -> tuple[str, InlineKeyboardMarkup]:
    """Build the (text, keyboard) pair for the statistics view."""
    view = await service.compute_statistics()
    return format_statistics(view), statistics_keyboard()


async def _safe_edit(callback: CallbackQuery, text: str, keyboard: InlineKeyboardMarkup) -> None:
    """Edit the callback's message in place; fall back to a fresh message.

    ``edit_text`` can raise if the message is older than 48h, is an
    inaccessible message, or the new text is identical to the old one.
    In all those cases we send a fresh message instead.
    """
    try:
        await callback.message.edit_text(text, reply_markup=keyboard)  # type: ignore[union-attr]
    except Exception:  # noqa: BLE001
        logger.warning("edit_text failed; sending fresh message")
        await callback.message.answer(text, reply_markup=keyboard)  # type: ignore[union-attr]


async def on_statistics_view(callback: CallbackQuery, service: OperatorService) -> None:
    """Open (or refresh) the statistics view (``stats:view``)."""
    if callback.message is None:
        await callback.answer()
        return
    try:
        text, keyboard = await _render_statistics(service)
    except Exception:  # noqa: BLE001
        logger.exception("on_statistics_view failed")
        await callback.answer("Operation failed: internal error", show_alert=True)
        return
    await _safe_edit(callback, text, keyboard)
    await callback.answer()


__all__ = ["build_statistics_router", "on_statistics_view"]
