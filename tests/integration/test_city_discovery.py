"""Integration test: CityDiscoveryJob end-to-end against live APIs."""

from __future__ import annotations

import os
from pathlib import Path

os.environ["_WEATHER_BOT_SKIP_IMPORT_VALIDATION"] = "1"

import pytest

from weather_forecast.city_registry import CityRegistry
from weather_forecast.config import get_settings
from weather_forecast.db.cities_crud import count_cities, list_active_cities
from weather_forecast.fetcher.gamma import GAMMA_API_BASE, GammaClient
from weather_forecast.fetcher.noaa import NOAA_DATA_URL, NoaaClient
from weather_forecast.fetcher.open_meteo import BASE_URL_ARCHIVE, OpenMeteoClient
from weather_forecast.fetcher.station_registry import known_icaos
from weather_forecast.jobs.city_discovery import CityDiscoveryJob, CityDiscoveryJobConfig
from weather_forecast.jobs.job import JobContext

from .conftest import skip_if_unreachable


@pytest.fixture
def memory_db(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Isolated SQLite database for discovery persistence."""
    db_file = tmp_path / "city_discovery_integration.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_file}")
    get_settings.cache_clear()


@pytest.mark.integration
@pytest.mark.asyncio
async def test_city_discovery_job_end_to_end(memory_db: None) -> None:
    """Discover cities from Gamma, persist registry, and recompute bias."""
    skip_if_unreachable(GAMMA_API_BASE, timeout=15.0)
    skip_if_unreachable(NOAA_DATA_URL, timeout=15.0)
    skip_if_unreachable(BASE_URL_ARCHIVE, timeout=15.0)

    settings = get_settings()
    registry = CityRegistry({})
    gamma = GammaClient(min_liquidity=settings.trading.min_liquidity)
    open_meteo = OpenMeteoClient(settings.open_meteo)
    noaa = NoaaClient(settings.noaa)

    job = CityDiscoveryJob(
        registry=registry,
        gamma=gamma,
        open_meteo=open_meteo,
        noaa=noaa,
        config=CityDiscoveryJobConfig(
            max_cities=3,
            historical_days=7,
            gamma_fetch_limit=200,
        ),
    )

    assert count_cities() == 0

    result = await job.execute(JobContext())

    assert result.success is True, result.error
    assert result.data is not None
    cities_discovered = int(result.data["cities_discovered"])
    assert cities_discovered >= 1
    assert count_cities() == cities_discovered

    active = list_active_cities()
    assert len(active) == cities_discovered
    for city_key, record in active.items():
        assert city_key
        assert record.station.icao in known_icaos()
        assert record.lat != 0.0 or record.lon != 0.0

    bias_results = result.data["bias"]
    assert isinstance(bias_results, list)
    assert len(bias_results) == cities_discovered
    assert any(entry.get("success") for entry in bias_results)

    if "london" in active:
        assert active["london"].station.icao == "EGLC"
