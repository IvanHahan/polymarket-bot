"""Services status handlers for the operator bot.

Navigation flow:

    main menu (/start)            ``Positions`` / ``Status``
        └── Status submenu        ``status:menu``   → ``Jobs`` / ``Services`` / back
              └── Services view  ``status:services``
                    ├── refresh   ``status:services``
                    └── back      ``status:menu``

The services view is a **read-only** snapshot of the
:class:`~weather_forecast.services.registry.ServiceRegistry`: every
long-lived service the process owns (trading, operator bot, price
monitor, position watcher, the scheduler itself) is rendered with its
current status, start time, and any last error. There are no per-service
control buttons — services are managed by the lifecycle supervisor, not
the operator.
"""

from __future__ import annotations

from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import CallbackQuery, InlineKeyboardMarkup
from loguru import logger

from weather_forecast.events import get_bus
from weather_forecast.operator_bot.callbacks import StatusCallback
from weather_forecast.operator_bot.formatting import format_listeners, format_services
from weather_forecast.operator_bot.keyboards import listeners_keyboard, services_keyboard
from weather_forecast.services.registry import ServiceRegistry


def build_services_router() -> Router:
    """Return a fresh Router with the services + listeners status handlers."""
    r = Router(name="operator.services")
    r.callback_query.register(on_services_view, StatusCallback.filter(F.action == "services"))
    r.callback_query.register(on_listeners_view, StatusCallback.filter(F.action == "listeners"))
    return r


def _render_services(
    registry: ServiceRegistry,
) -> tuple[str, InlineKeyboardMarkup]:
    """Build the (text, keyboard) pair for the services status view."""
    snapshots = registry.get_status()
    return format_services(snapshots), services_keyboard(snapshots)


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


def _render_listeners() -> tuple[str, InlineKeyboardMarkup]:
    """Build the (text, keyboard) pair for the listeners status view."""
    listeners = get_bus().get_listeners()
    return format_listeners(listeners), listeners_keyboard()


async def on_listeners_view(callback: CallbackQuery) -> None:
    """Open the listeners status view (``status:listeners`` / Refresh)."""
    if callback.message is None:
        await callback.answer()
        return
    try:
        text, keyboard = _render_listeners()
    except Exception:  # noqa: BLE001
        logger.exception("on_listeners_view failed")
        await callback.answer("Operation failed: internal error", show_alert=True)
        return
    await _safe_edit(callback, text, keyboard)
    await callback.answer()


async def on_services_view(callback: CallbackQuery, registry: ServiceRegistry) -> None:
    """Open the services status view (``status:services`` / Refresh)."""
    if callback.message is None:
        await callback.answer()
        return
    try:
        text, keyboard = _render_services(registry)
    except Exception:  # noqa: BLE001
        logger.exception("on_services_view failed")
        await callback.answer("Operation failed: internal error", show_alert=True)
        return
    await _safe_edit(callback, text, keyboard)
    await callback.answer()


__all__ = ["build_services_router", "on_listeners_view", "on_services_view"]
