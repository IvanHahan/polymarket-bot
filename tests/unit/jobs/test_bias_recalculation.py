"""Unit tests for BiasRecalculationJob."""

from __future__ import annotations

import contextlib
from datetime import date
from typing import Any
from unittest.mock import patch

import pytest

from weather_forecast.city_registry import CityRecord, CityRegistry, StationRecord
from weather_forecast.fetcher.noaa import NoaaClient
from weather_forecast.fetcher.open_meteo import OpenMeteoClient
from weather_forecast.jobs.bias_recalculation import (
    BiasRecalculationJob,
    BiasRecalculationJobConfig,
)
from weather_forecast.jobs.job import JobContext, JobResult, JobStatus, JobScheduleConfig
from weather_forecast.models.forecast import EnsembleForecast, Forecast, StationData


@pytest.fixture
def open_meteo() -> OpenMeteoClient:
    """A fresh OpenMeteoClient per test."""
    return OpenMeteoClient()


@pytest.fixture
def noaa() -> NoaaClient:
    """A fresh NoaaClient per test."""
    return NoaaClient()


@pytest.fixture
def mock_station_data() -> StationData:
    return StationData(
        station_id="037720099999",
        station_name="London Heathrow",
        dates=[date(2024, 6, 1)],
        temperatures=[22.5],
        source_url="https://example.com/station",
    )


@pytest.fixture
def mock_ensemble() -> EnsembleForecast:
    return EnsembleForecast(
        city="London",
        lat=51.5,
        lon=-0.13,
        model_forecasts={
            "best_match": Forecast(
                city="London",
                lat=51.5,
                lon=-0.13,
                model_name="best_match",
                temperatures=[22.0],
                dates=["2024-06-01"],
            ),
        },
    )


def _station() -> StationRecord:
    return StationRecord(icao="EGLL", name="London Heathrow", id="037720099999")


def _london_record(**overrides: Any) -> CityRecord:
    return CityRecord(
        name=overrides.get("name", "London"),
        lat=overrides.get("lat", 51.5),
        lon=overrides.get("lon", -0.13),
        station=_station(),
        active=overrides.get("active", True),
    )


def _registry_with(*records: tuple[str, CityRecord]) -> CityRegistry:
    return CityRegistry(dict(records))


def _make_job(
    registry: CityRegistry,
    open_meteo: OpenMeteoClient,
    noaa: NoaaClient,
    config: BiasRecalculationJobConfig | None = None,
) -> BiasRecalculationJob:
    return BiasRecalculationJob(
        registry=registry,
        open_meteo=open_meteo,
        noaa=noaa,
        config=config,
    )


class TestBiasRecalculationJobConstruction:
    """Tests for constructor and defaults."""

    def test_default_job_id(self, open_meteo: OpenMeteoClient, noaa: NoaaClient) -> None:
        job = _make_job(CityRegistry({}), open_meteo, noaa)
        assert job.job_id == "bias_recalculation"
        assert job.name == "Bias Recalculation"

    def test_default_schedule(self, open_meteo: OpenMeteoClient, noaa: NoaaClient) -> None:
        job = _make_job(CityRegistry({}), open_meteo, noaa)
        assert job.schedule.trigger_times == [(3, 0)]

    def test_custom_schedule(self, open_meteo: OpenMeteoClient, noaa: NoaaClient) -> None:
        config = BiasRecalculationJobConfig(
            schedule=JobScheduleConfig(frequency_hours=24, delay_minutes=30, start_hour=5)
        )
        job = _make_job(CityRegistry({}), open_meteo, noaa, config=config)
        assert job.schedule.trigger_times == [(5, 30)]

    def test_initial_status(self, open_meteo: OpenMeteoClient, noaa: NoaaClient) -> None:
        job = _make_job(CityRegistry({}), open_meteo, noaa)
        assert job.status == JobStatus.IDLE
        assert not job.is_paused

    def test_default_config(self, open_meteo: OpenMeteoClient, noaa: NoaaClient) -> None:
        job = _make_job(CityRegistry({}), open_meteo, noaa)
        assert job._config.historical_days == 60


class TestBiasRecalculationJobExecute:
    """Tests for execute() with mocked fetchers."""

    async def _run_job(
        self,
        registry: CityRegistry,
        open_meteo: OpenMeteoClient,
        noaa: NoaaClient,
        **mocks: Any,
    ) -> JobResult:
        job = _make_job(registry, open_meteo, noaa)

        async def fake_window(*args: Any, **kwargs: Any) -> tuple[date, date]:
            val = mocks.get("window_result")
            if isinstance(val, Exception):
                raise val
            if isinstance(val, tuple):
                return val
            return date(2025, 6, 25), date(2025, 8, 24)

        async def fake_station(*args: Any, **kwargs: Any) -> StationData:
            val = mocks.get("station_result")
            if isinstance(val, Exception):
                raise val
            return val

        async def fake_archive(*args: Any, **kwargs: Any) -> EnsembleForecast:
            val = mocks.get("archive_result")
            if isinstance(val, Exception):
                raise val
            return val

        window_patch = patch.object(noaa, "resolve_calibration_window", new=fake_window)
        station_patch = patch.object(noaa, "fetch_station_data_async", new=fake_station)
        archive_patch = patch.object(open_meteo, "fetch_historical_ensemble", new=fake_archive)
        with contextlib.ExitStack() as stack:
            stack.enter_context(window_patch)
            stack.enter_context(station_patch)
            stack.enter_context(archive_patch)
            if "bias_factors" in mocks:
                bias_patch = patch(
                    "weather_forecast.jobs.bias_recalculation.recalculate_bias_for_city",
                    return_value=mocks["bias_factors"],
                )
                stack.enter_context(bias_patch)
            return await job.execute(JobContext())

    async def test_no_active_cities(self, open_meteo: OpenMeteoClient, noaa: NoaaClient) -> None:
        reg = _registry_with(("london", _london_record(active=False)))
        job = _make_job(reg, open_meteo, noaa)
        result = await job.execute(JobContext())
        assert result.success
        assert result.data == {"cities": [], "total": 0}

    async def test_empty_registry(self, open_meteo: OpenMeteoClient, noaa: NoaaClient) -> None:
        result = await self._run_job(CityRegistry({}), open_meteo, noaa)
        assert result.success
        assert result.data == {"cities": [], "total": 0}

    async def test_all_cities_succeed(
        self,
        open_meteo: OpenMeteoClient,
        noaa: NoaaClient,
        mock_station_data: StationData,
        mock_ensemble: EnsembleForecast,
    ) -> None:
        reg = _registry_with(("london", _london_record()))
        result = await self._run_job(
            reg,
            open_meteo,
            noaa,
            station_result=mock_station_data,
            archive_result=mock_ensemble,
            bias_factors=[None],
        )
        assert result.success
        assert result.data["total"] == 1
        assert result.data["cities"][0]["city"] == "London"
        assert result.data["cities"][0]["success"] is True
        assert result.data["cities"][0]["factors_computed"] == 2

    async def test_station_failure_is_isolated(
        self,
        open_meteo: OpenMeteoClient,
        noaa: NoaaClient,
        mock_ensemble: EnsembleForecast,
    ) -> None:
        reg = _registry_with(("london", _london_record(name="London")))
        result = await self._run_job(
            reg,
            open_meteo,
            noaa,
            station_result=ValueError("NOAA API unavailable"),
            archive_result=mock_ensemble,
        )
        assert result.success is False
        assert result.data["cities"][0]["success"] is False
        assert "NOAA" in result.data["cities"][0]["error"]

    async def test_one_city_fails_others_succeed(
        self,
        open_meteo: OpenMeteoClient,
        noaa: NoaaClient,
        mock_station_data: StationData,
        mock_ensemble: EnsembleForecast,
    ) -> None:
        london = CityRecord(
            name="London",
            lat=51.5,
            lon=-0.13,
            station=StationRecord(icao="EGLL", name="London Heathrow", id="037720099999"),
            active=True,
        )
        new_york = CityRecord(
            name="New York",
            lat=40.71,
            lon=-74.01,
            station=StationRecord(icao="KJFK", name="JFK", id="74486094789"),
            active=True,
        )
        reg = _registry_with(("london", london), ("new_york", new_york))

        job = _make_job(reg, open_meteo, noaa)
        call_count = 0

        async def fake_window(*args: Any, **kwargs: Any) -> tuple[date, date]:
            return date(2025, 6, 25), date(2025, 8, 24)

        async def fake_station(*args: Any, **kwargs: Any) -> StationData:
            nonlocal call_count
            call_count += 1
            # First city runs HIGH then LOW (2 calls); second city fails.
            if call_count <= 2:
                return mock_station_data
            raise ValueError("NOAA API timeout")

        async def fake_archive(*args: Any, **kwargs: Any) -> EnsembleForecast:
            return mock_ensemble

        window_patch = patch.object(noaa, "resolve_calibration_window", new=fake_window)
        station_patch = patch.object(noaa, "fetch_station_data_async", new=fake_station)
        archive_patch = patch.object(open_meteo, "fetch_historical_ensemble", new=fake_archive)
        bias_patch = patch(
            "weather_forecast.jobs.bias_recalculation.recalculate_bias_for_city",
            return_value=[None],
        )

        with window_patch, station_patch, archive_patch, bias_patch:
            result = await job.execute(JobContext())

        assert result.success is True
        assert len(result.data["cities"]) == 2
        assert result.data["cities"][0]["success"] is True
        assert result.data["cities"][1]["success"] is False


class TestBiasRecalculationJobConfig:
    """Tests for the tuning config (city list is now on the registry)."""

    def test_default_historical_days(self) -> None:
        cfg = BiasRecalculationJobConfig()
        assert cfg.historical_days == 60

    def test_custom_historical_days(self) -> None:
        cfg = BiasRecalculationJobConfig(historical_days=30)
        assert cfg.historical_days == 30

    def test_historical_days_bounds(self) -> None:
        with pytest.raises(Exception):
            BiasRecalculationJobConfig(historical_days=0)
        with pytest.raises(Exception):
            BiasRecalculationJobConfig(historical_days=400)
