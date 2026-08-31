"""Unit tests for CityDiscoveryJob."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from weather_forecast.city_registry import CityRegistry
from weather_forecast.config import get_settings
from weather_forecast.db.cities_crud import count_cities, list_active_cities
from weather_forecast.events import EventType, get_bus
from weather_forecast.fetcher.gamma import GammaClient
from weather_forecast.jobs.city_discovery import CityDiscoveryJob, CityDiscoveryJobConfig
from weather_forecast.jobs.job import JobContext
from weather_forecast.models.weather_event import WeatherEvent, WeatherEventList

_FIXTURE = Path(__file__).resolve().parents[2] / "fixtures" / "gamma" / "london_high_temp.json"


@pytest.fixture
def memory_db(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    db_file = tmp_path / "test.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_file}")
    get_settings.cache_clear()


def _london_event() -> WeatherEvent:
    client = GammaClient(min_liquidity=0.0)
    raw = json.loads(_FIXTURE.read_text())
    return client._events_from_response([raw])[0]


@pytest.mark.asyncio
async def test_discovery_persists_city_and_recomputes_bias(memory_db: None) -> None:
    registry = CityRegistry({})
    gamma = MagicMock(spec=GammaClient)
    gamma.fetch_weather_events_async = AsyncMock(
        return_value=WeatherEventList(events=[_london_event()])
    )
    open_meteo = MagicMock()
    archive = MagicMock()
    archive.model_forecasts = {"best_match": MagicMock()}
    open_meteo.fetch_historical_ensemble = AsyncMock(return_value=archive)
    noaa = MagicMock()
    noaa.resolve_calibration_window = AsyncMock(
        return_value=(date(2025, 8, 17), date(2025, 8, 24))
    )
    noaa.fetch_station_data_async = AsyncMock(return_value=MagicMock())

    job = CityDiscoveryJob(
        registry=registry,
        gamma=gamma,
        open_meteo=open_meteo,
        noaa=noaa,
        config=CityDiscoveryJobConfig(max_cities=5, historical_days=7),
    )

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(
            "weather_forecast.jobs.city_discovery.recalculate_bias_for_city",
            lambda **_: [],
        )
        result = await job.execute(JobContext())

    assert result.success is True
    assert result.data is not None
    assert result.data["cities_discovered"] == 1
    assert count_cities() == 1
    cities = list_active_cities()
    assert "london" in cities
    assert cities["london"].station.icao == "EGLC"


@pytest.mark.asyncio
async def test_discovery_skips_unmapped_icao(memory_db: None) -> None:
    event = _london_event()
    assert event.settlement is not None
    bad_event = event.model_copy(
        update={
            "settlement": event.settlement.model_copy(update={"icao": "ZZZZ"}),
        }
    )
    registry = CityRegistry({})
    gamma = MagicMock(spec=GammaClient)
    gamma.fetch_weather_events_async = AsyncMock(
        return_value=WeatherEventList(events=[bad_event])
    )
    open_meteo = MagicMock()
    noaa = MagicMock()

    bus = get_bus()
    emitted: list[tuple[str, dict]] = []

    def capture(payload: dict) -> None:
        emitted.append((EventType.STATION_UNMAPPED, payload))

    bus.on(EventType.STATION_UNMAPPED, capture)

    job = CityDiscoveryJob(registry=registry, gamma=gamma, open_meteo=open_meteo, noaa=noaa)
    result = await job.execute(JobContext())

    assert result.data is not None
    assert result.data["cities_discovered"] == 0
    assert any(e[0] == EventType.STATION_UNMAPPED for e in emitted)


@pytest.mark.asyncio
async def test_discovery_detects_station_conflict(memory_db: None) -> None:
    london = _london_event()
    tokyo_fixture = json.loads(_FIXTURE.read_text())
    tokyo_fixture["title"] = "Highest temperature in London on July 10?"
    client = GammaClient(min_liquidity=0.0)
    conflict = client._events_from_response([tokyo_fixture])[0]
    assert conflict.settlement is not None
    conflict = conflict.model_copy(
        update={
            "settlement": conflict.settlement.model_copy(update={"icao": "EGLL"}),
        }
    )

    registry = CityRegistry({})
    gamma = MagicMock(spec=GammaClient)
    gamma.fetch_weather_events_async = AsyncMock(
        return_value=WeatherEventList(events=[london, conflict])
    )
    job = CityDiscoveryJob(
        registry=registry,
        gamma=gamma,
        open_meteo=MagicMock(),
        noaa=MagicMock(),
    )

    bus = get_bus()
    emitted: list[str] = []
    bus.on(EventType.STATION_CONFLICT, lambda p: emitted.append("conflict"))

    await job.execute(JobContext())
    assert emitted == ["conflict"]


@pytest.mark.asyncio
async def test_discovery_skips_city_denylist(memory_db: None) -> None:
    """Denylisted cities must not consume discovery slots."""
    london = _london_event()
    ankara_fixture = json.loads(_FIXTURE.read_text())
    ankara_fixture["title"] = "Highest temperature in Ankara on July 9?"
    ankara_fixture["description"] = london.settlement.resolution_source if london.settlement else ""
    client = GammaClient(min_liquidity=0.0)
    ankara_event = client._events_from_response([ankara_fixture])[0]
    assert ankara_event.settlement is not None
    ankara_event = ankara_event.model_copy(
        update={
            "city": "Ankara",
            "liquidity": 999_999.0,
            "settlement": ankara_event.settlement.model_copy(update={"icao": "LTAC"}),
        }
    )

    registry = CityRegistry({})
    gamma = MagicMock(spec=GammaClient)
    gamma.fetch_weather_events_async = AsyncMock(
        return_value=WeatherEventList(events=[ankara_event, london])
    )
    open_meteo = MagicMock()
    open_meteo.fetch_historical_ensemble = AsyncMock(
        return_value=MagicMock(model_forecasts={"best_match": MagicMock()})
    )
    noaa = MagicMock()
    noaa.resolve_calibration_window = AsyncMock(
        return_value=(date(2025, 8, 17), date(2025, 8, 24))
    )
    noaa.fetch_station_data_async = AsyncMock(return_value=MagicMock())

    job = CityDiscoveryJob(
        registry=registry,
        gamma=gamma,
        open_meteo=open_meteo,
        noaa=noaa,
        config=CityDiscoveryJobConfig(max_cities=5, city_denylist=["ankara"]),
    )

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(
            "weather_forecast.jobs.city_discovery.recalculate_bias_for_city",
            lambda **_: [],
        )
        result = await job.execute(JobContext())

    assert result.data is not None
    assert result.data["cities_discovered"] == 1
    cities = list_active_cities()
    assert "london" in cities
    assert "ankara" not in cities
