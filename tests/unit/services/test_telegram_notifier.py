"""Unit tests for the TelegramNotifier (T-061 PR 6 — resolution events).

Pre-existing handlers (``_on_opened`` / ``_on_closed``) query the DB
and are covered by integration tests; the new T-061 handlers
(``_on_resolved`` / ``_on_resolution_unknown`` / ``_on_redeem_failed``)
consume already-formed payloads from the event bus and don't
touch the DB, so they're fully unit-testable with a mock bot.
"""

from __future__ import annotations

import asyncio
import os
from unittest.mock import AsyncMock

import pytest

os.environ["_WEATHER_BOT_SKIP_IMPORT_VALIDATION"] = "1"

from weather_forecast.events import EventType, reset_bus
from weather_forecast.services.telegram_notifier import (
    TelegramNotifier,
    _format_closed,
    _format_redeem_failed,
    _format_resolution_unknown,
    _format_resolved,
)

# ---------------------------------------------------------------------------
# Fixtures + helpers
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _reset_bus_each_test() -> None:
    reset_bus()


def _make_bot() -> AsyncMock:
    """A mock OperatorBot whose ``send_message`` records calls."""
    bot = AsyncMock()
    bot.send_message = AsyncMock()
    return bot


async def _start_and_wait(notifier: TelegramNotifier) -> None:
    """Start the notifier and wait for ``_run`` to subscribe to the bus.

    ``Service.start`` schedules ``_run`` as an :class:`asyncio.Task`
    and returns immediately; the actual ``add_listener`` calls
    happen inside ``_run``. We sleep briefly to let the event
    loop schedule the task before the test emits.
    """
    await notifier.start()
    await asyncio.sleep(0.05)


# ---------------------------------------------------------------------------
# POSITION_RESOLVED handler
# ---------------------------------------------------------------------------


class TestOnResolved:
    async def test_sends_resolution_message(self) -> None:
        notifier = TelegramNotifier(_make_bot())
        await _start_and_wait(notifier)
        try:
            payload = {
                "position_id": 42,
                "run_id": "r-abc-12345",
                "condition_id": "cond-XYZ",
                "outcome": "won",
                "payout_usdc": 5.0,
                "resolved_at": "2026-07-07T12:00:00",
            }
            notifier._bot._bus = notifier._bus  # noqa
            notifier._bus.emit(EventType.POSITION_RESOLVED, payload)
            # Allow async handlers to run.
            import asyncio

            await asyncio.sleep(0.05)
            assert notifier._bot.send_message.await_count == 1
            text = notifier._bot.send_message.await_args.args[0]
            assert "Resolved" in text
            assert "#42" in text
            assert "won" in text
            assert "+$5.00" in text
        finally:
            await notifier.stop()

    async def test_closed_handler_skips_resolution_reason(self) -> None:
        """POSITION_CLOSED with reason=resolution must not Telegram-
        notify — POSITION_RESOLVED already covers settlement for the
        operator. Watch-list consumers still receive the bus event.
        """
        notifier = TelegramNotifier(_make_bot())
        await notifier._on_closed(
            {
                "position_id": 12,
                "token_id": "tok",
                "condition_id": "0xab35db",
                "reason": "resolution",
            }
        )
        notifier._bot.send_message.assert_not_awaited()

    async def test_closed_handler_skips_resolution_enum_reason(self) -> None:
        from weather_forecast.models.position import CloseReason

        notifier = TelegramNotifier(_make_bot())
        await notifier._on_closed(
            {
                "position_id": 12,
                "reason": CloseReason.RESOLUTION,
            }
        )
        notifier._bot.send_message.assert_not_awaited()

    async def test_handles_lost_outcome(self) -> None:
        notifier = TelegramNotifier(_make_bot())
        await _start_and_wait(notifier)
        try:
            payload = {
                "position_id": 43,
                "run_id": "r-2",
                "condition_id": "cond-A",
                "outcome": "lost",
                "payout_usdc": 0.0,
                "resolved_at": "2026-07-07T12:00:00",
            }
            notifier._bus.emit(EventType.POSITION_RESOLVED, payload)
            import asyncio

            await asyncio.sleep(0.05)
            text = notifier._bot.send_message.await_args.args[0]
            assert "Resolved" in text
            assert "lost" in text
            assert "$0.00" in text
        finally:
            await notifier.stop()

    async def test_handles_mixed_outcome(self) -> None:
        notifier = TelegramNotifier(_make_bot())
        await _start_and_wait(notifier)
        try:
            payload = {
                "position_id": 44,
                "run_id": "r-3",
                "condition_id": "cond-MIX",
                "outcome": "mixed",
                "payout_usdc": 2.5,
                "resolved_at": "2026-07-07T12:00:00",
            }
            notifier._bus.emit(EventType.POSITION_RESOLVED, payload)
            import asyncio

            await asyncio.sleep(0.05)
            text = notifier._bot.send_message.await_args.args[0]
            assert "Resolved" in text
            assert "mixed" in text
            assert "+$2.50" in text
        finally:
            await notifier.stop()

    async def test_invalid_payload_does_not_send(self) -> None:
        notifier = TelegramNotifier(_make_bot())
        await _start_and_wait(notifier)
        try:
            notifier._bus.emit(EventType.POSITION_RESOLVED, "not a dict")
            import asyncio

            await asyncio.sleep(0.05)
            # No message sent (invalid payload was logged + dropped).
            assert notifier._bot.send_message.await_count == 0
        finally:
            await notifier.stop()


# ---------------------------------------------------------------------------
# POSITION_RESOLUTION_UNKNOWN handler
# ---------------------------------------------------------------------------


class TestOnResolutionUnknown:
    async def test_sends_unknown_message(self) -> None:
        notifier = TelegramNotifier(_make_bot())
        await _start_and_wait(notifier)
        try:
            payload = {
                "position_id": 50,
                "run_id": "r-50",
                "condition_id": "cond-XYZ",
                "market_resolution": {
                    "closed": True,
                    "winning_outcome": None,
                    "invalid": True,
                },
            }
            notifier._bus.emit(EventType.POSITION_RESOLUTION_UNKNOWN, payload)
            import asyncio

            await asyncio.sleep(0.05)
            text = notifier._bot.send_message.await_args.args[0]
            assert "Resolution unknown" in text
            assert "#50" in text
            assert "invalid" in text
            assert "open" in text
        finally:
            await notifier.stop()

    async def test_handles_missing_market_resolution(self) -> None:
        notifier = TelegramNotifier(_make_bot())
        await _start_and_wait(notifier)
        try:
            payload = {
                "position_id": 51,
                "run_id": "r-51",
                "condition_id": "cond-Y",
                # no market_resolution key
            }
            notifier._bus.emit(EventType.POSITION_RESOLUTION_UNKNOWN, payload)
            import asyncio

            await asyncio.sleep(0.05)
            text = notifier._bot.send_message.await_args.args[0]
            assert "Resolution unknown" in text
            assert "#51" in text
        finally:
            await notifier.stop()

    async def test_invalid_payload_does_not_send(self) -> None:
        notifier = TelegramNotifier(_make_bot())
        await _start_and_wait(notifier)
        try:
            notifier._bus.emit(EventType.POSITION_RESOLUTION_UNKNOWN, 12345)
            import asyncio

            await asyncio.sleep(0.05)
            assert notifier._bot.send_message.await_count == 0
        finally:
            await notifier.stop()


# ---------------------------------------------------------------------------
# POSITION_REDEEM_FAILED handler
# ---------------------------------------------------------------------------


class TestOnRedeemFailed:
    async def test_sends_failure_message(self) -> None:
        notifier = TelegramNotifier(_make_bot())
        await _start_and_wait(notifier)
        try:
            payload = {
                "position_id": 60,
                "leg_id": 7,
                "token_id": "tk-ABCDEFGH",
                "shares": 5.0,
                "attempts": 3,
                "last_error": "rpc permanently down",
            }
            notifier._bus.emit(EventType.POSITION_REDEEM_FAILED, payload)
            await asyncio.sleep(0.05)
            text = notifier._bot.send_message.await_args.args[0]
            assert "Redeem failed" in text
            assert "#7" in text
            # token_id[:12] = "tk-ABCDEFGH" → "tk\\-ABCDEFGH" after escape.
            assert "tk\\-ABCDEFGH" in text
            assert "5.0" in text
            assert "3" in text
            assert "rpc permanently down" in text
            assert "pending" in text
        finally:
            await notifier.stop()

    async def test_invalid_payload_does_not_send(self) -> None:
        notifier = TelegramNotifier(_make_bot())
        await _start_and_wait(notifier)
        try:
            notifier._bus.emit(EventType.POSITION_REDEEM_FAILED, None)
            import asyncio

            await asyncio.sleep(0.05)
            assert notifier._bot.send_message.await_count == 0
        finally:
            await notifier.stop()


# ---------------------------------------------------------------------------
# Formatters (pure functions, no DB / no bus)
# ---------------------------------------------------------------------------


class TestFormatters:
    def test_format_closed_profit(self) -> None:
        from weather_forecast.models.position import Position

        pos = Position.from_db_rows(
            {
                "id": 1,
                "run_id": "r1",
                "status": "closed",
                "opened_at": "2026-07-01T00:00:00",
                "closed_at": "2026-07-02T00:00:00",
                "close_reason": "take_profit",
                "target_delta": 0.20,
                "stop_loss_delta": 0.20,
            },
            [
                {
                    "id": 10,
                    "position_id": 1,
                    "condition_id": "c1",
                    "token_id": "tok1",
                    "direction": "YES",
                    "entry_price": 0.50,
                    "current_price": None,
                    "exit_price": 0.75,
                    "cost_usdc": 1.0,
                    "shares": 2.0,
                    "fee_rate": None,
                    "fees_paid": 0.0,
                    "order_id": None,
                    "status": "closed",
                    "opened_at": "2026-07-01T00:00:00",
                    "closed_at": "2026-07-02T00:00:00",
                    "resolution_outcome": None,
                    "payout_usdc": None,
                    "simulated": 0,
                }
            ],
        )
        text = _format_closed(pos)
        assert "💰" in text
        assert "take profit" in text
        assert "+$0.50" in text

    def test_format_closed_loss(self) -> None:
        from weather_forecast.models.position import Position

        pos = Position.from_db_rows(
            {
                "id": 2,
                "run_id": "r2",
                "status": "closed",
                "opened_at": "2026-07-01T00:00:00",
                "closed_at": "2026-07-02T00:00:00",
                "close_reason": "stop_loss",
                "target_delta": 0.20,
                "stop_loss_delta": 0.20,
            },
            [
                {
                    "id": 11,
                    "position_id": 2,
                    "condition_id": "c2",
                    "token_id": "tok2",
                    "direction": "YES",
                    "entry_price": 0.50,
                    "current_price": None,
                    "exit_price": 0.30,
                    "cost_usdc": 1.0,
                    "shares": 2.0,
                    "fee_rate": None,
                    "fees_paid": 0.0,
                    "order_id": None,
                    "status": "closed",
                    "opened_at": "2026-07-01T00:00:00",
                    "closed_at": "2026-07-02T00:00:00",
                    "resolution_outcome": None,
                    "payout_usdc": None,
                    "simulated": 0,
                }
            ],
        )
        text = _format_closed(pos)
        assert "💸" in text
        assert "stop loss" in text
        assert "-$0.40" in text or "-$0.4" in text

    def test_format_closed_resolution(self) -> None:
        from weather_forecast.models.position import Position

        pos = Position.from_db_rows(
            {
                "id": 3,
                "run_id": "r3",
                "status": "closed",
                "opened_at": "2026-07-01T00:00:00",
                "closed_at": "2026-07-02T00:00:00",
                "close_reason": "resolution",
                "target_delta": 0.20,
                "stop_loss_delta": 0.20,
            },
            [
                {
                    "id": 12,
                    "position_id": 3,
                    "condition_id": "c3",
                    "token_id": "tok3",
                    "direction": "YES",
                    "entry_price": 0.50,
                    "current_price": None,
                    "exit_price": 0.50,
                    "cost_usdc": 1.0,
                    "shares": 2.0,
                    "fee_rate": None,
                    "fees_paid": 0.0,
                    "order_id": None,
                    "status": "closed",
                    "opened_at": "2026-07-01T00:00:00",
                    "closed_at": "2026-07-02T00:00:00",
                    "resolution_outcome": None,
                    "payout_usdc": None,
                    "simulated": 0,
                }
            ],
        )
        text = _format_closed(pos)
        assert "market resolution" in text

    def test_format_resolved_won(self) -> None:
        text = _format_resolved(
            {
                "position_id": 1,
                "outcome": "won",
                "payout_usdc": 10.0,
                "condition_id": "cond-A",
                "run_id": "r-abc-12345",
            }
        )
        assert "Resolved" in text
        assert "#1" in text
        assert "won" in text
        assert "+$10.00" in text
        # run_id is escaped for MarkdownV2 (hyphens become \-).
        assert "r\\-abc\\-12345" in text

    def test_format_resolved_lost_no_payout_line(self) -> None:
        text = _format_resolved(
            {
                "position_id": 2,
                "outcome": "lost",
                "payout_usdc": 0.0,
                "condition_id": "cond-A",
                "run_id": "",
            }
        )
        assert "lost" in text
        assert "$0.00" in text
        # No run_id line.
        assert "Run:" not in text

    def test_format_resolved_shows_bet_vs_result(self) -> None:
        """The notification shows what we bet on and what won."""
        text = _format_resolved(
            {
                "position_id": 5,
                "outcome": "lost",
                "payout_usdc": 0.0,
                "condition_id": "cond-B",
                "run_id": "r-1",
                "winning_outcome": "YES",
                "bet_direction": "NO",
                "market_question": "Will London reach ≥22°C on Jul 15?",
                "net_pnl_usdc": -4.50,
            }
        )
        assert "Bet:" in text
        assert "NO" in text
        assert "Result:" in text
        assert "YES" in text
        assert "London" in text
        assert "P&L:" in text
        assert "-$4.50" in text

    def test_format_resolved_won_with_context(self) -> None:
        """Won resolution includes question and matching bet/result."""
        text = _format_resolved(
            {
                "position_id": 6,
                "outcome": "won",
                "payout_usdc": 8.0,
                "condition_id": "cond-C",
                "run_id": "r-2",
                "winning_outcome": "NO",
                "bet_direction": "NO",
                "market_question": "Will Paris reach ≥30°C on Jul 20?",
                "net_pnl_usdc": 3.25,
            }
        )
        assert "won" in text
        assert "Bet:" in text
        assert "NO" in text
        assert "Result:" in text
        assert "Paris" in text
        assert "+$8.00" in text
        assert "P&L:" in text
        assert "+$3.25" in text

    def test_format_resolved_lost_shows_negative_pnl(self) -> None:
        """A loss shows signed P&L, not only Payout: $0.00."""
        text = _format_resolved(
            {
                "position_id": 8,
                "outcome": "lost",
                "payout_usdc": 0.0,
                "condition_id": "cond-E",
                "run_id": "r-4",
                "net_pnl_usdc": -12.34,
            }
        )
        assert "P&L:" in text
        assert "-$12.34" in text
        assert "$0.00" in text

    def test_format_resolved_without_context_fields(self) -> None:
        """Graceful fallback when context fields are absent (old events)."""
        text = _format_resolved(
            {
                "position_id": 7,
                "outcome": "won",
                "payout_usdc": 3.0,
                "condition_id": "cond-D",
                "run_id": "r-3",
            }
        )
        assert "Resolved" in text
        assert "Bet:" not in text
        assert "P&L:" not in text

    def test_format_resolution_unknown_invalid(self) -> None:
        text = _format_resolution_unknown(
            {
                "position_id": 1,
                "condition_id": "cond-XYZ",
                "market_resolution": {"invalid": True, "winning_outcome": None},
            }
        )
        assert "Resolution unknown" in text
        assert "invalid" in text
        assert "open" in text

    def test_format_resolution_unknown_no_winner(self) -> None:
        text = _format_resolution_unknown(
            {
                "position_id": 2,
                "condition_id": "cond-Y",
                "market_resolution": {"invalid": False, "winning_outcome": None},
            }
        )
        assert "Resolution unknown" in text
        assert "no determinable winner" in text

    def test_format_resolution_unknown_market_removed(self) -> None:
        """``reason="not_found"`` → 'market removed' branch with streak count."""
        text = _format_resolution_unknown(
            {
                "position_id": 3,
                "condition_id": "0xdeadbeef0000",
                "reason": "not_found",
                "consecutive_not_found_polls": 2,
            }
        )
        assert "Resolution unknown" in text
        assert "market removed" in text
        # The streak count is rendered so the operator knows it's not a
        # transient spike.
        assert "2 consecutive polls" in text
        assert "manually via the bot" in text
        # Singular form for streak == 1.
        text_one = _format_resolution_unknown(
            {
                "position_id": 4,
                "condition_id": "0xdeadbeef0000",
                "reason": "not_found",
                "consecutive_not_found_polls": 1,
            }
        )
        assert "1 consecutive poll" in text_one
        assert "consecutive polls" not in text_one

    def test_format_redeem_failed(self) -> None:
        text = _format_redeem_failed(
            {
                "leg_id": 7,
                "position_id": 1,
                "token_id": "tk-ABCDEFGHIJ",
                "shares": 5.0,
                "attempts": 3,
                "last_error": "rpc timeout",
            }
        )
        assert "Redeem failed" in text
        assert "Leg" in text
        assert "#7" in text
        # token_id[:12] is "tk-ABCDEFGHI" (10 chars); the hyphen is escaped
        # for MarkdownV2 → "tk\\-ABCDEFGHI".
        assert "tk\\-ABCDEFGHI" in text
        assert "5.0" in text
        assert "3" in text
        assert "rpc timeout" in text
        assert "pending" in text

    def test_format_redeem_failed_truncates_long_error(self) -> None:
        text = _format_redeem_failed(
            {
                "leg_id": 1,
                "position_id": 1,
                "token_id": "tk",
                "shares": 1.0,
                "attempts": 1,
                "last_error": "x" * 500,
            }
        )
        # Long error is truncated to 120 chars.
        assert "x" * 120 in text
        assert "x" * 200 not in text


# ---------------------------------------------------------------------------
# Lifecycle: subscription count grows with the new event types
# ---------------------------------------------------------------------------


class TestSubscriptionCount:
    async def test_subscribes_to_all_event_types(self) -> None:
        notifier = TelegramNotifier(_make_bot())
        await _start_and_wait(notifier)
        try:
            # Position lifecycle (5) + city-discovery skip alerts (4).
            assert len(notifier._listeners) == 9
        finally:
            await notifier.stop()

    async def test_stop_unsubscribes_all(self) -> None:
        notifier = TelegramNotifier(_make_bot())
        await _start_and_wait(notifier)
        await notifier.stop()
        assert notifier._listeners == []
        for event_type in [
            EventType.POSITION_OPENED,
            EventType.POSITION_CLOSED,
            EventType.POSITION_RESOLVED,
            EventType.POSITION_RESOLUTION_UNKNOWN,
            EventType.POSITION_REDEEM_FAILED,
            EventType.SETTLEMENT_UNAVAILABLE,
            EventType.STATION_UNMAPPED,
            EventType.STATION_CONFLICT,
            EventType.CITY_UNKNOWN,
        ]:
            assert len(notifier._bus.subscribers(event_type)) == 0
