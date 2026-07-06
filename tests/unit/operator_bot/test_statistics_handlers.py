"""Handler-level tests for the statistics view.

The handler is tested by importing it and calling it directly with
MagicMock stand-ins for the Telegram types (the same approach used in
``test_services_handlers.py``). The :class:`OperatorService` is a
``MagicMock(spec=OperatorService)`` so we can stub
``compute_statistics()`` to return a deterministic
:class:`StatisticsView`.
"""

from __future__ import annotations

import os
from typing import Any
from unittest.mock import AsyncMock, MagicMock

os.environ["_WEATHER_BOT_SKIP_IMPORT_VALIDATION"] = "1"

from weather_forecast.operator import OperatorService  # noqa: E402
from weather_forecast.operator.models import StatisticsView  # noqa: E402

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

_UNSET = object()


def _make_message() -> Any:
    msg = MagicMock()
    msg.answer = AsyncMock()
    msg.edit_text = AsyncMock()
    return msg


def _make_callback(*, message: Any = _UNSET) -> Any:
    cb = MagicMock()
    if message is _UNSET:
        cb.message = _make_message()
    else:
        cb.message = message
    cb.from_user = MagicMock(id=111)
    cb.answer = AsyncMock()
    return cb


def _stats_view(
    *,
    pnl: float = 0.0,
    unrealized_pnl: float = 0.0,
    realized_profit: float = 0.0,
    realized_loss: float = 0.0,
    open_count: int = 0,
    closed_count: int = 0,
) -> StatisticsView:
    return StatisticsView(
        pnl=pnl,
        unrealized_pnl=unrealized_pnl,
        realized_profit=realized_profit,
        realized_loss=realized_loss,
        open_count=open_count,
        closed_count=closed_count,
    )


def _make_service(view: StatisticsView | None = None) -> Any:
    """A MagicMock OperatorService whose ``compute_statistics`` is async."""
    service = MagicMock(spec=OperatorService)

    async def _compute_statistics() -> StatisticsView:
        return view if view is not None else _stats_view()

    service.compute_statistics = AsyncMock(side_effect=_compute_statistics)
    return service


# ---------------------------------------------------------------------------
# Statistics view
# ---------------------------------------------------------------------------


class TestStatisticsView:
    """``stats:view`` renders the P&L summary and reads compute_statistics()."""

    async def test_renders_stats(self) -> None:
        from weather_forecast.operator_bot.handlers.statistics import on_statistics_view

        service = _make_service(_stats_view(pnl=12.50, realized_profit=12.50, closed_count=1))
        callback = _make_callback()
        await on_statistics_view(callback, service=service)
        service.compute_statistics.assert_awaited_once()
        callback.message.edit_text.assert_awaited_once()
        args = callback.message.edit_text.await_args.args
        assert "Statistics" in args[0]
        assert "+$12.50" in args[0]
        callback.answer.assert_awaited_once()

    async def test_refresh_recomputes(self) -> None:
        """Refresh == re-invoking the handler; compute_statistics is called again."""
        from weather_forecast.operator_bot.handlers.statistics import on_statistics_view

        service = _make_service()
        callback = _make_callback()
        await on_statistics_view(callback, service=service)
        await on_statistics_view(callback, service=service)
        assert service.compute_statistics.await_count == 2

    async def test_compute_failure_shows_alert(self) -> None:
        from weather_forecast.operator_bot.handlers.statistics import on_statistics_view

        service = _make_service()
        service.compute_statistics = AsyncMock(side_effect=RuntimeError("boom"))
        callback = _make_callback()
        await on_statistics_view(callback, service=service)
        callback.answer.assert_awaited_once()
        kwargs = callback.answer.await_args.kwargs
        assert kwargs.get("show_alert") is True
        callback.message.edit_text.assert_not_called()

    async def test_no_message_short_circuits(self) -> None:
        from weather_forecast.operator_bot.handlers.statistics import on_statistics_view

        service = _make_service()
        callback = _make_callback(message=None)
        await on_statistics_view(callback, service=service)
        callback.answer.assert_awaited_once()
        service.compute_statistics.assert_not_called()

    async def test_edit_falls_back_to_fresh_message(self) -> None:
        """If edit_text raises, the handler sends a fresh message."""
        from weather_forecast.operator_bot.handlers.statistics import on_statistics_view

        message = _make_message()
        message.edit_text = AsyncMock(side_effect=RuntimeError("edit failed"))
        callback = _make_callback(message=message)
        await on_statistics_view(callback, service=_make_service())
        message.answer.assert_awaited_once()

    async def test_empty_db_still_renders(self) -> None:
        """A zero-everything view still produces a readable message."""
        from weather_forecast.operator_bot.handlers.statistics import on_statistics_view

        service = _make_service(_stats_view())
        callback = _make_callback()
        await on_statistics_view(callback, service=service)
        callback.message.edit_text.assert_awaited_once()
        args = callback.message.edit_text.await_args.args
        assert "PnL" in args[0]
        assert "$0.00" in args[0]
        assert "0 open positions" in args[0]


# ---------------------------------------------------------------------------
# Router registration
# ---------------------------------------------------------------------------


class TestBuildStatisticsRouter:
    """``build_statistics_router()`` returns a router named ``operator.statistics``."""

    def test_router_name(self) -> None:
        from weather_forecast.operator_bot.handlers.statistics import build_statistics_router

        router = build_statistics_router()
        assert router.name == "operator.statistics"
