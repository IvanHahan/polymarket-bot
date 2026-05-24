"""Unit tests for the Open-Meteo fetcher module."""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import patch

import httpx
import pytest
import respx

from weather_forecast.fetcher.open_meteo import (
    CACHE_DIR,
    OpenMeteoError,
    OpenMeteoHTTPError,
    OpenMeteoParseError,
    OpenMeteoRetryExhaustedError,
    _cache_key,
    _cache_path,
    _is_cache_valid,
    _read_cache,
    _write_cache,
    clear_cache,
    fetch_ensemble,
    fetch_single_model,
)
from weather_forecast.models.forecast import EnsembleForecast, Forecast

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def best_match_response() -> dict[str, Any]:
    """Return a sample Open-Meteo best_match forecast response."""
    return {
        "latitude": 51.5074,
        "longitude": -0.1278,
        "daily": {
            "time": ["2026-05-24", "2026-05-25"],
            "temperature_2m_max": [18.5, 21.3],
        },
    }


@pytest.fixture
def ecmwf_response() -> dict[str, Any]:
    """Return a sample Open-Meteo ECMWF hourly response."""
    return {
        "latitude": 51.5074,
        "longitude": -0.1278,
        "hourly": {
            "time": [
                "2026-05-24T00:00",
                "2026-05-24T06:00",
                "2026-05-24T12:00",
                "2026-05-24T18:00",
                "2026-05-25T00:00",
                "2026-05-25T06:00",
                "2026-05-25T12:00",
                "2026-05-25T18:00",
            ],
            "temperature_2m": [12.0, 15.5, 18.0, 16.0, 14.0, 17.0, 21.0, 19.5],
        },
    }


@pytest.fixture
def gfs_response() -> dict[str, Any]:
    """Return a sample Open-Meteo GFS hourly response."""
    return {
        "latitude": 51.5074,
        "longitude": -0.1278,
        "hourly": {
            "time": [
                "2026-05-24T00:00",
                "2026-05-24T06:00",
                "2026-05-24T12:00",
                "2026-05-24T18:00",
                "2026-05-25T00:00",
                "2026-05-25T06:00",
                "2026-05-25T12:00",
                "2026-05-25T18:00",
            ],
            "temperature_2m_max": [14.0, 16.0, 19.0, 17.5, 15.0, 18.0, 22.0, 20.0],
        },
    }


@pytest.fixture
def clear_forecast_cache() -> None:
    """Remove all cached forecast files before and after each test."""
    clear_cache()
    yield
    clear_cache()


# ---------------------------------------------------------------------------
# Cache helper tests
# ---------------------------------------------------------------------------


class TestCacheHelpers:
    """Tests for internal cache helper functions."""

    def test_cache_key_deterministic(self) -> None:
        """Cache keys must be deterministic for the same inputs."""
        key1 = _cache_key(51.5074, -0.1278, "best_match", 2)
        key2 = _cache_key(51.5074, -0.1278, "best_match", 2)
        assert key1 == key2
        assert len(key1) == 16

    def test_cache_key_different_inputs(self) -> None:
        """Cache keys must differ for different inputs."""
        key1 = _cache_key(51.5074, -0.1278, "best_match", 2)
        key2 = _cache_key(51.5074, -0.1278, "ecmwf", 2)
        key3 = _cache_key(51.5074, -0.1278, "best_match", 3)
        assert key1 != key2
        assert key1 != key3

    def test_cache_path(self) -> None:
        """Cache path must be inside CACHE_DIR with .json extension."""
        path = _cache_path(51.5074, -0.1278, "best_match", 2)
        assert path.parent == CACHE_DIR
        assert path.suffix == ".json"

    def test_is_cache_valid_missing_file(self) -> None:
        """A missing cache file is not valid."""
        path = Path("/nonexistent/cache/file.json")
        assert _is_cache_valid(path) is False

    def test_is_cache_valid_fresh_file(self, tmp_path: Path) -> None:
        """A recently created cache file is valid."""
        path = tmp_path / "test.json"
        path.write_text('{"test": true}')
        assert _is_cache_valid(path, ttl_hours=6) is True

    def test_is_cache_valid_expired_file(self, tmp_path: Path) -> None:
        """An old cache file is not valid."""
        path = tmp_path / "test.json"
        path.write_text('{"test": true}')
        # Mock the file mtime to be in the past
        old_time = (datetime.now(UTC) - timedelta(hours=10)).timestamp()
        os.utime(path, (old_time, old_time))
        assert _is_cache_valid(path, ttl_hours=6) is False

    def test_read_cache_valid(self, tmp_path: Path) -> None:
        """Reading a valid cache file returns parsed JSON."""
        path = tmp_path / "test.json"
        data = {"city": "London", "temp": 18.5}
        path.write_text(json.dumps(data))
        result = _read_cache(path)
        assert result == data

    def test_read_cache_missing(self, tmp_path: Path) -> None:
        """Reading a missing cache file returns None."""
        path = tmp_path / "missing.json"
        assert _read_cache(path) is None

    def test_read_cache_corrupt(self, tmp_path: Path) -> None:
        """Reading a corrupt cache file returns None."""
        path = tmp_path / "bad.json"
        path.write_text("not json")
        assert _read_cache(path) is None

    def test_write_cache(self, tmp_path: Path) -> None:
        """Writing cache creates the file and stores JSON."""
        path = tmp_path / "subdir" / "test.json"
        data = {"city": "London", "temp": 18.5}
        _write_cache(path, data)
        assert path.exists()
        assert json.loads(path.read_text()) == data

    def test_clear_cache_all(self, tmp_path: Path) -> None:
        """clear_cache removes all JSON files in the cache directory."""
        with patch("weather_forecast.fetcher.open_meteo.CACHE_DIR", tmp_path):
            (tmp_path / "a.json").write_text("{}")
            (tmp_path / "b.json").write_text("{}")
            removed = clear_cache()
            assert removed == 2
            assert not any(tmp_path.glob("*.json"))


# ---------------------------------------------------------------------------
# fetch_single_model — best_match
# ---------------------------------------------------------------------------


class TestFetchSingleModelBestMatch:
    """Tests for fetching the best_match forecast model."""

    @respx.mock
    async def test_fetch_best_match_success(
        self,
        best_match_response: dict[str, Any],
    ) -> None:
        """Successfully fetch and parse a best_match forecast."""
        route = respx.get("https://api.open-meteo.com/v1/forecast").mock(
            return_value=httpx.Response(200, json=best_match_response)
        )

        async with httpx.AsyncClient() as client:
            forecast = await fetch_single_model(
                client, "London", 51.5074, -0.1278, "best_match", use_cache=False
            )

        assert isinstance(forecast, Forecast)
        assert forecast.city == "London"
        assert forecast.lat == 51.5074
        assert forecast.lon == -0.1278
        assert forecast.model_name == "best_match"
        assert forecast.temperatures == [18.5, 21.3]
        assert forecast.dates == ["2026-05-24", "2026-05-25"]
        assert route.called

    @respx.mock
    async def test_fetch_best_match_with_cache(
        self,
        best_match_response: dict[str, Any],
        clear_forecast_cache: None,
    ) -> None:
        """Cache is written on first fetch and read on second fetch."""
        route = respx.get("https://api.open-meteo.com/v1/forecast").mock(
            return_value=httpx.Response(200, json=best_match_response)
        )

        async with httpx.AsyncClient() as client:
            # First fetch — should hit the API
            forecast1 = await fetch_single_model(
                client, "London", 51.5074, -0.1278, "best_match"
            )
            # Second fetch — should read from cache
            forecast2 = await fetch_single_model(
                client, "London", 51.5074, -0.1278, "best_match"
            )

        assert forecast1.temperatures == forecast2.temperatures
        assert forecast1.dates == forecast2.dates
        # Route should only be called once because second fetch uses cache
        assert route.call_count == 1

    @respx.mock
    async def test_fetch_best_match_cache_bypass(self, best_match_response: dict[str, Any]) -> None:
        """With use_cache=False, every fetch hits the API."""
        route = respx.get("https://api.open-meteo.com/v1/forecast").mock(
            return_value=httpx.Response(200, json=best_match_response)
        )

        async with httpx.AsyncClient() as client:
            await fetch_single_model(
                client, "London", 51.5074, -0.1278, "best_match", use_cache=False
            )
            await fetch_single_model(
                client, "London", 51.5074, -0.1278, "best_match", use_cache=False
            )

        assert route.call_count == 2

    @respx.mock
    async def test_fetch_best_match_missing_daily(self) -> None:
        """Missing 'daily' field raises OpenMeteoParseError."""
        respx.get("https://api.open-meteo.com/v1/forecast").mock(
            return_value=httpx.Response(200, json={"latitude": 51.0})
        )

        async with httpx.AsyncClient() as client:
            with pytest.raises(OpenMeteoParseError, match="daily"):
                await fetch_single_model(
                    client, "London", 51.5074, -0.1278, "best_match", use_cache=False
                )

    @respx.mock
    async def test_fetch_best_match_mismatched_lengths(self) -> None:
        """Mismatched temperatures/dates lengths raise OpenMeteoParseError."""
        respx.get("https://api.open-meteo.com/v1/forecast").mock(
            return_value=httpx.Response(
                200,
                json={
                    "daily": {
                        "time": ["2026-05-24"],
                        "temperature_2m_max": [18.5, 21.0],
                    }
                },
            )
        )

        async with httpx.AsyncClient() as client:
            with pytest.raises(OpenMeteoParseError, match="Mismatched lengths"):
                await fetch_single_model(
                    client, "London", 51.5074, -0.1278, "best_match", use_cache=False
                )


# ---------------------------------------------------------------------------
# fetch_single_model — ECMWF
# ---------------------------------------------------------------------------


class TestFetchSingleModelECMWF:
    """Tests for fetching the ECMWF forecast model."""

    @respx.mock
    async def test_fetch_ecmwf_success(self, ecmwf_response: dict[str, Any]) -> None:
        """Successfully fetch and parse an ECMWF forecast (hourly -> daily max)."""
        route = respx.get("https://api.open-meteo.com/v1/ecmwf").mock(
            return_value=httpx.Response(200, json=ecmwf_response)
        )

        async with httpx.AsyncClient() as client:
            forecast = await fetch_single_model(
                client, "London", 51.5074, -0.1278, "ecmwf", use_cache=False
            )

        assert forecast.model_name == "ecmwf"
        # Daily max: 2026-05-24 -> max(12, 15.5, 18, 16) = 18.0
        #            2026-05-25 -> max(14, 17, 21, 19.5) = 21.0
        assert forecast.temperatures == [18.0, 21.0]
        assert forecast.dates == ["2026-05-24", "2026-05-25"]
        assert route.called

    @respx.mock
    async def test_fetch_ecmwf_missing_hourly(self) -> None:
        """Missing 'hourly' field raises OpenMeteoParseError."""
        respx.get("https://api.open-meteo.com/v1/ecmwf").mock(
            return_value=httpx.Response(200, json={"latitude": 51.0})
        )

        async with httpx.AsyncClient() as client:
            with pytest.raises(OpenMeteoParseError, match="hourly"):
                await fetch_single_model(
                    client, "London", 51.5074, -0.1278, "ecmwf", use_cache=False
                )


# ---------------------------------------------------------------------------
# fetch_single_model — GFS
# ---------------------------------------------------------------------------


class TestFetchSingleModelGFS:
    """Tests for fetching the GFS forecast model."""

    @respx.mock
    async def test_fetch_gfs_success(self, gfs_response: dict[str, Any]) -> None:
        """Successfully fetch and parse a GFS forecast (hourly -> daily max)."""
        route = respx.get("https://api.open-meteo.com/v1/gfs").mock(
            return_value=httpx.Response(200, json=gfs_response)
        )

        async with httpx.AsyncClient() as client:
            forecast = await fetch_single_model(
                client, "London", 51.5074, -0.1278, "gfs", use_cache=False
            )

        assert forecast.model_name == "gfs"
        # Daily max: 2026-05-24 -> max(14, 16, 19, 17.5) = 19.0
        #            2026-05-25 -> max(15, 18, 22, 20) = 22.0
        assert forecast.temperatures == [19.0, 22.0]
        assert forecast.dates == ["2026-05-24", "2026-05-25"]
        assert route.called


# ---------------------------------------------------------------------------
# Retry logic tests
# ---------------------------------------------------------------------------


class TestRetryLogic:
    """Tests for exponential backoff retry behavior."""

    @respx.mock
    async def test_retry_then_success(self, best_match_response: dict[str, Any]) -> None:
        """Retry on failure and eventually succeed."""
        route = respx.get("https://api.open-meteo.com/v1/forecast").mock(
            side_effect=[
                httpx.Response(503, text="Service Unavailable"),
                httpx.Response(503, text="Service Unavailable"),
                httpx.Response(200, json=best_match_response),
            ]
        )

        async with httpx.AsyncClient() as client:
            forecast = await fetch_single_model(
                client, "London", 51.5074, -0.1278, "best_match", use_cache=False
            )

        assert forecast.temperatures == [18.5, 21.3]
        assert route.call_count == 3

    @respx.mock
    async def test_retry_exhausted(self) -> None:
        """All retries exhausted raises OpenMeteoRetryExhaustedError."""
        respx.get("https://api.open-meteo.com/v1/forecast").mock(
            return_value=httpx.Response(503, text="Service Unavailable")
        )

        async with httpx.AsyncClient() as client:
            with pytest.raises(OpenMeteoRetryExhaustedError):
                await fetch_single_model(
                    client, "London", 51.5074, -0.1278, "best_match", use_cache=False
                )

    @respx.mock
    async def test_no_retry_on_4xx(self) -> None:
        """4xx client errors are not retried (except 429)."""
        route = respx.get("https://api.open-meteo.com/v1/forecast").mock(
            return_value=httpx.Response(404, text="Not Found")
        )

        async with httpx.AsyncClient() as client:
            with pytest.raises(OpenMeteoHTTPError) as exc_info:
                await fetch_single_model(
                    client, "London", 51.5074, -0.1278, "best_match", use_cache=False
                )

        assert exc_info.value.status_code == 404
        assert route.call_count == 1

    @respx.mock
    async def test_retry_on_429(self, best_match_response: dict[str, Any]) -> None:
        """429 Too Many Requests is retried."""
        route = respx.get("https://api.open-meteo.com/v1/forecast").mock(
            side_effect=[
                httpx.Response(429, text="Too Many Requests"),
                httpx.Response(200, json=best_match_response),
            ]
        )

        async with httpx.AsyncClient() as client:
            forecast = await fetch_single_model(
                client, "London", 51.5074, -0.1278, "best_match", use_cache=False
            )

        assert forecast.temperatures == [18.5, 21.3]
        assert route.call_count == 2

    @respx.mock
    async def test_retry_on_network_error(self, best_match_response: dict[str, Any]) -> None:
        """Network errors are retried."""
        route = respx.get("https://api.open-meteo.com/v1/forecast").mock(
            side_effect=[
                httpx.ConnectError("Connection refused"),
                httpx.Response(200, json=best_match_response),
            ]
        )

        async with httpx.AsyncClient() as client:
            forecast = await fetch_single_model(
                client, "London", 51.5074, -0.1278, "best_match", use_cache=False
            )

        assert forecast.temperatures == [18.5, 21.3]
        assert route.call_count == 2

    @respx.mock
    async def test_custom_delays(self, best_match_response: dict[str, Any]) -> None:
        """Custom retry delays can be passed via internal helper."""
        from weather_forecast.fetcher.open_meteo import _http_get_with_retry

        route = respx.get("https://api.open-meteo.com/v1/forecast").mock(
            side_effect=[
                httpx.Response(503, text="Busy"),
                httpx.Response(200, json=best_match_response),
            ]
        )

        async with httpx.AsyncClient() as client:
            result = await _http_get_with_retry(
                client,
                "https://api.open-meteo.com/v1/forecast",
                {"lat": 51.0},
                delays=[0.01, 0.02],
            )

        assert result == best_match_response
        assert route.call_count == 2


# ---------------------------------------------------------------------------
# fetch_ensemble tests
# ---------------------------------------------------------------------------


class TestFetchEnsemble:
    """Tests for fetching multiple models concurrently."""

    @respx.mock
    async def test_fetch_ensemble_all_models(
        self,
        best_match_response: dict[str, Any],
        ecmwf_response: dict[str, Any],
        gfs_response: dict[str, Any],
    ) -> None:
        """Successfully fetch all three models concurrently."""
        respx.get("https://api.open-meteo.com/v1/forecast").mock(
            return_value=httpx.Response(200, json=best_match_response)
        )
        respx.get("https://api.open-meteo.com/v1/ecmwf").mock(
            return_value=httpx.Response(200, json=ecmwf_response)
        )
        respx.get("https://api.open-meteo.com/v1/gfs").mock(
            return_value=httpx.Response(200, json=gfs_response)
        )

        async with httpx.AsyncClient() as client:
            ensemble = await fetch_ensemble(
                client, "London", 51.5074, -0.1278, use_cache=False
            )

        assert isinstance(ensemble, EnsembleForecast)
        assert ensemble.city == "London"
        assert ensemble.lat == 51.5074
        assert ensemble.lon == -0.1278
        assert set(ensemble.all_model_names()) == {"best_match", "ecmwf", "gfs"}
        assert ensemble.model_forecasts["best_match"].temperatures == [18.5, 21.3]
        assert ensemble.model_forecasts["ecmwf"].temperatures == [18.0, 21.0]
        assert ensemble.model_forecasts["gfs"].temperatures == [19.0, 22.0]

    @respx.mock
    async def test_fetch_ensemble_subset(self, best_match_response: dict[str, Any]) -> None:
        """Fetch only a subset of models."""
        respx.get("https://api.open-meteo.com/v1/forecast").mock(
            return_value=httpx.Response(200, json=best_match_response)
        )

        async with httpx.AsyncClient() as client:
            ensemble = await fetch_ensemble(
                client,
                "London",
                51.5074,
                -0.1278,
                models=["best_match"],
                use_cache=False,
            )

        assert ensemble.all_model_names() == ["best_match"]

    @respx.mock
    async def test_fetch_ensemble_partial_failure(self, best_match_response: dict[str, Any]) -> None:
        """One model failing should not prevent others from being returned."""
        respx.get("https://api.open-meteo.com/v1/forecast").mock(
            return_value=httpx.Response(200, json=best_match_response)
        )
        respx.get("https://api.open-meteo.com/v1/ecmwf").mock(
            return_value=httpx.Response(503, text="Down")
        )
        respx.get("https://api.open-meteo.com/v1/gfs").mock(
            return_value=httpx.Response(503, text="Down")
        )

        async with httpx.AsyncClient() as client:
            ensemble = await fetch_ensemble(
                client, "London", 51.5074, -0.1278, use_cache=False
            )

        # best_match succeeded, ecmwf and gfs failed after retries
        assert ensemble.all_model_names() == ["best_match"]

    @respx.mock
    async def test_fetch_ensemble_all_fail(self) -> None:
        """All models failing raises OpenMeteoError."""
        respx.get("https://api.open-meteo.com/v1/forecast").mock(
            return_value=httpx.Response(503, text="Down")
        )
        respx.get("https://api.open-meteo.com/v1/ecmwf").mock(
            return_value=httpx.Response(503, text="Down")
        )
        respx.get("https://api.open-meteo.com/v1/gfs").mock(
            return_value=httpx.Response(503, text="Down")
        )

        async with httpx.AsyncClient() as client:
            with pytest.raises(OpenMeteoError, match="All model fetches failed"):
                await fetch_ensemble(
                    client, "London", 51.5074, -0.1278, use_cache=False
                )


# ---------------------------------------------------------------------------
# Model parsing tests
# ---------------------------------------------------------------------------


class TestModelParsing:
    """Tests for parsing raw API responses into Pydantic models."""

    @respx.mock
    async def test_forecast_model_timestamp(self, best_match_response: dict[str, Any]) -> None:
        """Forecast timestamp is set to approximately the current UTC time."""
        before = datetime.now(UTC)
        respx.get("https://api.open-meteo.com/v1/forecast").mock(
            return_value=httpx.Response(200, json=best_match_response)
        )

        async with httpx.AsyncClient() as client:
            forecast = await fetch_single_model(
                client, "London", 51.5074, -0.1278, "best_match", use_cache=False
            )

        after = datetime.now(UTC)
        assert before <= forecast.timestamp <= after

    @respx.mock
    async def test_forecast_serialization_roundtrip(self, best_match_response: dict[str, Any]) -> None:
        """Forecast can be serialized to dict and back."""
        respx.get("https://api.open-meteo.com/v1/forecast").mock(
            return_value=httpx.Response(200, json=best_match_response)
        )

        async with httpx.AsyncClient() as client:
            forecast = await fetch_single_model(
                client, "London", 51.5074, -0.1278, "best_match", use_cache=False
            )

        as_dict = forecast.to_dict()
        restored = Forecast.from_dict(as_dict)
        assert restored.city == forecast.city
        assert restored.temperatures == forecast.temperatures
        assert restored.dates == forecast.dates
        assert restored.model_name == forecast.model_name

    @respx.mock
    async def test_ensemble_model_temperatures_for_date(
        self,
        best_match_response: dict[str, Any],
        ecmwf_response: dict[str, Any],
        gfs_response: dict[str, Any],
    ) -> None:
        """EnsembleForecast.model_temperatures_for_date aggregates correctly."""
        respx.get("https://api.open-meteo.com/v1/forecast").mock(
            return_value=httpx.Response(200, json=best_match_response)
        )
        respx.get("https://api.open-meteo.com/v1/ecmwf").mock(
            return_value=httpx.Response(200, json=ecmwf_response)
        )
        respx.get("https://api.open-meteo.com/v1/gfs").mock(
            return_value=httpx.Response(200, json=gfs_response)
        )

        async with httpx.AsyncClient() as client:
            ensemble = await fetch_ensemble(
                client, "London", 51.5074, -0.1278, use_cache=False
            )

        temps = ensemble.model_temperatures_for_date("2026-05-24")
        assert temps["best_match"] == 18.5
        assert temps["ecmwf"] == 18.0
        assert temps["gfs"] == 19.0

    @respx.mock
    async def test_ensemble_model_temperatures_missing_date(
        self,
        best_match_response: dict[str, Any],
        ecmwf_response: dict[str, Any],
        gfs_response: dict[str, Any],
    ) -> None:
        """Requesting a missing date raises ValueError."""
        respx.get("https://api.open-meteo.com/v1/forecast").mock(
            return_value=httpx.Response(200, json=best_match_response)
        )
        respx.get("https://api.open-meteo.com/v1/ecmwf").mock(
            return_value=httpx.Response(200, json=ecmwf_response)
        )
        respx.get("https://api.open-meteo.com/v1/gfs").mock(
            return_value=httpx.Response(200, json=gfs_response)
        )

        async with httpx.AsyncClient() as client:
            ensemble = await fetch_ensemble(
                client, "London", 51.5074, -0.1278, use_cache=False
            )

        with pytest.raises(ValueError, match="not found"):
            ensemble.model_temperatures_for_date("1999-01-01")


# ---------------------------------------------------------------------------
# Error handling tests
# ---------------------------------------------------------------------------


class TestErrorHandling:
    """Tests for specific error handling behavior."""

    async def test_unsupported_model(self) -> None:
        """Requesting an unsupported model raises ValueError."""
        async with httpx.AsyncClient() as client:
            with pytest.raises(ValueError, match="Unsupported model"):
                await fetch_single_model(
                    client, "London", 51.5074, -0.1278, "hrrr", use_cache=False
                )

    @respx.mock
    async def test_invalid_json_response(self) -> None:
        """Invalid JSON in response is handled by httpx and propagates."""
        respx.get("https://api.open-meteo.com/v1/forecast").mock(
            return_value=httpx.Response(200, text="not json")
        )

        async with httpx.AsyncClient() as client:
            with pytest.raises(OpenMeteoRetryExhaustedError):
                await fetch_single_model(
                    client, "London", 51.5074, -0.1278, "best_match", use_cache=False
                )

    @respx.mock
    async def test_empty_temperatures_parse_error(self) -> None:
        """Empty temperature array raises OpenMeteoParseError."""
        respx.get("https://api.open-meteo.com/v1/forecast").mock(
            return_value=httpx.Response(
                200,
                json={
                    "daily": {
                        "time": [],
                        "temperature_2m_max": [],
                    }
                },
            )
        )

        async with httpx.AsyncClient() as client:
            with pytest.raises(OpenMeteoParseError):
                await fetch_single_model(
                    client, "London", 51.5074, -0.1278, "best_match", use_cache=False
                )
