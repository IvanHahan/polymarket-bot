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
    SchedulerJobCallback,
    StatisticsCallback,
    StatusCallback,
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
        # Format: ``confirm:close_all:1:0`` (yes is bool; id defaults to 0)
        assert packed == "confirm:close_all:1:0"

    def test_yes_for_close_single(self) -> None:
        cb = ConfirmCallback(action="close", yes=True, id=42)
        packed = cb.pack()
        assert packed == "confirm:close:1:42"

    def test_no_cancels(self) -> None:
        cb = ConfirmCallback(action="noop", yes=False)
        packed = cb.pack()
        assert packed == "confirm:noop:0:0"

    def test_unpack_round_trip(self) -> None:
        original = ConfirmCallback(action="close_profitable", yes=True)
        unpacked = ConfirmCallback.unpack(original.pack())
        assert unpacked.action == "close_profitable"
        assert unpacked.yes is True

    def test_packed_size_under_telegram_limit(self) -> None:
        for action in ("close", "close_all", "close_profitable", "noop"):
            packed = ConfirmCallback(action=action, yes=True, id=99999).pack()
            assert len(packed.encode("utf-8")) <= 64, f"{packed!r} is {len(packed)} bytes (> 64)"


class TestStatusCallback:
    """StatusCallback: navigation action (main / menu / scheduler / services)."""

    def test_main_action(self) -> None:
        assert StatusCallback(action="main").pack().startswith("status:main")

    def test_menu_action(self) -> None:
        assert StatusCallback(action="menu").pack().startswith("status:menu")

    def test_scheduler_action(self) -> None:
        assert StatusCallback(action="scheduler").pack().startswith("status:scheduler")

    def test_services_action(self) -> None:
        assert StatusCallback(action="services").pack().startswith("status:services")

    def test_unpack_round_trip(self) -> None:
        original = StatusCallback(action="scheduler")
        unpacked = StatusCallback.unpack(original.pack())
        assert unpacked.action == "scheduler"

    def test_unpack_round_trip_services(self) -> None:
        original = StatusCallback(action="services")
        unpacked = StatusCallback.unpack(original.pack())
        assert unpacked.action == "services"

    def test_packed_size_under_telegram_limit(self) -> None:
        for action in ("main", "menu", "scheduler", "services"):
            packed = StatusCallback(action=action).pack()
            assert len(packed.encode("utf-8")) <= 64


class TestSchedulerJobCallback:
    """SchedulerJobCallback: per-job action + job_id."""

    def test_pause(self) -> None:
        cb = SchedulerJobCallback(action="pause", job_id="weather_strategy")
        packed = cb.pack()
        assert packed.startswith("sched:pause:weather_strategy")

    def test_resume(self) -> None:
        cb = SchedulerJobCallback(action="resume", job_id="weather_strategy")
        assert cb.pack().startswith("sched:resume:weather_strategy")

    def test_run(self) -> None:
        cb = SchedulerJobCallback(action="run", job_id="backup")
        assert cb.pack().startswith("sched:run:backup")

    def test_unpack_round_trip(self) -> None:
        original = SchedulerJobCallback(action="pause", job_id="weather_strategy")
        unpacked = SchedulerJobCallback.unpack(original.pack())
        assert unpacked.action == "pause"
        assert unpacked.job_id == "weather_strategy"

    def test_packed_size_under_telegram_limit(self) -> None:
        """A long job_id still stays under 64 bytes."""
        long_id = "a" * 50
        packed = SchedulerJobCallback(action="resume", job_id=long_id).pack()
        assert len(packed.encode("utf-8")) <= 64


class TestStatisticsCallback:
    """StatisticsCallback: action='view' (open / refresh the stats view)."""

    def test_view_action(self) -> None:
        packed = StatisticsCallback(action="view").pack()
        # Format: ``stats:view``
        assert packed == "stats:view"

    def test_unpack_round_trip(self) -> None:
        original = StatisticsCallback(action="view")
        unpacked = StatisticsCallback.unpack(original.pack())
        assert unpacked.action == "view"

    def test_packed_size_under_telegram_limit(self) -> None:
        packed = StatisticsCallback(action="view").pack()
        assert len(packed.encode("utf-8")) <= 64
