"""Unit tests for the process entry point (weather_forecast.main)."""

from __future__ import annotations

import os
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

os.environ["_WEATHER_BOT_SKIP_IMPORT_VALIDATION"] = "1"

import pytest  # noqa: E402

from weather_forecast.main import _run_operator_bot  # noqa: E402


def _settings() -> SimpleNamespace:
    """A minimal settings stand-in (only ``dry_run`` is read downstream)."""
    return SimpleNamespace(dry_run=True)


class TestRunOperatorBot:
    """Tests for the in-process operator bot runner."""

    async def test_start_and_stop_called(self) -> None:
        """On a normal run both ``start`` and ``stop`` are awaited."""
        with (
            patch("weather_forecast.operator_bot.OperatorBot") as mock_bot_cls,
            patch("weather_forecast.trader.clob.ClobClientWrapper"),
        ):
            bot = mock_bot_cls.return_value
            bot.start = AsyncMock()
            bot.stop = AsyncMock()
            await _run_operator_bot(_settings())

        bot.start.assert_awaited_once()
        bot.stop.assert_awaited_once()

    async def test_stop_called_on_start_failure(self) -> None:
        """``stop`` still runs (via ``finally``) if ``start`` raises."""
        with (
            patch("weather_forecast.operator_bot.OperatorBot") as mock_bot_cls,
            patch("weather_forecast.trader.clob.ClobClientWrapper"),
        ):
            bot = mock_bot_cls.return_value
            bot.start = AsyncMock(side_effect=RuntimeError("boom"))
            bot.stop = AsyncMock()
            with pytest.raises(RuntimeError):
                await _run_operator_bot(_settings())

        bot.stop.assert_awaited_once()
