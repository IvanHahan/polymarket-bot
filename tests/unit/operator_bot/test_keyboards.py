"""Unit tests for the inline keyboard builders.

Pins:
  - the layout (number of rows, button order)
  - the callback_data size (Telegram's 64-byte limit)
  - the edge case of a long market question (button text trim)
"""

from __future__ import annotations

import os

os.environ["_WEATHER_BOT_SKIP_IMPORT_VALIDATION"] = "1"

from weather_forecast.jobs import JobSnapshot  # noqa: E402
from weather_forecast.operator.models import PositionView  # noqa: E402
from weather_forecast.operator_bot.callbacks import (  # noqa: E402
    ConfirmCallback,
    PositionsCallback,
    SchedulerJobCallback,
    StatisticsCallback,
    StatusCallback,
)
from weather_forecast.operator_bot.keyboards import (  # noqa: E402
    confirm_keyboard,
    main_menu_keyboard,
    positions_keyboard,
    scheduler_keyboard,
    services_keyboard,
    statistics_keyboard,
    status_menu_keyboard,
)
from weather_forecast.services.service import (  # noqa: E402
    ServiceSnapshot,
    ServiceStatus,
)


def _make_view(
    pid: int,
    *,
    market_question: str | None = None,
    cond: str = "c1",
    entry_price: float = 0.50,
    current_price: float = 0.50,
    direction: str = "YES",
) -> PositionView:
    """Build a single-leg Position for keyboard tests (T-059).

    T-059: ``PositionView`` is now an alias for :class:`Position`.
    The old ``market_question`` field is no longer on the model (it
    lives on the join with ``markets``); the helper accepts it for
    API compatibility but the keyboard code reads ``condition_id``
    from the leg instead.
    """
    from weather_forecast.models.position import PositionLeg

    leg = PositionLeg(
        id=pid,
        position_id=pid,
        condition_id=cond,
        token_id=f"tok{pid}",
        direction=direction,  # type: ignore[arg-type]
        entry_price=entry_price,
        current_price=current_price,
        cost_usdc=10.0,
        shares=20.0,
        opened_at="2026-07-03 12:00:00",
        order_id="order-1",
    )
    return PositionView(
        id=pid,
        run_id=f"r{pid}",
        opened_at="2026-07-03 12:00:00",
        legs=[leg],
    )


class TestMainMenuKeyboard:
    """The top-level menu has three buttons: Positions, Statistics, Status."""

    def test_three_buttons(self) -> None:
        kb = main_menu_keyboard()
        assert len(kb.inline_keyboard) == 3
        for row in kb.inline_keyboard:
            assert len(row) == 1

    def test_positions_button(self) -> None:
        kb = main_menu_keyboard()
        assert "Positions" in kb.inline_keyboard[0][0].text

    def test_statistics_button(self) -> None:
        kb = main_menu_keyboard()
        assert "Statistics" in kb.inline_keyboard[1][0].text

    def test_status_button(self) -> None:
        kb = main_menu_keyboard()
        assert "Status" in kb.inline_keyboard[2][0].text

    def test_positions_callback_round_trips(self) -> None:
        """The Positions packed callback decodes back to action='list'."""
        kb = main_menu_keyboard()
        cb = PositionsCallback.unpack(kb.inline_keyboard[0][0].callback_data)
        assert cb.action == "list"

    def test_statistics_callback_round_trips(self) -> None:
        """The Statistics packed callback decodes back to action='view'."""
        kb = main_menu_keyboard()
        cb = StatisticsCallback.unpack(kb.inline_keyboard[1][0].callback_data)
        assert cb.action == "view"

    def test_status_callback_round_trips(self) -> None:
        """The Status packed callback decodes back to action='menu'."""
        kb = main_menu_keyboard()
        cb = StatusCallback.unpack(kb.inline_keyboard[2][0].callback_data)
        assert cb.action == "menu"


class TestPositionsKeyboard:
    """The positions list keyboard with one row per position + conditional batch row.

    Layout: per-position rows + Refresh + (optional batch row). The
    batch row contains "Close all" only when at least one position is
    open and "Close profitable" only when at least one position is
    profitable per the supplied threshold. The default helper position
    has ``current == entry == 0.50``; with ``profitable_threshold=0.0``
    that satisfies the profitable predicate, so most tests below pass
    ``profitable_threshold=0.0`` to exercise the "both batch buttons
    present" case explicitly.
    """

    def test_empty_positions_has_only_refresh_row(self) -> None:
        """With no positions, the batch row is omitted; only Refresh remains.

        There are no per-position rows to render and no batch buttons
        qualify, so the layout is 1 row (refresh).
        """
        kb = positions_keyboard([], profitable_threshold=0.0)
        assert len(kb.inline_keyboard) == 1
        cb = PositionsCallback.unpack(kb.inline_keyboard[0][0].callback_data)
        assert cb.action == "list"

    def test_one_position_one_row(self) -> None:
        """With 1 position, expect 1 per-position + 1 refresh + 1 batch = 3 rows.

        The default helper position is profitable at threshold 0.0, so
        both batch buttons render.
        """
        kb = positions_keyboard([_make_view(1)], profitable_threshold=0.0)
        assert len(kb.inline_keyboard) == 3

    def test_three_positions(self) -> None:
        kb = positions_keyboard(
            [_make_view(1), _make_view(2), _make_view(3)], profitable_threshold=0.0
        )
        # 3 per-position + refresh + batch = 5 rows
        assert len(kb.inline_keyboard) == 5

    def test_close_button_packs_position_id(self) -> None:
        """The per-position button's callback_data decodes to action='close' + id."""
        kb = positions_keyboard([_make_view(42)], profitable_threshold=0.0)
        cb = PositionsCallback.unpack(kb.inline_keyboard[0][0].callback_data)
        assert cb.action == "close"
        assert cb.id == 42

    def test_refresh_button_action(self) -> None:
        kb = positions_keyboard([_make_view(1)], profitable_threshold=0.0)
        # The refresh row is the second row.
        refresh_cb = PositionsCallback.unpack(kb.inline_keyboard[1][0].callback_data)
        assert refresh_cb.action == "list"

    def test_batch_buttons_actions(self) -> None:
        kb = positions_keyboard([_make_view(1)], profitable_threshold=0.0)
        batch_row = kb.inline_keyboard[-1]
        assert len(batch_row) == 2  # Close all, Close profitable
        cba = PositionsCallback.unpack(batch_row[0].callback_data)
        cbp = PositionsCallback.unpack(batch_row[1].callback_data)
        assert cba.action == "close_all"
        assert cbp.action == "close_profitable"

    def test_long_condition_id_truncated_to_8_chars(self) -> None:
        """T-059: the button label uses the first 8 chars of the leg's
        condition_id. A long condition_id is truncated, not the whole
        label (the label is always short).
        """
        long_cond = "cond-" + "x" * 80
        kb = positions_keyboard([_make_view(1, cond=long_cond)], profitable_threshold=0.0)
        button_text = kb.inline_keyboard[0][0].text
        # The condition prefix is truncated to 8 chars.
        assert button_text == "Close #1 cond-xxx"

    def test_no_question_uses_short_condition_id(self) -> None:
        kb = positions_keyboard(
            [_make_view(7, market_question=None, cond="abcdefghijk")],
            profitable_threshold=0.0,
        )
        button_text = kb.inline_keyboard[0][0].text
        assert "abcdefgh" in button_text

    def test_all_callback_data_under_64_bytes(self) -> None:
        """Every callback_data in the keyboard is under 64 bytes.

        Telegram hard-limits callback_data to 64 bytes; if we exceed
        it, the API rejects the sendMessage call.
        """
        positions = [_make_view(i) for i in range(1, 20)]
        kb = positions_keyboard(positions, profitable_threshold=0.0)
        for row in kb.inline_keyboard:
            for button in row:
                assert len(button.callback_data.encode("utf-8")) <= 64, (
                    f"button {button.text!r} has {len(button.callback_data)}-byte callback"
                )

    def test_no_profitable_positions_omits_close_profitable_button(self) -> None:
        """With open but unprofitable positions, only "Close all" is shown.

        The default helper position has ``current == entry == 0.50``;
        with ``profitable_threshold=0.20`` the predicate is False
        (0.50 < 0.50 + 0.20), so the profitable button must be
        suppressed.
        """
        kb = positions_keyboard([_make_view(1)], profitable_threshold=0.20)
        # 1 per-position + 1 refresh + 1 batch (with only "Close all") = 3 rows
        assert len(kb.inline_keyboard) == 3
        batch_row = kb.inline_keyboard[-1]
        assert len(batch_row) == 1
        cba = PositionsCallback.unpack(batch_row[0].callback_data)
        assert cba.action == "close_all"
        # The "Close profitable" callback must not appear anywhere.
        for row in kb.inline_keyboard:
            for button in row:
                cb = PositionsCallback.unpack(button.callback_data)
                assert cb.action != "close_profitable", f"close_profitable leaked: {button.text!r}"

    def test_one_profitable_among_many_still_shows_close_profitable(self) -> None:
        """If at least one position meets the threshold, the button renders."""
        unprofitable = _make_view(1, current_price=0.40)
        profitable = _make_view(2, current_price=0.80)
        kb = positions_keyboard([unprofitable, profitable], profitable_threshold=0.20)
        # 2 per-position + refresh + batch (both buttons) = 4 rows
        assert len(kb.inline_keyboard) == 4
        batch_row = kb.inline_keyboard[-1]
        assert len(batch_row) == 2
        actions = [PositionsCallback.unpack(b.callback_data).action for b in batch_row]
        assert "close_all" in actions
        assert "close_profitable" in actions

    def test_no_current_price_never_shows_close_profitable(self) -> None:
        """Positions without a live ``current_price`` cannot be profitable."""
        unknown = _make_view(1, current_price=None)  # type: ignore[arg-type]
        kb = positions_keyboard([unknown], profitable_threshold=0.0)
        # 1 per-position + 1 refresh + 1 batch (only "Close all") = 3 rows
        assert len(kb.inline_keyboard) == 3
        batch_row = kb.inline_keyboard[-1]
        assert len(batch_row) == 1
        cba = PositionsCallback.unpack(batch_row[0].callback_data)
        assert cba.action == "close_all"

    def test_empty_positions_omits_entire_batch_row(self) -> None:
        """Empty list with any threshold must not show a batch row.

        With no positions, neither batch button can do anything, so
        the row is omitted and Refresh becomes the last row.
        """
        # Default threshold, no positions.
        kb = positions_keyboard([], profitable_threshold=0.20)
        assert len(kb.inline_keyboard) == 1
        # The lone row is the Refresh button, not a batch action.
        cb = PositionsCallback.unpack(kb.inline_keyboard[0][0].callback_data)
        assert cb.action == "list"


class TestStatisticsKeyboard:
    """The statistics view keyboard: Refresh + Main menu."""

    def test_two_rows(self) -> None:
        kb = statistics_keyboard()
        assert len(kb.inline_keyboard) == 2
        for row in kb.inline_keyboard:
            assert len(row) == 1

    def test_refresh_button(self) -> None:
        kb = statistics_keyboard()
        refresh_cb = StatisticsCallback.unpack(kb.inline_keyboard[0][0].callback_data)
        assert refresh_cb.action == "view"

    def test_back_button_returns_to_main_menu(self) -> None:
        """The 'Main menu' button fires the shared ``status:main`` callback."""
        kb = statistics_keyboard()
        back_cb = StatusCallback.unpack(kb.inline_keyboard[1][0].callback_data)
        assert back_cb.action == "main"

    def test_all_callback_data_under_64_bytes(self) -> None:
        kb = statistics_keyboard()
        for row in kb.inline_keyboard:
            for button in row:
                assert len(button.callback_data.encode("utf-8")) <= 64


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


def _make_snapshot(
    *,
    job_id: str = "weather_strategy",
    name: str = "Trading Pipeline",
    is_paused: bool = False,
    status: str = "idle",
) -> JobSnapshot:
    """Build a JobSnapshot stand-in for keyboard tests."""
    return JobSnapshot(
        job_id=job_id,
        name=name,
        status=status,
        is_paused=is_paused,
        last_run=None,
        next_run=None,
        last_error=None,
        schedule=[(0, 15)],
    )


class TestStatusMenuKeyboard:
    """The Status submenu: Jobs + Services + Listeners + back to the main menu."""

    def test_four_rows(self) -> None:
        kb = status_menu_keyboard()
        assert len(kb.inline_keyboard) == 4
        for row in kb.inline_keyboard:
            assert len(row) == 1

    def test_jobs_button(self) -> None:
        kb = status_menu_keyboard()
        assert "Jobs" in kb.inline_keyboard[0][0].text
        cb = StatusCallback.unpack(kb.inline_keyboard[0][0].callback_data)
        assert cb.action == "scheduler"

    def test_services_button(self) -> None:
        """A 'Services' button opens the services view."""
        kb = status_menu_keyboard()
        assert "Services" in kb.inline_keyboard[1][0].text
        cb = StatusCallback.unpack(kb.inline_keyboard[1][0].callback_data)
        assert cb.action == "services"

    def test_listeners_button(self) -> None:
        """A 'Listeners' button opens the listeners view."""
        kb = status_menu_keyboard()
        assert "Listeners" in kb.inline_keyboard[2][0].text
        cb = StatusCallback.unpack(kb.inline_keyboard[2][0].callback_data)
        assert cb.action == "listeners"

    def test_back_button(self) -> None:
        kb = status_menu_keyboard()
        assert "Main menu" in kb.inline_keyboard[3][0].text
        cb = StatusCallback.unpack(kb.inline_keyboard[3][0].callback_data)
        assert cb.action == "main"

    def test_all_callback_data_under_64_bytes(self) -> None:
        """Every callback_data in the status submenu is under Telegram's 64-byte limit."""
        kb = status_menu_keyboard()
        for row in kb.inline_keyboard:
            for button in row:
                assert len(button.callback_data.encode("utf-8")) <= 64


class TestSchedulerKeyboard:
    """The per-job scheduler keyboard: Pause/Resume + Run now + Refresh + Back."""

    def test_empty_jobs_has_only_nav_rows(self) -> None:
        """No jobs -> just Refresh + Status menu (2 rows)."""
        kb = scheduler_keyboard([])
        assert len(kb.inline_keyboard) == 2

    def test_active_job_shows_pause_and_run(self) -> None:
        kb = scheduler_keyboard([_make_snapshot(is_paused=False)])
        row = kb.inline_keyboard[0]
        assert len(row) == 2
        assert "Pause" in row[0].text
        assert "Run now" in row[1].text
        pause_cb = SchedulerJobCallback.unpack(row[0].callback_data)
        assert pause_cb.action == "pause"
        assert pause_cb.job_id == "weather_strategy"
        run_cb = SchedulerJobCallback.unpack(row[1].callback_data)
        assert run_cb.action == "run"

    def test_paused_job_shows_resume(self) -> None:
        kb = scheduler_keyboard([_make_snapshot(is_paused=True)])
        row = kb.inline_keyboard[0]
        assert "Resume" in row[0].text
        resume_cb = SchedulerJobCallback.unpack(row[0].callback_data)
        assert resume_cb.action == "resume"

    def test_two_jobs_two_rows(self) -> None:
        jobs = [
            _make_snapshot(job_id="a", is_paused=False),
            _make_snapshot(job_id="b", is_paused=True),
        ]
        kb = scheduler_keyboard(jobs)
        # 2 per-job rows + Refresh + Back = 4 rows
        assert len(kb.inline_keyboard) == 4

    def test_refresh_and_back_rows(self) -> None:
        kb = scheduler_keyboard([_make_snapshot()])
        # Last two rows are Refresh (action=scheduler) and Back (action=menu).
        refresh_cb = StatusCallback.unpack(kb.inline_keyboard[-2][0].callback_data)
        assert refresh_cb.action == "scheduler"
        back_cb = StatusCallback.unpack(kb.inline_keyboard[-1][0].callback_data)
        assert back_cb.action == "menu"

    def test_all_callback_data_under_64_bytes(self) -> None:
        """Every callback_data is under Telegram's 64-byte limit."""
        jobs = [_make_snapshot(job_id=f"job_{i}") for i in range(10)]
        kb = scheduler_keyboard(jobs)
        for row in kb.inline_keyboard:
            for button in row:
                assert len(button.callback_data.encode("utf-8")) <= 64


def _make_service_snapshot(
    *,
    service_id: str = "operator_bot",
    name: str = "Operator Bot",
    status: ServiceStatus = ServiceStatus.RUNNING,
) -> ServiceSnapshot:
    """Build a ServiceSnapshot stand-in for keyboard tests."""
    return ServiceSnapshot(
        service_id=service_id,
        name=name,
        status=status,
        is_paused=False,
        last_error=None,
        started_at=None,
    )


class TestServicesKeyboard:
    """The services status keyboard: read-only view with Refresh + Back."""

    def test_two_rows_regardless_of_services(self) -> None:
        """No per-service rows; just Refresh + Back. Empty or populated both work."""
        empty_kb = services_keyboard([])
        assert len(empty_kb.inline_keyboard) == 2

        populated_kb = services_keyboard(
            [
                _make_service_snapshot(service_id="trading"),
                _make_service_snapshot(service_id="bot"),
            ]
        )
        assert len(populated_kb.inline_keyboard) == 2

    def test_refresh_button(self) -> None:
        kb = services_keyboard([_make_service_snapshot()])
        refresh_cb = StatusCallback.unpack(kb.inline_keyboard[0][0].callback_data)
        assert refresh_cb.action == "services"

    def test_back_button(self) -> None:
        kb = services_keyboard([_make_service_snapshot()])
        back_cb = StatusCallback.unpack(kb.inline_keyboard[1][0].callback_data)
        assert back_cb.action == "menu"

    def test_all_callback_data_under_64_bytes(self) -> None:
        services = [_make_service_snapshot(service_id=f"svc_{i}") for i in range(20)]
        kb = services_keyboard(services)
        for row in kb.inline_keyboard:
            for button in row:
                assert len(button.callback_data.encode("utf-8")) <= 64
