"""Unit tests for city/bias bootstrap in ``weather_forecast.main``."""

from __future__ import annotations

import os
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

os.environ["_WEATHER_BOT_SKIP_IMPORT_VALIDATION"] = "1"

from weather_forecast.jobs.scheduler import GlobalScheduler  # noqa: E402
from weather_forecast.jobs.job import JobResult  # noqa: E402
from weather_forecast.main import _maybe_trigger_city_discovery  # noqa: E402
from weather_forecast.services import ServiceRegistry  # noqa: E402


@pytest.mark.asyncio
async def test_bootstrap_skips_when_cities_and_bias_present() -> None:
    """No discovery run when both cities and bias_factors are populated."""
    scheduler = MagicMock(spec=GlobalScheduler)
    scheduler.run_job_now = AsyncMock()
    services = MagicMock(spec=ServiceRegistry)
    services.get.return_value = scheduler

    with (
        patch("weather_forecast.db.cities_crud.count_cities", return_value=3),
        patch("weather_forecast.engine.bias.count_bias_factors", return_value=6),
    ):
        await _maybe_trigger_city_discovery(services)

    scheduler.run_job_now.assert_not_awaited()


@pytest.mark.asyncio
async def test_bootstrap_runs_when_bias_empty_but_cities_exist() -> None:
    """Schema rebuild can leave cities without bias — rediscover to refill."""
    scheduler = MagicMock(spec=GlobalScheduler)
    scheduler.run_job_now = AsyncMock(
        return_value=JobResult(success=True, data={"cities_discovered": 3})
    )
    services = MagicMock(spec=ServiceRegistry)
    services.get.return_value = scheduler

    with (
        patch("weather_forecast.db.cities_crud.count_cities", return_value=3),
        patch("weather_forecast.engine.bias.count_bias_factors", return_value=0),
    ):
        await _maybe_trigger_city_discovery(services)

    scheduler.run_job_now.assert_awaited_once_with("city_discovery")


@pytest.mark.asyncio
async def test_bootstrap_runs_when_cities_empty() -> None:
    """Empty cities table still triggers discovery (original cold-start path)."""
    scheduler = MagicMock(spec=GlobalScheduler)
    scheduler.run_job_now = AsyncMock(
        return_value=JobResult(success=True, data={"cities_discovered": 5})
    )
    services = MagicMock(spec=ServiceRegistry)
    services.get.return_value = scheduler

    with (
        patch("weather_forecast.db.cities_crud.count_cities", return_value=0),
        patch("weather_forecast.engine.bias.count_bias_factors", return_value=0),
    ):
        await _maybe_trigger_city_discovery(services)

    scheduler.run_job_now.assert_awaited_once_with("city_discovery")
