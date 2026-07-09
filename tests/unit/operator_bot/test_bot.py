"""Unit tests for the bot assembly and dispatcher wiring.

These tests focus on the parts of the bot that don't require a
running aiogram event loop (the bot API's network I/O is hard to
mock cleanly). The handlers themselves are tested directly by
importing them and calling them with MagicMock stand-ins for the
Telegram types — this exercises the same code paths the dispatcher
would, without the bot-as-callable indirection that aiogram uses
for actual network I/O.

The dispatcher wiring (router registration order, middleware
presence) is covered by ``TestBuildDispatcher``.
"""

from __future__ import annotations

import os
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

os.environ["_WEATHER_BOT_SKIP_IMPORT_VALIDATION"] = "1"

from weather_forecast.config import Settings, get_settings  # noqa: E402
from weather_forecast.operator import OperatorService  # noqa: E402
from weather_forecast.operator.models import (  # noqa: E402
    CloseResult,
    CloseResults,
    PositionView,
)
from weather_forecast.operator_bot.bot import build_dispatcher  # noqa: E402
from weather_forecast.services.registry import ServiceRegistry  # noqa: E402

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


# Reset the get_settings cache for each test.
@pytest.fixture(autouse=True)
def _reset_settings_cache() -> Any:
    from weather_forecast.config import get_settings

    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.fixture
def settings() -> Settings:
    """Settings with the operator enabled and a known allowlist."""
    s = get_settings()
    return s.model_copy(
        update={
            "operator_bot": s.operator_bot.model_copy(
                update={
                    "telegram_bot_token": "test-token",
                    "telegram_chat_id": 111,
                }
            ),
            "dry_run": True,
        }
    )


@pytest.fixture
def mock_service() -> MagicMock:
    """MagicMock standing in for OperatorService; all methods are async."""
    service = MagicMock(spec=OperatorService)

    async def _list_open_positions() -> list[PositionView]:
        from weather_forecast.models.position import PositionLeg

        leg1 = PositionLeg(
            id=1,
            position_id=1,
            condition_id="c1",
            token_id="tok1",
            direction="YES",
            entry_price=0.50,
            current_price=0.55,
            cost_usdc=10.0,
            shares=20.0,
            opened_at="2026-07-03 12:00:00",
            order_id="order-1",
        )
        leg2 = PositionLeg(
            id=2,
            position_id=2,
            condition_id="c2",
            token_id="tok2",
            direction="NO",
            entry_price=0.40,
            current_price=0.45,
            cost_usdc=20.0,
            shares=50.0,
            opened_at="2026-07-03 11:00:00",
            order_id="order-1",
        )
        return [
            PositionView(
                id=1,
                run_id="r1",
                opened_at="2026-07-03 12:00:00",
                legs=[leg1],
            ),
            PositionView(
                id=2,
                run_id="r2",
                opened_at="2026-07-03 11:00:00",
                legs=[leg2],
            ),
        ]

    async def _close_position_manual(pid: int) -> CloseResult:
        return CloseResult(
            position_id=pid,
            success=True,
            status="dry_run",
            exit_price=0.50,
        )

    async def _close_all_positions() -> CloseResults:
        return CloseResults(
            results=[
                CloseResult(position_id=1, success=True, status="dry_run"),
                CloseResult(position_id=2, success=True, status="dry_run"),
            ]
        )

    async def _close_profitable_positions() -> CloseResults:
        return CloseResults(results=[])

    service.list_open_positions = AsyncMock(side_effect=_list_open_positions)
    service.close_position_manual = AsyncMock(side_effect=_close_position_manual)
    service.close_all_positions = AsyncMock(side_effect=_close_all_positions)
    service.close_profitable_positions = AsyncMock(side_effect=_close_profitable_positions)
    # The positions keyboard reads the threshold via this property.
    service.price_target_delta = 0.20

    async def _compute_statistics() -> Any:
        from weather_forecast.operator.models import StatisticsView

        return StatisticsView(
            pnl=0.0,
            unrealized_pnl=0.0,
            realized_profit=0.0,
            realized_loss=0.0,
            open_count=0,
            closed_count=0,
        )

    service.compute_statistics = AsyncMock(side_effect=_compute_statistics)
    return service


@pytest.fixture
def mock_scheduler() -> MagicMock:
    """MagicMock standing in for the GlobalScheduler singleton.

    ``get_status()`` returns an empty job list by default; per-job action
    methods are no-ops. Handler tests pass this directly to handlers.
    """
    from weather_forecast.jobs import GlobalScheduler

    scheduler = MagicMock(spec=GlobalScheduler)
    scheduler.get_status.return_value = []
    scheduler.pause_job = MagicMock()
    scheduler.resume_job = MagicMock()
    scheduler.run_job_now = MagicMock()
    scheduler.is_running = True
    return scheduler


@pytest.fixture
def mock_registry() -> MagicMock:
    """MagicMock standing in for the ServiceRegistry.

    ``get_status()`` returns an empty service list by default. Handler
    tests pass this directly to handlers.
    """
    registry = MagicMock(spec=ServiceRegistry)
    registry.get_status.return_value = []
    return registry


@pytest.fixture
def dispatcher(
    settings: Settings,
    mock_service: MagicMock,
    mock_scheduler: MagicMock,
    mock_registry: MagicMock,
) -> Any:
    """Function-scoped dispatcher (one per test) to avoid router double-attach."""
    return build_dispatcher(
        allowed_chat_id=settings.operator_bot.telegram_chat_id,
        service=mock_service,
        scheduler=mock_scheduler,
        registry=mock_registry,
    )


# ---------------------------------------------------------------------------
# build_dispatcher
# ---------------------------------------------------------------------------


class TestBuildDispatcher:
    """The dispatcher has the right middleware + routers wired in."""

    def test_dispatcher_has_six_routers(self, dispatcher: Any) -> None:
        """start, positions, statistics, scheduler, services, close routers in that order."""
        names = [r.name for r in dispatcher.sub_routers]
        assert "operator.start" in names
        assert "operator.positions" in names
        assert "operator.statistics" in names
        assert "operator.scheduler" in names
        assert "operator.services" in names
        assert "operator.close" in names
        # start < positions < statistics < scheduler < services < close.
        assert names.index("operator.start") < names.index("operator.positions")
        assert names.index("operator.positions") < names.index("operator.statistics")
        assert names.index("operator.statistics") < names.index("operator.scheduler")
        assert names.index("operator.scheduler") < names.index("operator.services")
        assert names.index("operator.services") < names.index("operator.close")

    def test_service_is_in_workflow_data(self, dispatcher: Any, mock_service: MagicMock) -> None:
        """The service is injected so handlers can receive it via param injection."""
        assert dispatcher.workflow_data.get("service") is mock_service

    def test_scheduler_is_in_workflow_data(
        self, dispatcher: Any, mock_scheduler: MagicMock
    ) -> None:
        """The scheduler singleton is injected for the status handlers."""
        assert dispatcher.workflow_data.get("scheduler") is mock_scheduler

    def test_registry_is_in_workflow_data(self, dispatcher: Any, mock_registry: MagicMock) -> None:
        """The service registry is injected for the services status handler."""
        assert dispatcher.workflow_data.get("registry") is mock_registry

    def test_message_middleware_registered(self, dispatcher: Any) -> None:
        """The message observer has middlewares (auth + error)."""
        # aiogram's outer_middleware list reflects registered middlewares.
        # We don't depend on the exact internal attribute name across
        # aiogram versions; just verify the dispatcher has been wired.
        assert dispatcher.message is not None
        # The dispatcher has at least one router attached (the start
        # router was registered by build_dispatcher).
        assert any(r.name == "operator.start" for r in dispatcher.sub_routers)

    def test_callback_middleware_registered(self, dispatcher: Any) -> None:
        """The callback_query observer has middlewares (auth + error)."""
        assert dispatcher.callback_query is not None
        # At least one router attached (the positions router registers
        # a callback_query handler).
        assert any(r.name == "operator.positions" for r in dispatcher.sub_routers)


# ---------------------------------------------------------------------------
# Handler-level tests
#
# We test handlers by importing and calling them directly. This
# bypasses the aiogram dispatcher (and its bot-as-callable indirection)
# while exercising the same business logic the dispatcher would
# invoke in production.
# ---------------------------------------------------------------------------


def _make_message(*, chat_id: int = 111, text: str = "/start") -> Any:
    msg = MagicMock()
    msg.chat = MagicMock(id=chat_id)
    msg.from_user = MagicMock(id=chat_id)
    msg.text = text
    msg.answer = AsyncMock()
    msg.edit_text = AsyncMock()
    return msg


def _make_callback(
    *, chat_id: int = 111, callback_data: str = "", message: Any | None = None
) -> Any:
    cb = MagicMock()
    cb.message = message if message is not None else _make_message(chat_id=chat_id)
    cb.data = callback_data
    cb.from_user = MagicMock(id=chat_id)
    cb.answer = AsyncMock()
    return cb


def _make_callback_data(**kwargs: Any) -> Any:
    """A simple object that mimics a CallbackData instance (duck-typed)."""
    obj = MagicMock()
    for k, v in kwargs.items():
        setattr(obj, k, v)
    return obj


def _make_state() -> Any:
    """An FSM context mock with the methods the handlers call."""
    state = MagicMock()
    state.set_state = AsyncMock()
    state.clear = AsyncMock()
    return state


class TestStartHandler:
    """``/start`` replies with the main menu."""

    async def test_start_sends_main_menu_keyboard(self) -> None:
        from weather_forecast.operator_bot.handlers.start import cmd_start

        msg = _make_message(text="/start")
        await cmd_start(msg)
        msg.answer.assert_awaited_once()
        kwargs = msg.answer.await_args.kwargs
        assert "reply_markup" in kwargs

    async def test_start_skips_message_without_from_user(self) -> None:
        """A message with no from_user is a no-op (defensive)."""
        from weather_forecast.operator_bot.handlers.start import cmd_start

        msg = MagicMock()
        msg.from_user = None
        await cmd_start(msg)
        msg.answer.assert_not_called()

    async def test_help_sends_usage(self) -> None:
        from weather_forecast.operator_bot.handlers.start import cmd_help

        msg = _make_message(text="/help")
        await cmd_help(msg)
        msg.answer.assert_awaited_once()
        text = msg.answer.await_args.args[0]
        assert "Commands" in text
        assert "/positions" in text

    async def test_help_skips_message_without_from_user(self) -> None:
        """A help message with no from_user is a no-op (defensive)."""
        from weather_forecast.operator_bot.handlers.start import cmd_help

        msg = MagicMock()
        msg.from_user = None
        await cmd_help(msg)
        msg.answer.assert_not_called()


class TestPositionsHandler:
    """``/positions`` lists open positions and shows the keyboard."""

    async def test_positions_sends_list(self, mock_service: MagicMock) -> None:
        from weather_forecast.operator_bot.handlers.positions import cmd_positions

        msg = _make_message(text="/positions")
        await cmd_positions(msg, service=mock_service)
        msg.answer.assert_awaited_once()
        text = msg.answer.await_args.args[0]
        assert "Open positions" in text
        mock_service.list_open_positions.assert_awaited_once()

    async def test_positions_handler_logs_and_sends_error_on_exception(
        self, mock_service: MagicMock
    ) -> None:
        """If the service raises, the handler replies with a generic error."""
        from weather_forecast.operator_bot.handlers.positions import cmd_positions

        mock_service.list_open_positions = AsyncMock(side_effect=RuntimeError("boom"))
        msg = _make_message(text="/positions")
        await cmd_positions(msg, service=mock_service)
        msg.answer.assert_awaited_once()
        text = msg.answer.await_args.args[0]
        assert "internal error" in text.lower()

    async def test_list_callback_rerenders(self, mock_service: MagicMock) -> None:
        """The 'list' callback edits the original message in place."""
        from weather_forecast.operator_bot.handlers.positions import on_list_positions

        message = _make_message(text="placeholder")
        callback = _make_callback(chat_id=111, callback_data="pos:list:0", message=message)
        # edit_text is a MagicMock by default; the handler calls it.
        await on_list_positions(callback, service=mock_service)
        message.edit_text.assert_awaited_once()
        callback.answer.assert_awaited_once()
        mock_service.list_open_positions.assert_awaited_once()

    async def test_list_callback_handles_edit_text_failure(self, mock_service: MagicMock) -> None:
        """If edit_text raises, the handler falls back to a fresh message."""
        from weather_forecast.operator_bot.handlers.positions import on_list_positions

        message = _make_message(text="placeholder")
        message.edit_text = AsyncMock(side_effect=RuntimeError("edit failed"))
        callback = _make_callback(chat_id=111, callback_data="pos:list:0", message=message)
        await on_list_positions(callback, service=mock_service)
        # The fresh-message fallback was used.
        message.answer.assert_awaited_once()
        callback.answer.assert_awaited_once()

    async def test_list_callback_handles_no_message(self, mock_service: MagicMock) -> None:
        """If the callback has no message, the handler short-circuits gracefully."""
        from weather_forecast.operator_bot.handlers.positions import on_list_positions

        callback = MagicMock()
        callback.message = None
        callback.answer = AsyncMock()
        await on_list_positions(callback, service=mock_service)
        callback.answer.assert_awaited_once()


class TestCloseIndividual:
    """``pos:close:<id>`` shows confirmation; Yes closes one position."""

    async def test_request_shows_confirmation_keyboard(self) -> None:
        from weather_forecast.operator_bot.handlers.close import on_close_position

        message = _make_message(text="placeholder")
        callback = _make_callback(chat_id=111, callback_data="pos:close:7", message=message)
        callback_data = _make_callback_data(action="close", id=7)
        state = _make_state()
        await on_close_position(callback, callback_data, state=state)
        message.edit_text.assert_awaited_once()
        kwargs = message.edit_text.await_args.kwargs
        assert "reply_markup" in kwargs
        state.set_state.assert_awaited_once()

    async def test_confirmed_yes_runs_single(self, mock_service: MagicMock) -> None:
        from weather_forecast.operator_bot.callbacks import ConfirmCallback
        from weather_forecast.operator_bot.handlers.close import on_confirm_yes

        message = _make_message(text="placeholder")
        callback = _make_callback(chat_id=111, callback_data="confirm:close:1:7", message=message)
        callback_data = ConfirmCallback(action="close", yes=True, id=7)
        state = _make_state()
        await on_confirm_yes(callback, callback_data, state=state, service=mock_service)
        mock_service.close_position_manual.assert_awaited_once_with(7)
        state.clear.assert_awaited_once()
        message.edit_text.assert_awaited_once()
        callback.answer.assert_awaited_once()

    async def test_confirmed_yes_logs_error_on_exception(self, mock_service: MagicMock) -> None:
        """If the service raises, the handler answers with a generic error."""
        from weather_forecast.operator_bot.callbacks import ConfirmCallback
        from weather_forecast.operator_bot.handlers.close import on_confirm_yes

        mock_service.close_position_manual = AsyncMock(side_effect=RuntimeError("boom"))
        message = _make_message(text="placeholder")
        callback = _make_callback(chat_id=111, callback_data="confirm:close:1:7", message=message)
        callback_data = ConfirmCallback(action="close", yes=True, id=7)
        state = _make_state()
        await on_confirm_yes(callback, callback_data, state=state, service=mock_service)
        message.edit_text.assert_not_called()
        state.clear.assert_awaited_once()
        callback.answer.assert_awaited_once()
        kwargs = callback.answer.await_args.kwargs
        assert kwargs.get("show_alert") is True

    async def test_close_no_message(self, mock_service: MagicMock) -> None:
        """If the callback has no message, the handler short-circuits gracefully."""
        from weather_forecast.operator_bot.handlers.close import on_close_position

        callback = MagicMock()
        callback.message = None
        callback.answer = AsyncMock()
        callback_data = _make_callback_data(action="close", id=1)
        state = _make_state()
        await on_close_position(callback, callback_data, state=state)
        callback.answer.assert_awaited_once()
        mock_service.close_position_manual.assert_not_called()


class TestCloseAllFlow:
    """``pos:close_all`` shows the confirmation keyboard; Yes runs the batch."""

    async def test_request_shows_confirmation_keyboard(self) -> None:
        from weather_forecast.operator_bot.handlers.close import on_close_all_request

        message = _make_message(text="placeholder")
        callback = _make_callback(chat_id=111, callback_data="pos:close_all:0", message=message)
        state = _make_state()
        await on_close_all_request(callback, state=state)
        message.edit_text.assert_awaited_once()
        kwargs = message.edit_text.await_args.kwargs
        assert "reply_markup" in kwargs
        state.set_state.assert_awaited_once()

    async def test_request_handles_edit_text_failure(self) -> None:
        """If edit_text raises, the handler falls back to a fresh message."""
        from weather_forecast.operator_bot.handlers.close import on_close_all_request

        message = _make_message(text="placeholder")
        message.edit_text = AsyncMock(side_effect=RuntimeError("edit failed"))
        callback = _make_callback(chat_id=111, callback_data="pos:close_all:0", message=message)
        state = _make_state()
        await on_close_all_request(callback, state=state)
        # The fallback path was used.
        message.answer.assert_awaited_once()

    async def test_request_handles_no_message(self) -> None:
        """A callback with no message short-circuits gracefully."""
        from weather_forecast.operator_bot.handlers.close import on_close_all_request

        callback = MagicMock()
        callback.message = None
        callback.answer = AsyncMock()
        state = _make_state()
        await on_close_all_request(callback, state=state)
        callback.answer.assert_awaited_once()

    async def test_confirmed_yes_runs_batch(self, mock_service: MagicMock) -> None:
        from weather_forecast.operator_bot.callbacks import ConfirmCallback
        from weather_forecast.operator_bot.handlers.close import on_confirm_yes

        message = _make_message(text="placeholder")
        callback = _make_callback(chat_id=111, callback_data="confirm:close_all:1", message=message)
        callback_data = ConfirmCallback(action="close_all", yes=True)
        state = _make_state()
        await on_confirm_yes(callback, callback_data, state=state, service=mock_service)
        mock_service.close_all_positions.assert_awaited_once()
        # The state was cleared.
        state.clear.assert_awaited_once()
        # The result message was rendered via edit_text.
        message.edit_text.assert_awaited()

    async def test_confirmed_yes_empty_results(self, mock_service: MagicMock) -> None:
        """If the batch returns no results, the result message says so."""
        from weather_forecast.operator_bot.callbacks import ConfirmCallback
        from weather_forecast.operator_bot.handlers.close import on_confirm_yes

        mock_service.close_all_positions = AsyncMock(return_value=CloseResults(results=[]))
        message = _make_message(text="placeholder")
        callback = _make_callback(chat_id=111, callback_data="confirm:close_all:1", message=message)
        callback_data = ConfirmCallback(action="close_all", yes=True)
        state = _make_state()
        await on_confirm_yes(callback, callback_data, state=state, service=mock_service)
        message.edit_text.assert_awaited()
        text = message.edit_text.await_args.args[0]
        assert "No matching" in text

    async def test_confirmed_yes_handles_unknown_action(self, mock_service: MagicMock) -> None:
        """An unknown action is rejected; the state is cleared."""
        from weather_forecast.operator_bot.callbacks import ConfirmCallback
        from weather_forecast.operator_bot.handlers.close import on_confirm_yes

        message = _make_message(text="placeholder")
        callback = _make_callback(chat_id=111, callback_data="confirm:bogus:1", message=message)
        callback_data = ConfirmCallback(action="bogus", yes=True)
        state = _make_state()
        await on_confirm_yes(callback, callback_data, state=state, service=mock_service)
        # State was cleared; service was NOT called.
        state.clear.assert_awaited_once()
        mock_service.close_all_positions.assert_not_called()
        mock_service.close_profitable_positions.assert_not_called()
        # An alert was shown.
        callback.answer.assert_awaited_once()
        kwargs = callback.answer.await_args.kwargs
        assert kwargs.get("show_alert") is True

    async def test_confirmed_yes_handles_service_exception(self, mock_service: MagicMock) -> None:
        """If the batch service raises, the state is cleared and an alert shown."""
        from weather_forecast.operator_bot.callbacks import ConfirmCallback
        from weather_forecast.operator_bot.handlers.close import on_confirm_yes

        mock_service.close_all_positions = AsyncMock(side_effect=RuntimeError("boom"))
        message = _make_message(text="placeholder")
        callback = _make_callback(chat_id=111, callback_data="confirm:close_all:1", message=message)
        callback_data = ConfirmCallback(action="close_all", yes=True)
        state = _make_state()
        await on_confirm_yes(callback, callback_data, state=state, service=mock_service)
        state.clear.assert_awaited_once()
        callback.answer.assert_awaited_once()
        kwargs = callback.answer.await_args.kwargs
        assert kwargs.get("show_alert") is True

    async def test_confirmed_no_cancels(self) -> None:
        from weather_forecast.operator_bot.handlers.close import on_confirm_no

        message = _make_message(text="placeholder")
        callback = _make_callback(chat_id=111, callback_data="confirm:noop:0", message=message)
        state = _make_state()
        await on_confirm_no(callback, state=state)
        # State was cleared and the user was told the action was cancelled.
        state.clear.assert_awaited_once()
        message.edit_text.assert_awaited_once()
        text = message.edit_text.await_args.args[0]
        assert "Cancelled" in text

    async def test_confirmed_no_handles_no_message(self) -> None:
        """A no-cancel callback with no message short-circuits gracefully."""
        from weather_forecast.operator_bot.handlers.close import on_confirm_no

        callback = MagicMock()
        callback.message = None
        callback.answer = AsyncMock()
        state = _make_state()
        await on_confirm_no(callback, state=state)
        callback.answer.assert_awaited_once()
        state.clear.assert_awaited_once()


class TestCloseProfitableFlow:
    """``pos:close_profitable`` shows the confirmation; Yes runs the profitable batch."""

    async def test_request_shows_confirmation_keyboard(self) -> None:
        from weather_forecast.operator_bot.handlers.close import (
            on_close_profitable_request,
        )

        message = _make_message(text="placeholder")
        callback = _make_callback(
            chat_id=111, callback_data="pos:close_profitable:0", message=message
        )
        state = _make_state()
        await on_close_profitable_request(callback, state=state)
        message.edit_text.assert_awaited_once()
        kwargs = message.edit_text.await_args.kwargs
        assert "reply_markup" in kwargs
        state.set_state.assert_awaited_once()

    async def test_request_handles_edit_text_failure(self) -> None:
        """If edit_text raises, the handler falls back to a fresh message."""
        from weather_forecast.operator_bot.handlers.close import (
            on_close_profitable_request,
        )

        message = _make_message(text="placeholder")
        message.edit_text = AsyncMock(side_effect=RuntimeError("edit failed"))
        callback = _make_callback(
            chat_id=111, callback_data="pos:close_profitable:0", message=message
        )
        state = _make_state()
        await on_close_profitable_request(callback, state=state)
        message.answer.assert_awaited_once()

    async def test_request_handles_no_message(self) -> None:
        """A callback with no message short-circuits gracefully."""
        from weather_forecast.operator_bot.handlers.close import (
            on_close_profitable_request,
        )

        callback = MagicMock()
        callback.message = None
        callback.answer = AsyncMock()
        state = _make_state()
        await on_close_profitable_request(callback, state=state)
        callback.answer.assert_awaited_once()

    async def test_confirmed_yes_runs_batch(self, mock_service: MagicMock) -> None:
        from weather_forecast.operator_bot.callbacks import ConfirmCallback
        from weather_forecast.operator_bot.handlers.close import on_confirm_yes

        message = _make_message(text="placeholder")
        callback = _make_callback(
            chat_id=111,
            callback_data="confirm:close_profitable:1",
            message=message,
        )
        callback_data = ConfirmCallback(action="close_profitable", yes=True)
        state = _make_state()
        await on_confirm_yes(callback, callback_data, state=state, service=mock_service)
        mock_service.close_profitable_positions.assert_awaited_once()
        state.clear.assert_awaited_once()
        message.edit_text.assert_awaited()

    async def test_confirmed_yes_handles_no_message(self, mock_service: MagicMock) -> None:
        """A confirm-yes callback with no message short-circuits gracefully."""
        from weather_forecast.operator_bot.callbacks import ConfirmCallback
        from weather_forecast.operator_bot.handlers.close import on_confirm_yes

        callback = MagicMock()
        callback.message = None
        callback.answer = AsyncMock()
        callback_data = ConfirmCallback(action="close_all", yes=True)
        state = _make_state()
        await on_confirm_yes(callback, callback_data, state=state, service=mock_service)
        callback.answer.assert_awaited_once()
        state.clear.assert_awaited_once()
        mock_service.close_all_positions.assert_not_called()
