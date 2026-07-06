"""Integration tests for the Open-Meteo API client.

These tests hit the real Open-Meteo endpoints to verify that our parsing
and model logic works against the actual API responses.
"""

from __future__ import annotations

import httpx
import pytest

from weather_forecast.fetcher.open_meteo import BASE_URL_FORECAST, OpenMeteoClient
from weather_forecast.models.forecast import EnsembleForecast, Forecast

from .conftest import skip_if_unreachable

# London coordinates
LONDON_LAT = 51.5074
LONDON_LON = -0.1278
LONDON_CITY = "London"

# Sanity bounds for temperatures in Celsius
MIN_SANE_TEMP = -50.0
MAX_SANE_TEMP = 60.0


@pytest.fixture
def client() -> OpenMeteoClient:
    """A fresh client per test (no shared cache)."""
    return OpenMeteoClient()


@pytest.mark.integration
async def test_fetch_single_model_returns_valid_forecast(client: OpenMeteoClient) -> None:
    """``fetch_single_model`` for London should return a valid Forecast model."""
    skip_if_unreachable(BASE_URL_FORECAST, timeout=10.0)

    async with httpx.AsyncClient() as http:
        forecast = await client.fetch_single_model(
            client=http,
            city=LONDON_CITY,
            lat=LONDON_LAT,
            lon=LONDON_LON,
            model="best_match",
            days=2,
        )

    assert isinstance(forecast, Forecast)
    assert forecast.city == LONDON_CITY
    assert forecast.lat == pytest.approx(LONDON_LAT, abs=0.001)
    assert forecast.lon == pytest.approx(LONDON_LON, abs=0.001)
    assert forecast.model_name == "best_match"
    assert len(forecast.temperatures) > 0
    assert len(forecast.dates) > 0
    assert len(forecast.temperatures) == len(forecast.dates)


@pytest.mark.integration
async def test_fetch_ensemble_returns_multiple_models(client: OpenMeteoClient) -> None:
    """``fetch_ensemble`` should return an EnsembleForecast with multiple models."""
    skip_if_unreachable(BASE_URL_FORECAST, timeout=10.0)

    async with httpx.AsyncClient() as http:
        ensemble = await client.fetch_ensemble(
            client=http,
            city=LONDON_CITY,
            lat=LONDON_LAT,
            lon=LONDON_LON,
            models=["best_match", "ecmwf", "gfs"],
            days=2,
        )

    assert isinstance(ensemble, EnsembleForecast)
    assert ensemble.city == LONDON_CITY
    assert len(ensemble.model_forecasts) >= 1

    for model_name, forecast in ensemble.model_forecasts.items():
        assert isinstance(forecast, Forecast)
        assert forecast.model_name == model_name
        assert len(forecast.temperatures) > 0
        assert len(forecast.dates) > 0
        assert len(forecast.temperatures) == len(forecast.dates)


@pytest.mark.integration
async def test_temperatures_are_within_sane_bounds(client: OpenMeteoClient) -> None:
    """All returned temperatures should be within physically plausible bounds."""
    skip_if_unreachable(BASE_URL_FORECAST, timeout=10.0)

    async with httpx.AsyncClient() as http:
        ensemble = await client.fetch_ensemble(
            client=http,
            city=LONDON_CITY,
            lat=LONDON_LAT,
            lon=LONDON_LON,
            models=["best_match", "ecmwf", "gfs"],
            days=2,
        )

    for forecast in ensemble.model_forecasts.values():
        for temp in forecast.temperatures:
            assert MIN_SANE_TEMP <= temp <= MAX_SANE_TEMP, (
                f"Temperature {temp}°C for {forecast.model_name} is outside "
                f"sane bounds [{MIN_SANE_TEMP}, {MAX_SANE_TEMP}]"
            )
