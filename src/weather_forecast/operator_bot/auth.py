"""Chat-id allowlist middleware for the operator Telegram bot.

The bot is single-operator. The middleware checks every incoming
update against ``Settings.operator.telegram_allowed_chat_ids`` and
silently drops unauth requests. Silently = no reply, no error, so
unauth callers can't learn anything about the bot's state (no info
leak via "permission denied" messages).

The middleware is registered as outer-middleware on the dispatcher
(see :func:`weather_forecast.operator_bot.bot.build_dispatcher`).
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable  # noqa: TC003  (used at runtime in __call__)
from typing import Any

from aiogram import BaseMiddleware
from aiogram.dispatcher.event.bases import CancelHandler
from aiogram.types import TelegramObject  # noqa: TC002  (used at runtime in __call__)

from weather_forecast.config import (
    Settings,  # noqa: TC001  (used at runtime in build_auth_middleware)
)

logger = logging.getLogger(__name__)


class AuthMiddleware(BaseMiddleware):
    """Drop updates from chats that aren't on the allowlist.

    Args:
        allowed_chat_ids: The set of Telegram chat ids permitted to
            interact with the bot. Pass the
            ``settings.operator.telegram_allowed_chat_ids`` value
            from :class:`weather_forecast.config.Settings`.
    """

    def __init__(self, allowed_chat_ids: list[int]) -> None:
        self._allowed = set(allowed_chat_ids)

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        """Inspect *event*'s chat; cancel if not in the allowlist.

        Args:
            handler: The next handler in the chain.
            event: The incoming :class:`TelegramObject` (Message,
                CallbackQuery, etc.).
            data: Per-update handler data dict.

        Returns:
            Whatever *handler* returns, or raises
            :class:`CancelHandler` to short-circuit unauth updates.
        """
        chat = data.get("event_chat")
        if chat is None:
            # Best-effort fallback: try to extract from the event
            # object. aiogram 3 puts the chat on Message and on
            # CallbackQuery.message, but the dispatcher's data dict
            # is the canonical place.
            try:
                chat = getattr(event, "chat", None) or getattr(
                    getattr(event, "message", None), "chat", None
                )
            except Exception:  # noqa: BLE001
                chat = None
        if chat is None:
            logger.warning("AuthMiddleware: no chat on event; dropping")
            raise CancelHandler()

        chat_id = getattr(chat, "id", None)
        if chat_id is None or chat_id not in self._allowed:
            # Log at WARN so the operator can see attempts from
            # unknown chats in the bot's logs.
            logger.warning(
                "AuthMiddleware: dropping update from chat_id=%s (not in allowlist)",
                chat_id,
            )
            raise CancelHandler()

        return await handler(event, data)


def build_auth_middleware(settings: Settings) -> AuthMiddleware:
    """Construct an :class:`AuthMiddleware` from settings.

    Args:
        settings: Validated application settings; reads
            ``settings.operator.telegram_allowed_chat_ids``.

    Returns:
        A configured :class:`AuthMiddleware`.
    """
    return AuthMiddleware(allowed_chat_ids=settings.operator.telegram_allowed_chat_ids)


__all__ = ["AuthMiddleware", "build_auth_middleware"]
