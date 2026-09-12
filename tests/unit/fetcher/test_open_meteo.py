"""Unit tests for the Open-Meteo fetcher (OpenMeteoClient)."""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Any

import httpx
import pytest
import respx

from weather_forecast.fetcher.cache import ForecastCache
from weather_forecast.fetcher.open_meteo import (
    OpenMeteoClient,
    OpenMeteoClientConfig,
    OpenMeteoError,
    OpenMeteoHTTPError,
    OpenMeteoParseError,
    OpenMeteoRetryExhaustedError,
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
            "temperature_2m": [14.0, 16.0, 19.0, 17.5, 15.0, 18.0, 22.0, 20.0],
        },
    }


@pytest.fixture
def client() -> OpenMeteoClient:
    """A fresh client with a fresh in-memory cache per test."""
    return OpenMeteoClient()


# ---------------------------------------------------------------------------
# OpenMeteoClient construction
# ---------------------------------------------------------------------------


class TestOpenMeteoClientConstruction:
    """Tests for OpenMeteoClient initialisation and configuration."""

    def test_default_config(self) -> None:
        client = OpenMeteoClient()
        assert isinstance(client.config, OpenMeteoClientConfig)
        assert client.config.cache_ttl_hours == 6.0
        assert client.config.request_timeout_seconds == 30.0
        assert client.config.retry_delays == [1.0, 2.0, 4.0]

    def test_custom_config(self) -> None:
        config = OpenMeteoClientConfig(
            cache_ttl_hours=12.0, request_timeout_seconds=10.0, retry_delays=[0.1, 0.2]
        )
        client = OpenMeteoClient(config=config)
        assert client.config.cache_ttl_hours == 12.0
        assert client.config.request_timeout_seconds == 10.0
        assert client.config.retry_delays == [0.1, 0.2]

    def test_explicit_cache(self) -> None:
        cache = ForecastCache()
        client = OpenMeteoClient(cache=cache)
        cache.set("x", {"y": 1})
        # The client must use the explicit cache instance.
        assert client._cache is cache  # noqa: SLF001 (introspection only)
        assert client._cache.get("x") == {"y": 1}  # noqa: SLF001

    def test_default_cache_ttl_matches_config(self) -> None:
        config = OpenMeteoClientConfig(cache_ttl_hours=42.0)
        client = OpenMeteoClient(config=config)
        assert client._cache.ttl_hours == 42.0  # noqa: SLF001

    def test_clear_cache(self) -> None:
        client = OpenMeteoClient()
        client._cache.set("k", {"v": 1})  # noqa: SLF001
        removed = client.clear_cache()
        assert removed == 1
        assert client._cache.get("k") is None  # noqa: SLF001

    def test_len(self) -> None:
        client = OpenMeteoClient()
        assert len(client) == 0
        client._cache.set("k", {"v": 1})  # noqa: SLF001
        assert len(client) == 1


# ---------------------------------------------------------------------------
# fetch_single_model — best_match
# ---------------------------------------------------------------------------


class TestFetchSingleModelBestMatch:
    """Tests for fetching the best_match forecast model."""

    @respx.mock
    async def test_fetch_best_match_success(
        self, client: OpenMeteoClient, best_match_response: dict[str, Any]
    ) -> None:
        route = respx.get("https://api.open-meteo.com/v1/forecast").mock(
            return_value=httpx.Response(200, json=best_match_response)
        )

        async with httpx.AsyncClient() as http:
            forecast = await client.fetch_single_model(
                http, "London", 51.5074, -0.1278, "best_match"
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
        self, client: OpenMeteoClient, best_match_response: dict[str, Any]
    ) -> None:
        """Second call hits the in-memory cache; route called once."""
        route = respx.get("https://api.open-meteo.com/v1/forecast").mock(
            return_value=httpx.Response(200, json=best_match_response)
        )

        async with httpx.AsyncClient() as http:
            forecast1 = await client.fetch_single_model(
                http, "London", 51.5074, -0.1278, "best_match"
            )
            forecast2 = await client.fetch_single_model(
                http, "London", 51.5074, -0.1278, "best_match"
            )

        assert forecast1.temperatures == forecast2.temperatures
        assert route.call_count == 1
        assert len(client) == 1

    @respx.mock
    async def test_fetch_best_match_missing_daily(self, client: OpenMeteoClient) -> None:
        respx.get("https://api.open-meteo.com/v1/forecast").mock(
            return_value=httpx.Response(200, json={"latitude": 51.0})
        )

        async with httpx.AsyncClient() as http:
            with pytest.raises(OpenMeteoParseError, match="daily"):
                await client.fetch_single_model(http, "London", 51.5074, -0.1278, "best_match")

    @respx.mock
    async def test_fetch_best_match_mismatched_lengths(self, client: OpenMeteoClient) -> None:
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

        async with httpx.AsyncClient() as http:
            with pytest.raises(OpenMeteoParseError, match="Mismatched lengths"):
                await client.fetch_single_model(http, "London", 51.5074, -0.1278, "best_match")


# ---------------------------------------------------------------------------
# fetch_single_model — ECMWF
# ---------------------------------------------------------------------------


class TestFetchSingleModelECMWF:
    """Tests for fetching the ECMWF forecast model."""

    @respx.mock
    async def test_fetch_ecmwf_success(
        self, client: OpenMeteoClient, ecmwf_response: dict[str, Any]
    ) -> None:
        route = respx.get("https://api.open-meteo.com/v1/ecmwf").mock(
            return_value=httpx.Response(200, json=ecmwf_response)
        )

        async with httpx.AsyncClient() as http:
            forecast = await client.fetch_single_model(http, "London", 51.5074, -0.1278, "ecmwf")

        assert forecast.model_name == "ecmwf"
        assert forecast.temperatures == [18.0, 21.0]
        assert forecast.dates == ["2026-05-24", "2026-05-25"]
        assert route.called

    @respx.mock
    async def test_fetch_ecmwf_missing_hourly(self, client: OpenMeteoClient) -> None:
        respx.get("https://api.open-meteo.com/v1/ecmwf").mock(
            return_value=httpx.Response(200, json={"latitude": 51.0})
        )

        async with httpx.AsyncClient() as http:
            with pytest.raises(OpenMeteoParseError, match="hourly"):
                await client.fetch_single_model(http, "London", 51.5074, -0.1278, "ecmwf")


# ---------------------------------------------------------------------------
# fetch_single_model — GFS
# ---------------------------------------------------------------------------


class TestFetchSingleModelGFS:
    """Tests for fetching the GFS forecast model (incl. None temperature regression)."""

    @respx.mock
    async def test_fetch_gfs_success(
        self, client: OpenMeteoClient, gfs_response: dict[str, Any]
    ) -> None:
        route = respx.get("https://api.open-meteo.com/v1/gfs").mock(
            return_value=httpx.Response(200, json=gfs_response)
        )

        async with httpx.AsyncClient() as http:
            forecast = await client.fetch_single_model(http, "London", 51.5074, -0.1278, "gfs")

        assert forecast.model_name == "gfs"
        assert forecast.temperatures == [19.0, 22.0]
        assert forecast.dates == ["2026-05-24", "2026-05-25"]
        assert route.called

    @respx.mock
    async def test_fetch_gfs_none_temperatures(self, client: OpenMeteoClient) -> None:
        """None entries in the temperature array are skipped, not compared."""
        gfs_with_nulls = {
            "latitude": 51.5074,
            "longitude": -0.1278,
            "hourly": {
                "time": [
                    "2026-05-24T00:00",
                    "2026-05-24T06:00",
                    "2026-05-24T12:00",
                    "2026-05-24T18:00",
                    "2026-05-25T00:00",
                ],
                "temperature_2m": [None, 15.0, None, 20.0, None],
            },
        }
        respx.get("https://api.open-meteo.com/v1/gfs").mock(
            return_value=httpx.Response(200, json=gfs_with_nulls)
        )

        async with httpx.AsyncClient() as http:
            forecast = await client.fetch_single_model(http, "London", 51.5074, -0.1278, "gfs")

        # Only 15.0 and 20.0 contribute to the daily max per day.
        assert forecast.dates == ["2026-05-24"]
        assert forecast.temperatures == [20.0]


# ---------------------------------------------------------------------------
# Retry logic tests
# ---------------------------------------------------------------------------


class TestRetryLogic:
    """Tests for exponential backoff retry behavior."""

    @respx.mock
    async def test_retry_then_success(
        self, client: OpenMeteoClient, best_match_response: dict[str, Any]
    ) -> None:
        route = respx.get("https://api.open-meteo.com/v1/forecast").mock(
            side_effect=[
                httpx.Response(503, text="Service Unavailable"),
                httpx.Response(503, text="Service Unavailable"),
                httpx.Response(200, json=best_match_response),
            ]
        )

        async with httpx.AsyncClient() as http:
            forecast = await client.fetch_single_model(
                http, "London", 51.5074, -0.1278, "best_match"
            )

        assert forecast.temperatures == [18.5, 21.3]
        assert route.call_count == 3

    @respx.mock
    async def test_retry_exhausted(self, client: OpenMeteoClient) -> None:
        respx.get("https://api.open-meteo.com/v1/forecast").mock(
            return_value=httpx.Response(503, text="Service Unavailable")
        )

        async with httpx.AsyncClient() as http:
            with pytest.raises(OpenMeteoRetryExhaustedError):
                await client.fetch_single_model(http, "London", 51.5074, -0.1278, "best_match")

    @respx.mock
    async def test_no_retry_on_4xx(self, client: OpenMeteoClient) -> None:
        route = respx.get("https://api.open-meteo.com/v1/forecast").mock(
            return_value=httpx.Response(404, text="Not Found")
        )

        async with httpx.AsyncClient() as http:
            with pytest.raises(OpenMeteoHTTPError) as exc_info:
                await client.fetch_single_model(http, "London", 51.5074, -0.1278, "best_match")

        assert exc_info.value.status_code == 404
        assert route.call_count == 1

    @respx.mock
    async def test_retry_on_429(
        self, client: OpenMeteoClient, best_match_response: dict[str, Any]
    ) -> None:
        route = respx.get("https://api.open-meteo.com/v1/forecast").mock(
            side_effect=[
                httpx.Response(429, text="Too Many Requests"),
                httpx.Response(200, json=best_match_response),
            ]
        )

        async with httpx.AsyncClient() as http:
            forecast = await client.fetch_single_model(
                http, "London", 51.5074, -0.1278, "best_match"
            )

        assert forecast.temperatures == [18.5, 21.3]
        assert route.call_count == 2

    @respx.mock
    async def test_retry_on_network_error(
        self, client: OpenMeteoClient, best_match_response: dict[str, Any]
    ) -> None:
        route = respx.get("https://api.open-meteo.com/v1/forecast").mock(
            side_effect=[
                httpx.ConnectError("Connection refused"),
                httpx.Response(200, json=best_match_response),
            ]
        )

        async with httpx.AsyncClient() as http:
            forecast = await client.fetch_single_model(
                http, "London", 51.5074, -0.1278, "best_match"
            )

        assert forecast.temperatures == [18.5, 21.3]
        assert route.call_count == 2

    @respx.mock
    async def test_retry_uses_config_delays(self, best_match_response: dict[str, Any]) -> None:
        """A client configured with short delays honours them."""
        client = OpenMeteoClient(config=OpenMeteoClientConfig(retry_delays=[0.01, 0.02]))
        route = respx.get("https://api.open-meteo.com/v1/forecast").mock(
            side_effect=[
                httpx.Response(503, text="Busy"),
                httpx.Response(200, json=best_match_response),
            ]
        )

        async with httpx.AsyncClient() as http:
            forecast = await client.fetch_single_model(
                http, "London", 51.5074, -0.1278, "best_match"
            )

        assert forecast.temperatures == [18.5, 21.3]
        assert route.call_count == 2


# ---------------------------------------------------------------------------
# fetch_ensemble tests
# ---------------------------------------------------------------------------


class TestFetchEnsemble:
    """Tests for fetching multiple models concurrently."""

    @respx.mock
    async def test_fetch_ensemble_all_models(
        self,
        client: OpenMeteoClient,
        best_match_response: dict[str, Any],
        ecmwf_response: dict[str, Any],
        gfs_response: dict[str, Any],
    ) -> None:
        respx.get("https://api.open-meteo.com/v1/forecast").mock(
            return_value=httpx.Response(200, json=best_match_response)
        )
        respx.get("https://api.open-meteo.com/v1/ecmwf").mock(
            return_value=httpx.Response(200, json=ecmwf_response)
        )
        respx.get("https://api.open-meteo.com/v1/gfs").mock(
            return_value=httpx.Response(200, json=gfs_response)
        )

        async with httpx.AsyncClient() as http:
            ensemble = await client.fetch_ensemble(http, "London", 51.5074, -0.1278)

        assert isinstance(ensemble, EnsembleForecast)
        assert ensemble.city == "London"
        assert set(ensemble.all_model_names()) == {"best_match", "ecmwf", "gfs"}
        assert ensemble.model_forecasts["best_match"].temperatures == [18.5, 21.3]
        assert ensemble.model_forecasts["ecmwf"].temperatures == [18.0, 21.0]
        assert ensemble.model_forecasts["gfs"].temperatures == [19.0, 22.0]

    @respx.mock
    async def test_fetch_ensemble_subset(
        self, client: OpenMeteoClient, best_match_response: dict[str, Any]
    ) -> None:
        respx.get("https://api.open-meteo.com/v1/forecast").mock(
            return_value=httpx.Response(200, json=best_match_response)
        )

        async with httpx.AsyncClient() as http:
            ensemble = await client.fetch_ensemble(
                http, "London", 51.5074, -0.1278, models=["best_match"]
            )

        assert ensemble.all_model_names() == ["best_match"]

    @respx.mock
    async def test_fetch_ensemble_partial_failure(
        self, client: OpenMeteoClient, best_match_response: dict[str, Any]
    ) -> None:
        respx.get("https://api.open-meteo.com/v1/forecast").mock(
            return_value=httpx.Response(200, json=best_match_response)
        )
        respx.get("https://api.open-meteo.com/v1/ecmwf").mock(
            return_value=httpx.Response(503, text="Down")
        )
        respx.get("https://api.open-meteo.com/v1/gfs").mock(
            return_value=httpx.Response(503, text="Down")
        )

        async with httpx.AsyncClient() as http:
            ensemble = await client.fetch_ensemble(http, "London", 51.5074, -0.1278)

        assert ensemble.all_model_names() == ["best_match"]

    @respx.mock
    async def test_fetch_ensemble_all_fail(self, client: OpenMeteoClient) -> None:
        respx.get("https://api.open-meteo.com/v1/forecast").mock(
            return_value=httpx.Response(503, text="Down")
        )
        respx.get("https://api.open-meteo.com/v1/ecmwf").mock(
            return_value=httpx.Response(503, text="Down")
        )
        respx.get("https://api.open-meteo.com/v1/gfs").mock(
            return_value=httpx.Response(503, text="Down")
        )

        async with httpx.AsyncClient() as http:
            with pytest.raises(OpenMeteoError, match="All model fetches failed"):
                await client.fetch_ensemble(http, "London", 51.5074, -0.1278)


# ---------------------------------------------------------------------------
# Model parsing tests
# ---------------------------------------------------------------------------


class TestModelParsing:
    """Tests for parsing raw API responses into Pydantic models."""

    @respx.mock
    async def test_forecast_model_timestamp(
        self, client: OpenMeteoClient, best_match_response: dict[str, Any]
    ) -> None:
        before = datetime.now(UTC)
        respx.get("https://api.open-meteo.com/v1/forecast").mock(
            return_value=httpx.Response(200, json=best_match_response)
        )

        async with httpx.AsyncClient() as http:
            forecast = await client.fetch_single_model(
                http, "London", 51.5074, -0.1278, "best_match"
            )

        after = datetime.now(UTC)
        assert before <= forecast.timestamp <= after

    @respx.mock
    async def test_forecast_serialization_roundtrip(
        self, client: OpenMeteoClient, best_match_response: dict[str, Any]
    ) -> None:
        respx.get("https://api.open-meteo.com/v1/forecast").mock(
            return_value=httpx.Response(200, json=best_match_response)
        )

        async with httpx.AsyncClient() as http:
            forecast = await client.fetch_single_model(
                http, "London", 51.5074, -0.1278, "best_match"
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
        client: OpenMeteoClient,
        best_match_response: dict[str, Any],
        ecmwf_response: dict[str, Any],
        gfs_response: dict[str, Any],
    ) -> None:
        respx.get("https://api.open-meteo.com/v1/forecast").mock(
            return_value=httpx.Response(200, json=best_match_response)
        )
        respx.get("https://api.open-meteo.com/v1/ecmwf").mock(
            return_value=httpx.Response(200, json=ecmwf_response)
        )
        respx.get("https://api.open-meteo.com/v1/gfs").mock(
            return_value=httpx.Response(200, json=gfs_response)
        )

        async with httpx.AsyncClient() as http:
            ensemble = await client.fetch_ensemble(http, "London", 51.5074, -0.1278)

        temps = ensemble.model_temperatures_for_date("2026-05-24")
        assert temps["best_match"] == 18.5
        assert temps["ecmwf"] == 18.0
        assert temps["gfs"] == 19.0

    @respx.mock
    async def test_ensemble_model_temperatures_missing_date(
        self,
        client: OpenMeteoClient,
        best_match_response: dict[str, Any],
        ecmwf_response: dict[str, Any],
        gfs_response: dict[str, Any],
    ) -> None:
        respx.get("https://api.open-meteo.com/v1/forecast").mock(
            return_value=httpx.Response(200, json=best_match_response)
        )
        respx.get("https://api.open-meteo.com/v1/ecmwf").mock(
            return_value=httpx.Response(200, json=ecmwf_response)
        )
        respx.get("https://api.open-meteo.com/v1/gfs").mock(
            return_value=httpx.Response(200, json=gfs_response)
        )

        async with httpx.AsyncClient() as http:
            ensemble = await client.fetch_ensemble(http, "London", 51.5074, -0.1278)

        with pytest.raises(ValueError, match="not found"):
            ensemble.model_temperatures_for_date("1999-01-01")


# ---------------------------------------------------------------------------
# Error handling tests
# ---------------------------------------------------------------------------


class TestErrorHandling:
    """Tests for specific error handling behavior."""

    async def test_unsupported_model(self, client: OpenMeteoClient) -> None:
        async with httpx.AsyncClient() as http:
            with pytest.raises(ValueError, match="Unsupported model"):
                await client.fetch_single_model(http, "London", 51.5074, -0.1278, "hrrr")

    @respx.mock
    async def test_invalid_json_response(self, client: OpenMeteoClient) -> None:
        respx.get("https://api.open-meteo.com/v1/forecast").mock(
            return_value=httpx.Response(200, text="not json")
        )

        async with httpx.AsyncClient() as http:
            with pytest.raises(OpenMeteoRetryExhaustedError):
                await client.fetch_single_model(http, "London", 51.5074, -0.1278, "best_match")

    @respx.mock
    async def test_empty_temperatures_parse_error(self, client: OpenMeteoClient) -> None:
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

        async with httpx.AsyncClient() as http:
            with pytest.raises(OpenMeteoParseError):
                await client.fetch_single_model(http, "London", 51.5074, -0.1278, "best_match")


# ---------------------------------------------------------------------------
# fetch_historical_ensemble tests
# ---------------------------------------------------------------------------


class TestFetchHistoricalEnsemble:
    """Tests for fetch_historical_ensemble."""

    @respx.mock
    async def test_fetches_and_parses(self, client: OpenMeteoClient) -> None:
        url = "https://historical-forecast-api.open-meteo.com/v1/forecast"
        respx.get(url).mock(
            return_value=httpx.Response(
                200,
                json={
                    "daily": {
                        "time": ["2024-06-01", "2024-06-02"],
                        "temperature_2m_max_best_match": [22.0, 24.5],
                        "temperature_2m_max_ecmwf_ifs": [21.5, 23.8],
                        "temperature_2m_max_gfs_seamless": [22.3, 25.0],
                    }
                },
            )
        )

        start = date(2024, 6, 1)
        end = date(2024, 6, 2)
        async with httpx.AsyncClient() as http:
            ensemble = await client.fetch_historical_ensemble(
                http,
                "London",
                51.5,
                -0.13,
                start_date=start,
                end_date=end,
            )

        assert ensemble.city == "London"
        assert set(ensemble.model_forecasts.keys()) == {"best_match", "ecmwf", "gfs"}
        assert ensemble.model_forecasts["best_match"].temperatures == [22.0, 24.5]

    @respx.mock
    async def test_applies_model_mapping(self, client: OpenMeteoClient) -> None:
        url = "https://historical-forecast-api.open-meteo.com/v1/forecast"
        respx.get(url).mock(
            return_value=httpx.Response(
                200,
                json={
                    "daily": {
                        "time": ["2024-06-01"],
                        "temperature_2m_max_best_match": [22.0],
                        "temperature_2m_max_gfs_seamless": [23.0],
                    }
                },
            )
        )

        async with httpx.AsyncClient() as http:
            ensemble = await client.fetch_historical_ensemble(
                http,
                "London",
                51.5,
                -0.13,
                models=["best_match", "gfs"],
                start_date=date(2024, 6, 1),
                end_date=date(2024, 6, 1),
            )

        assert "gfs" in ensemble.model_forecasts
        assert ensemble.model_forecasts["gfs"].model_name == "gfs"

    @respx.mock
    async def test_default_date_range(self, client: OpenMeteoClient) -> None:
        url = "https://historical-forecast-api.open-meteo.com/v1/forecast"
        respx.get(url).mock(
            return_value=httpx.Response(
                200,
                json={
                    "daily": {
                        "time": ["2024-06-01"],
                        "temperature_2m_max_best_match": [22.0],
                    }
                },
            )
        )

        async with httpx.AsyncClient() as http:
            ensemble = await client.fetch_historical_ensemble(
                http,
                "London",
                51.5,
                -0.13,
            )

        assert ensemble.city == "London"
        assert "best_match" in ensemble.model_forecasts

    @respx.mock
    async def test_http_error_propagates(self, client: OpenMeteoClient) -> None:
        url = "https://historical-forecast-api.open-meteo.com/v1/forecast"
        respx.get(url).mock(return_value=httpx.Response(500))

        async with httpx.AsyncClient() as http:
            with pytest.raises(OpenMeteoRetryExhaustedError):
                await client.fetch_historical_ensemble(
                    http,
                    "London",
                    51.5,
                    -0.13,
                    start_date=date(2024, 6, 1),
                    end_date=date(2024, 6, 1),
                )

    @respx.mock
    async def test_cache_replay(
        self, client: OpenMeteoClient, best_match_response: dict[str, Any]
    ) -> None:
        """Second historical call with the same args hits the in-memory cache."""
        url = "https://historical-forecast-api.open-meteo.com/v1/forecast"
        route = respx.get(url).mock(
            return_value=httpx.Response(
                200,
                json={
                    "daily": {
                        "time": ["2024-06-01"],
                        "temperature_2m_max_best_match": [22.0],
                    }
                },
            )
        )

        start = date(2024, 6, 1)
        end = date(2024, 6, 1)
        async with httpx.AsyncClient() as http:
            await client.fetch_historical_ensemble(
                http, "London", 51.5, -0.13, start_date=start, end_date=end
            )
            await client.fetch_historical_ensemble(
                http, "London", 51.5, -0.13, start_date=start, end_date=end
            )

        assert route.call_count == 1

    @respx.mock
    async def test_best_match_fallback_no_suffix(self, client: OpenMeteoClient) -> None:
        """If best_match is requested alone, the API omits the model suffix."""
        url = "https://historical-forecast-api.open-meteo.com/v1/forecast"
        respx.get(url).mock(
            return_value=httpx.Response(
                200,
                json={
                    "daily": {
                        "time": ["2024-06-01"],
                        "temperature_2m_max": [22.0],
                    }
                },
            )
        )

        async with httpx.AsyncClient() as http:
            ensemble = await client.fetch_historical_ensemble(
                http,
                "London",
                51.5,
                -0.13,
                models=["best_match"],
                start_date=date(2024, 6, 1),
                end_date=date(2024, 6, 1),
            )

        assert "best_match" in ensemble.model_forecasts
        assert ensemble.model_forecasts["best_match"].temperatures == [22.0]

    @respx.mock
    async def test_http_error_includes_response_body(self, client: OpenMeteoClient) -> None:
        """HTTP errors surface the API's reason text so failures are actionable."""
        url = "https://historical-forecast-api.open-meteo.com/v1/forecast"
        respx.get(url).mock(
            return_value=httpx.Response(
                400,
                json={"reason": "Invalid model xyz", "error": True},
            )
        )

        async with httpx.AsyncClient() as http:
            with pytest.raises(OpenMeteoHTTPError, match="Invalid model xyz"):
                await client.fetch_historical_ensemble(
                    http,
                    "London",
                    51.5,
                    -0.13,
                    start_date=date(2024, 6, 1),
                    end_date=date(2024, 6, 1),
                )


# ---------------------------------------------------------------------------
# Previous model runs (lead-time-resolved history)
# ---------------------------------------------------------------------------


class TestFetchLeadTimeHourly:
    """``fetch_lead_time_hourly`` pulls forecasts as issued N days early."""

    URL = "https://previous-runs-api.open-meteo.com/v1/forecast"

    @respx.mock
    async def test_returns_one_series_per_lead_time(self, client: OpenMeteoClient) -> None:
        route = respx.get(self.URL).mock(
            return_value=httpx.Response(
                200,
                json={
                    "hourly": {
                        "time": ["2026-08-12T00:00", "2026-08-12T01:00"],
                        "temperature_2m_previous_day1": [18.0, 19.0],
                        "temperature_2m_previous_day3": [17.0, 17.5],
                    }
                },
            )
        )

        async with httpx.AsyncClient() as http:
            series = await client.fetch_lead_time_hourly(
                http, lat=51.5, lon=-0.13, lead_days=[1, 3], past_days=7
            )

        assert set(series) == {1, 3}
        assert series[1] == (["2026-08-12T00:00", "2026-08-12T01:00"], [18.0, 19.0])
        assert series[3][1] == [17.0, 17.5]
        request = route.calls[0].request
        assert "previous_day1" in str(request.url)
        assert "past_days=7" in str(request.url)

    @respx.mock
    async def test_lead_zero_uses_unsuffixed_variable(self, client: OpenMeteoClient) -> None:
        """Lead 0 is the run for the day itself, i.e. plain temperature_2m."""
        route = respx.get(self.URL).mock(
            return_value=httpx.Response(
                200,
                json={
                    "hourly": {
                        "time": ["2026-08-12T00:00"],
                        "temperature_2m": [20.0],
                    }
                },
            )
        )

        async with httpx.AsyncClient() as http:
            series = await client.fetch_lead_time_hourly(
                http, lat=51.5, lon=-0.13, lead_days=[0], past_days=3
            )

        assert series[0][1] == [20.0]
        assert "previous_day" not in str(route.calls[0].request.url)

    @respx.mock
    async def test_requests_local_timezone_by_default(self, client: OpenMeteoClient) -> None:
        """Local days are what these markets settle on, so timezone=auto."""
        route = respx.get(self.URL).mock(
            return_value=httpx.Response(
                200,
                json={"hourly": {"time": [], "temperature_2m_previous_day1": []}},
            )
        )

        async with httpx.AsyncClient() as http:
            await client.fetch_lead_time_hourly(
                http, lat=51.5, lon=-0.13, lead_days=[1], past_days=3
            )

        assert "timezone=auto" in str(route.calls[0].request.url)

    @respx.mock
    async def test_missing_lead_is_omitted_not_fatal(self, client: OpenMeteoClient) -> None:
        respx.get(self.URL).mock(
            return_value=httpx.Response(
                200,
                json={
                    "hourly": {
                        "time": ["2026-08-12T00:00"],
                        "temperature_2m_previous_day1": [18.0],
                    }
                },
            )
        )

        async with httpx.AsyncClient() as http:
            series = await client.fetch_lead_time_hourly(
                http, lat=51.5, lon=-0.13, lead_days=[1, 5], past_days=3
            )

        assert set(series) == {1}

    @respx.mock
    async def test_mismatched_length_series_is_skipped(self, client: OpenMeteoClient) -> None:
        respx.get(self.URL).mock(
            return_value=httpx.Response(
                200,
                json={
                    "hourly": {
                        "time": ["2026-08-12T00:00", "2026-08-12T01:00"],
                        "temperature_2m_previous_day1": [18.0],
                    }
                },
            )
        )

        async with httpx.AsyncClient() as http:
            series = await client.fetch_lead_time_hourly(
                http, lat=51.5, lon=-0.13, lead_days=[1], past_days=3
            )

        assert series == {}

    @respx.mock
    async def test_null_temperatures_preserved(self, client: OpenMeteoClient) -> None:
        respx.get(self.URL).mock(
            return_value=httpx.Response(
                200,
                json={
                    "hourly": {
                        "time": ["2026-08-12T00:00", "2026-08-12T01:00"],
                        "temperature_2m_previous_day1": [None, 19.0],
                    }
                },
            )
        )

        async with httpx.AsyncClient() as http:
            series = await client.fetch_lead_time_hourly(
                http, lat=51.5, lon=-0.13, lead_days=[1], past_days=3
            )

        assert series[1][1] == [None, 19.0]

    @respx.mock
    async def test_missing_hourly_block_raises(self, client: OpenMeteoClient) -> None:
        respx.get(self.URL).mock(return_value=httpx.Response(200, json={"latitude": 51.5}))

        async with httpx.AsyncClient() as http:
            with pytest.raises(OpenMeteoParseError, match="hourly"):
                await client.fetch_lead_time_hourly(
                    http, lat=51.5, lon=-0.13, lead_days=[1], past_days=3
                )

    async def test_empty_lead_days_rejected(self, client: OpenMeteoClient) -> None:
        async with httpx.AsyncClient() as http:
            with pytest.raises(ValueError, match="lead_days must not be empty"):
                await client.fetch_lead_time_hourly(
                    http, lat=51.5, lon=-0.13, lead_days=[], past_days=3
                )

    async def test_non_positive_past_days_rejected(self, client: OpenMeteoClient) -> None:
        async with httpx.AsyncClient() as http:
            with pytest.raises(ValueError, match="past_days must be positive"):
                await client.fetch_lead_time_hourly(
                    http, lat=51.5, lon=-0.13, lead_days=[1], past_days=0
                )
