"""Unit tests for BiasRecalculationJob."""

from __future__ import annotations

import contextlib
from datetime import date, timedelta
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest

from weather_forecast.jobs.bias_recalculation import BiasRecalculationJob
from weather_forecast.jobs.job import JobContext, JobResult, JobStatus, Schedule
from weather_forecast.models.forecast import EnsembleForecast, Forecast, StationData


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


class TestBiasRecalculationJobConstruction:
    """Tests for constructor and defaults."""

    def test_default_job_id(self) -> None:
        job = BiasRecalculationJob()
        assert job.job_id == "bias_recalculation"
        assert job.name == "Bias Recalculation"

    def test_default_schedule(self) -> None:
        job = BiasRecalculationJob()
        assert job.schedule.trigger_times == [(3, 0)]

    def test_custom_schedule(self) -> None:
        schedule = Schedule(trigger_times=[(5, 30)])
        job = BiasRecalculationJob(schedule=schedule)
        assert job.schedule.trigger_times == [(5, 30)]

    def test_initial_status(self) -> None:
        job = BiasRecalculationJob()
        assert job.status == JobStatus.IDLE
        assert not job.is_paused


class TestBiasRecalculationJobExecute:
    """Tests for execute() with mocked fetchers."""

    async def _run_job(self, cities: dict | None = None, **mocks: Any) -> JobResult:
        job = BiasRecalculationJob()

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

        cities_patch = patch(
            "weather_forecast.jobs.bias_recalculation.get_cities",
            return_value=cities or {},
        )
        station_patch = patch(
            "weather_forecast.jobs.bias_recalculation.fetch_station_data_async",
            new=fake_station,
        )
        archive_patch = patch(
            "weather_forecast.jobs.bias_recalculation.fetch_historical_ensemble",
            new=fake_archive,
        )
        with contextlib.ExitStack() as stack:
            stack.enter_context(cities_patch)
            stack.enter_context(station_patch)
            stack.enter_context(archive_patch)
            if "bias_factors" in mocks:
                bias_patch = patch(
                    "weather_forecast.jobs.bias_recalculation.recalculate_bias_for_city",
                    return_value=mocks["bias_factors"],
                )
                stack.enter_context(bias_patch)
            return await job.execute(JobContext())

    async def test_no_active_cities(self) -> None:
        result = await self._run_job({})
        assert result.success
        assert result.data == {"cities": [], "total": 0}

    def _active_city(self, **overrides: Any) -> dict:
        from types import SimpleNamespace

        station = SimpleNamespace(id="037720099999", name="London Heathrow")
        cfg = SimpleNamespace(
            name=overrides.get("name", "London"),
            lat=overrides.get("lat", 51.5),
            lon=overrides.get("lon", -0.13),
            station=station,
            active=True,
        )
        return {"london": cfg}

    async def test_all_cities_succeed(
        self, mock_station_data: StationData, mock_ensemble: EnsembleForecast
    ) -> None:
        result = await self._run_job(
            cities=self._active_city(),
            station_result=mock_station_data,
            archive_result=mock_ensemble,
            bias_factors=[None],
        )
        assert result.success
        assert result.data["total"] == 1
        assert result.data["cities"][0]["city"] == "London"
        assert result.data["cities"][0]["success"] is True
        assert result.data["cities"][0]["factors_computed"] == 1

    async def test_station_failure_is_isolated(self, mock_ensemble: EnsembleForecast) -> None:
        result = await self._run_job(
            cities=self._active_city(name="London"),
            station_result=ValueError("NOAA API unavailable"),
            archive_result=mock_ensemble,
        )
        assert result.success is False
        assert result.data["cities"][0]["success"] is False
        assert "NOAA" in result.data["cities"][0]["error"]

    async def test_one_city_fails_others_succeed(
        self, mock_station_data: StationData, mock_ensemble: EnsembleForecast
    ) -> None:
        from types import SimpleNamespace

        station_lon = SimpleNamespace(id="037720099999", name="London Heathrow")
        station_ny = SimpleNamespace(id="74486094789", name="JFK")
        cities = {
            "london": SimpleNamespace(
                name="London",
                lat=51.5,
                lon=-0.13,
                station=station_lon,
                active=True,
            ),
            "new_york": SimpleNamespace(
                name="New York",
                lat=40.71,
                lon=-74.01,
                station=station_ny,
                active=True,
            ),
        }

        job = BiasRecalculationJob()
        call_count = 0

        async def fake_station(*args: Any, **kwargs: Any) -> StationData:
            nonlocal call_count
            call_count += 1
            if call_count == 1:
                return mock_station_data
            raise ValueError("NOAA API timeout")

        async def fake_archive(*args: Any, **kwargs: Any) -> EnsembleForecast:
            return mock_ensemble

        cities_patch = patch(
            "weather_forecast.jobs.bias_recalculation.get_cities",
            return_value=cities,
        )
        station_patch = patch(
            "weather_forecast.jobs.bias_recalculation.fetch_station_data_async",
            new=fake_station,
        )
        archive_patch = patch(
            "weather_forecast.jobs.bias_recalculation.fetch_historical_ensemble",
            new=fake_archive,
        )
        bias_patch = patch(
            "weather_forecast.jobs.bias_recalculation.recalculate_bias_for_city",
            return_value=[None],
        )

        with cities_patch, station_patch, archive_patch, bias_patch:
            result = await job.execute(JobContext())

        assert result.success is True
        assert len(result.data["cities"]) == 2
        assert result.data["cities"][0]["success"] is True
        assert result.data["cities"][1]["success"] is False
        assert result.data["cities"][1]["error"] == "NOAA API timeout"
