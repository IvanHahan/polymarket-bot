"""Unit tests for the callback data factories.

Pins the on-the-wire format. The packed string is the only thing the
Telegram servers see; if the format changes accidentally, every
deployed bot's buttons break. These tests catch that.
"""

from __future__ import annotations

import os

os.environ["_WEATHER_BOT_SKIP_IMPORT_VALIDATION"] = "1"

from weather_forecast.operator_bot.callbacks import (  # noqa: E402
    ConfirmCallback,
    PositionsCallback,
)


class TestPositionsCallback:
    """PositionsCallback: action + optional id."""

    def test_list_action(self) -> None:
        cb = PositionsCallback(action="list")
        packed = cb.pack()
        # Format: ``pos:list:0`` (id is always included; default 0).
        assert packed == "pos:list:0"

    def test_close_action_with_id(self) -> None:
        cb = PositionsCallback(action="close", id=42)
        packed = cb.pack()
        # Format: ``pos:close:42``
        assert packed == "pos:close:42"

    def test_close_all_action(self) -> None:
        cb = PositionsCallback(action="close_all")
        packed = cb.pack()
        assert packed == "pos:close_all:0"

    def test_close_profitable_action(self) -> None:
        cb = PositionsCallback(action="close_profitable")
        packed = cb.pack()
        assert packed == "pos:close_profitable:0"

    def test_unpack_round_trip(self) -> None:
        """pack -> unpack preserves every field."""
        original = PositionsCallback(action="close", id=7)
        unpacked = PositionsCallback.unpack(original.pack())
        assert unpacked.action == "close"
        assert unpacked.id == 7

    def test_packed_size_under_telegram_limit(self) -> None:
        """Telegram caps callback_data at 64 bytes; we stay well under.

        The largest expected payload is ``pos:close:NNNNN`` for a
        5-digit position id, which is 15 bytes. We allow up to 64.
        """
        for action in ("list", "close", "close_all", "close_profitable"):
            packed = PositionsCallback(action=action, id=99999).pack()
            assert len(packed.encode("utf-8")) <= 64, f"{packed!r} is {len(packed)} bytes (> 64)"


class TestConfirmCallback:
    """ConfirmCallback: action + yes flag."""

    def test_yes_for_close_all(self) -> None:
        cb = ConfirmCallback(action="close_all", yes=True)
        packed = cb.pack()
        # Format: ``confirm:close_all:1`` (yes is bool; pack uses '1'/'0' in aiogram 3)
        assert packed == "confirm:close_all:1"

    def test_no_cancels(self) -> None:
        cb = ConfirmCallback(action="noop", yes=False)
        packed = cb.pack()
        assert packed == "confirm:noop:0"

    def test_unpack_round_trip(self) -> None:
        original = ConfirmCallback(action="close_profitable", yes=True)
        unpacked = ConfirmCallback.unpack(original.pack())
        assert unpacked.action == "close_profitable"
        assert unpacked.yes is True

    def test_packed_size_under_telegram_limit(self) -> None:
        for action in ("close_all", "close_profitable", "noop"):
            packed = ConfirmCallback(action=action, yes=True).pack()
            assert len(packed.encode("utf-8")) <= 64, f"{packed!r} is {len(packed)} bytes (> 64)"
