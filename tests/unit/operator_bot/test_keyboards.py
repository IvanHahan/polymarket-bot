"""Unit tests for the inline keyboard builders.

Pins:
  - the layout (number of rows, button order)
  - the callback_data size (Telegram's 64-byte limit)
  - the edge case of a long market question (button text trim)
"""

from __future__ import annotations

import os

os.environ["_WEATHER_BOT_SKIP_IMPORT_VALIDATION"] = "1"

from weather_forecast.operator.models import PositionView  # noqa: E402
from weather_forecast.operator_bot.callbacks import (  # noqa: E402
    ConfirmCallback,
    PositionsCallback,
)
from weather_forecast.operator_bot.keyboards import (  # noqa: E402
    confirm_keyboard,
    main_menu_keyboard,
    positions_keyboard,
)


def _make_view(pid: int, *, market_question: str | None = None, cond: str = "c1") -> PositionView:
    return PositionView(
        id=pid,
        trade_id=f"t{pid}",
        condition_id=cond,
        token_id=f"tok{pid}",
        side="BUY",
        entry_price=0.50,
        current_price=0.50,
        size=1.0,
        opened_at="2026-07-03 12:00:00",
        market_question=market_question,
    )


class TestMainMenuKeyboard:
    """The top-level menu has exactly one button: Positions."""

    def test_one_button(self) -> None:
        kb = main_menu_keyboard()
        assert len(kb.inline_keyboard) == 1
        assert len(kb.inline_keyboard[0]) == 1

    def test_button_text_is_positions(self) -> None:
        kb = main_menu_keyboard()
        assert "Positions" in kb.inline_keyboard[0][0].text

    def test_callback_data_round_trips(self) -> None:
        """The packed callback decodes back to action='list'."""
        kb = main_menu_keyboard()
        cb = PositionsCallback.unpack(kb.inline_keyboard[0][0].callback_data)
        assert cb.action == "list"


class TestPositionsKeyboard:
    """The positions list keyboard with one row per position + batch actions."""

    def test_empty_positions_has_only_batch_buttons(self) -> None:
        """With no positions, the keyboard has the refresh + batch rows only.

        There are no per-position rows to render, so the layout is
        2 rows (refresh, batch).
        """
        kb = positions_keyboard([])
        # 1 row for refresh + 1 row for batch = 2 rows
        assert len(kb.inline_keyboard) == 2

    def test_one_position_one_row(self) -> None:
        """With 1 position, expect 1 per-position + 1 refresh + 1 batch = 3 rows."""
        kb = positions_keyboard([_make_view(1)])
        assert len(kb.inline_keyboard) == 3

    def test_three_positions(self) -> None:
        kb = positions_keyboard([_make_view(1), _make_view(2), _make_view(3)])
        # 3 per-position + refresh + batch = 5 rows
        assert len(kb.inline_keyboard) == 5

    def test_close_button_packs_position_id(self) -> None:
        """The per-position button's callback_data decodes to action='close' + id."""
        kb = positions_keyboard([_make_view(42)])
        cb = PositionsCallback.unpack(kb.inline_keyboard[0][0].callback_data)
        assert cb.action == "close"
        assert cb.id == 42

    def test_refresh_button_action(self) -> None:
        kb = positions_keyboard([_make_view(1)])
        # The refresh row is the second row.
        refresh_cb = PositionsCallback.unpack(kb.inline_keyboard[1][0].callback_data)
        assert refresh_cb.action == "list"

    def test_batch_buttons_actions(self) -> None:
        kb = positions_keyboard([_make_view(1)])
        batch_row = kb.inline_keyboard[-1]
        assert len(batch_row) == 2  # Close all, Close profitable
        cba = PositionsCallback.unpack(batch_row[0].callback_data)
        cbp = PositionsCallback.unpack(batch_row[1].callback_data)
        assert cba.action == "close_all"
        assert cbp.action == "close_profitable"

    def test_long_question_trims_button_text(self) -> None:
        """A > 64-char question results in a trimmed button label."""
        # Build a question long enough to overflow the 64-char button
        # limit after the ``Close #N `` prefix and the split-on-?
        # truncation. The keyboard splits the question on "?" and
        # takes the first 24 chars, but if the full label is still
        # > 64 we trim and add "...".
        long_q = (
            "Will the highest temperature in Greater Metropolitan London "
            "be above 22C tomorrow afternoon or evening (UTC)?" * 4
        )
        kb = positions_keyboard([_make_view(1, market_question=long_q)])
        button_text = kb.inline_keyboard[0][0].text
        # The label is either the trimmed form (with "...") or the
        # short form (under 64 chars). The trim kicks in only when
        # ``len(button_text) > 64``.
        assert len(button_text) <= 67
        if button_text != f"Close #1 {long_q.split('?')[0][:24]}":
            assert button_text.endswith("...")

    def test_no_question_uses_short_condition_id(self) -> None:
        kb = positions_keyboard([_make_view(7, market_question=None, cond="abcdefghijk")])
        button_text = kb.inline_keyboard[0][0].text
        assert "abcdefgh" in button_text

    def test_all_callback_data_under_64_bytes(self) -> None:
        """Every callback_data in the keyboard is under 64 bytes.

        Telegram hard-limits callback_data to 64 bytes; if we exceed
        it, the API rejects the sendMessage call.
        """
        positions = [_make_view(i) for i in range(1, 20)]
        kb = positions_keyboard(positions)
        for row in kb.inline_keyboard:
            for button in row:
                assert len(button.callback_data.encode("utf-8")) <= 64, (
                    f"button {button.text!r} has {len(button.callback_data)}-byte callback"
                )


class TestConfirmKeyboard:
    """The two-button confirmation keyboard."""

    def test_two_buttons_in_one_row(self) -> None:
        kb = confirm_keyboard("close_all")
        assert len(kb.inline_keyboard) == 1
        assert len(kb.inline_keyboard[0]) == 2

    def test_yes_button_uses_action(self) -> None:
        kb = confirm_keyboard("close_profitable")
        yes_button = kb.inline_keyboard[0][0]
        cb = ConfirmCallback.unpack(yes_button.callback_data)
        assert cb.action == "close_profitable"
        assert cb.yes is True

    def test_cancel_button_is_noop(self) -> None:
        kb = confirm_keyboard("close_all")
        cancel_button = kb.inline_keyboard[0][1]
        cb = ConfirmCallback.unpack(cancel_button.callback_data)
        assert cb.action == "noop"
        assert cb.yes is False
