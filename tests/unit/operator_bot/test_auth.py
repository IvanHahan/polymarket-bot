"""Unit tests for the chat-id allowlist middleware.

The middleware is the single chokepoint between Telegram and the bot's
handlers. These tests pin three contracts:

  1. Empty allowlist denies everything.
  2. Matching chat id is allowed through.
  3. Non-matching chat id is silently cancelled (no reply).
"""

from __future__ import annotations

import os
from typing import Any
from unittest.mock import MagicMock

import pytest

os.environ["_WEATHER_BOT_SKIP_IMPORT_VALIDATION"] = "1"

from aiogram.dispatcher.event.bases import CancelHandler  # noqa: E402

from weather_forecast.operator_bot.auth import AuthMiddleware


def _make_event(chat_id: int | None) -> Any:
    """Build a minimal event mock with a ``chat.id`` attribute."""
    event = MagicMock()
    if chat_id is None:
        event.chat = None
    else:
        event.chat = MagicMock()
        event.chat.id = chat_id
    return event


async def _noop_handler(event: Any, data: dict[str, Any]) -> str:
    """A handler that returns a marker so we can tell it ran."""
    return "handler-ran"


class TestAuthMiddleware:
    """Allow / deny behaviour for the chat-id allowlist."""

    async def test_empty_allowlist_denies_everything(self) -> None:
        """No chat ids configured -> every update is cancelled."""
        mw = AuthMiddleware(allowed_chat_ids=[])
        event = _make_event(chat_id=12345)
        with pytest.raises(CancelHandler):
            await mw(_noop_handler, event, {})

    async def test_matching_chat_id_allowed(self) -> None:
        """A chat id in the allowlist is passed through to the handler."""
        mw = AuthMiddleware(allowed_chat_ids=[42, 99])
        event = _make_event(chat_id=42)
        result = await mw(_noop_handler, event, {})
        assert result == "handler-ran"

    async def test_non_matching_chat_id_denied(self) -> None:
        """A chat id NOT in the allowlist raises CancelHandler."""
        mw = AuthMiddleware(allowed_chat_ids=[42])
        event = _make_event(chat_id=999)
        with pytest.raises(CancelHandler):
            await mw(_noop_handler, event, {})

    async def test_missing_chat_denied(self) -> None:
        """An event without a chat is dropped (defensive)."""
        mw = AuthMiddleware(allowed_chat_ids=[42])
        event = _make_event(chat_id=None)
        with pytest.raises(CancelHandler):
            await mw(_noop_handler, event, {})

    async def test_uses_data_event_chat_when_present(self) -> None:
        """If the dispatcher provides ``event_chat`` in data, use it (preferred path)."""
        mw = AuthMiddleware(allowed_chat_ids=[7])
        event = _make_event(chat_id=None)  # event has no chat
        data = {"event_chat": MagicMock(id=7)}
        result = await mw(_noop_handler, event, data)
        assert result == "handler-ran"

    async def test_data_event_chat_does_not_match(self) -> None:
        """A non-matching ``event_chat`` in data overrides the event's own chat."""
        mw = AuthMiddleware(allowed_chat_ids=[7])
        event = _make_event(chat_id=7)  # would be allowed by event.chat
        data = {"event_chat": MagicMock(id=999)}  # but data overrides
        with pytest.raises(CancelHandler):
            await mw(_noop_handler, event, data)
