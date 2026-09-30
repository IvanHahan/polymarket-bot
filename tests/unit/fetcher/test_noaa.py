"""Unit tests for the NOAA fetcher (NoaaClient)."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime, timedelta
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

from weather_forecast.fetcher.cache import ForecastCache
from weather_forecast.fetcher.noaa import (
    DEFAULT_CACHE_TTL_HOURS,
    NoaaClient,
    NoaaClientConfig,
    NOAAParseError,
    NOAARequestError,
    _build_async_client,
    _build_client,
    _fetch_noaa_async,
    _fetch_noaa_sync,
    _hourly_to_daily_extreme,
    _parse_observation_datetime,
    _parse_temperature,
)
from weather_forecast.models.forecast import StationData
from weather_forecast.models.market import TempMetric

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def station_id() -> str:
    """A sample NOAA ISD station identifier."""
    return "037720099999"


@pytest.fixture
def station_name() -> str:
    """A sample station name."""
    return "London Heathrow"


@pytest.fixture
def date_range() -> tuple[date, date]:
    """A 3-day date range for testing."""
    start = date(2024, 6, 1)
    end = date(2024, 6, 3)
    return start, end


@pytest.fixture
def sample_noaa_records() -> list[dict[str, Any]]:
    """Raw NOAA global-hourly JSON records covering three days.

    Temperatures are in Fahrenheit to exercise the conversion path.
    """
    base = datetime(2024, 6, 1, 0, 0, 0, tzinfo=UTC)
    records: list[dict[str, Any]] = []
    for day_offset in range(3):
        for hour in range(24):
            dt = base + timedelta(days=day_offset, hours=hour)
            temp_f = 60.0 + hour * 1.5 + day_offset * 5.0
            records.append(
                {
                    "DATE": dt.strftime("%Y-%m-%dT%H:%M:%S"),
                    "STATION": "037720099999",
                    "HourlyDryBulbTemperature": str(temp_f),
                }
            )
    return records


@pytest.fixture
def client() -> NoaaClient:
    """A fresh NoaaClient with a fresh in-memory cache per test."""
    return NoaaClient()


# ---------------------------------------------------------------------------
# HTTP client builders
# ---------------------------------------------------------------------------


class TestBuildClient:
    """Tests for the HTTP client factory helpers."""

    def test_sync_returns_httpx_client(self) -> None:
        config = NoaaClientConfig()
        client = _build_client(config)
        assert isinstance(client, httpx.Client)
        client.close()

    def test_async_returns_httpx_async_client(self) -> None:
        config = NoaaClientConfig()
        client = _build_async_client(config)
        assert isinstance(client, httpx.AsyncClient)


# ---------------------------------------------------------------------------
# _fetch_noaa_sync / _fetch_noaa_async
# ---------------------------------------------------------------------------


class TestFetchNoaaSync:
    """Tests for the sync internal fetcher."""

    def test_success_list_response(
        self,
        station_id: str,
        date_range: tuple[date, date],
        sample_noaa_records: list[dict[str, Any]],
    ) -> None:
        start, end = date_range
        mock_client = MagicMock(spec=httpx.Client)
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.headers = {"content-type": "application/json"}
        mock_response.json.return_value = sample_noaa_records
        mock_client.get.return_value = mock_response

        result = _fetch_noaa_sync(mock_client, station_id, start, end)
        assert result == sample_noaa_records
        mock_client.get.assert_called_once()

    def test_success_dict_with_results(
        self,
        station_id: str,
        date_range: tuple[date, date],
        sample_noaa_records: list[dict[str, Any]],
    ) -> None:
        start, end = date_range
        mock_client = MagicMock(spec=httpx.Client)
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.headers = {"content-type": "application/json"}
        mock_response.json.return_value = {"results": sample_noaa_records}
        mock_client.get.return_value = mock_response

        result = _fetch_noaa_sync(mock_client, station_id, start, end)
        assert result == sample_noaa_records

    def test_404_raises_request_error(self, station_id: str, date_range: tuple[date, date]) -> None:
        start, end = date_range
        mock_client = MagicMock(spec=httpx.Client)
        mock_response = MagicMock()
        mock_response.status_code = 404
        mock_response.text = "Not Found"
        mock_client.get.return_value = mock_response

        with pytest.raises(NOAARequestError, match="404"):
            _fetch_noaa_sync(mock_client, station_id, start, end)

    def test_500_raises_request_error(self, station_id: str, date_range: tuple[date, date]) -> None:
        start, end = date_range
        mock_client = MagicMock(spec=httpx.Client)
        mock_response = MagicMock()
        mock_response.status_code = 503
        mock_response.text = "Service Unavailable"
        mock_client.get.return_value = mock_response

        with pytest.raises(NOAARequestError, match="503"):
            _fetch_noaa_sync(mock_client, station_id, start, end)

    def test_network_error_raises_request_error(
        self, station_id: str, date_range: tuple[date, date]
    ) -> None:
        start, end = date_range
        mock_client = MagicMock(spec=httpx.Client)
        mock_client.get.side_effect = httpx.ConnectError("Connection refused")

        with pytest.raises(NOAARequestError, match="Network error"):
            _fetch_noaa_sync(mock_client, station_id, start, end)

    def test_malformed_json_raises_parse_error(
        self, station_id: str, date_range: tuple[date, date]
    ) -> None:
        start, end = date_range
        mock_client = MagicMock(spec=httpx.Client)
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.headers = {"content-type": "application/json"}
        mock_response.json.side_effect = json.JSONDecodeError("msg", "doc", 0)
        mock_client.get.return_value = mock_response

        with pytest.raises(NOAAParseError, match="decode JSON"):
            _fetch_noaa_sync(mock_client, station_id, start, end)

    def test_unexpected_structure_raises_parse_error(
        self, station_id: str, date_range: tuple[date, date]
    ) -> None:
        start, end = date_range
        mock_client = MagicMock(spec=httpx.Client)
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.headers = {"content-type": "application/json"}
        mock_response.json.return_value = {"unexpected": "shape"}
        mock_client.get.return_value = mock_response

        with pytest.raises(NOAAParseError, match="Unexpected"):
            _fetch_noaa_sync(mock_client, station_id, start, end)


class TestFetchNoaaAsync:
    """Tests for the async internal fetcher."""

    @pytest.mark.asyncio
    async def test_success(
        self,
        station_id: str,
        date_range: tuple[date, date],
        sample_noaa_records: list[dict[str, Any]],
    ) -> None:
        start, end = date_range
        mock_client = MagicMock()
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.headers = {"content-type": "application/json"}
        mock_response.json.return_value = sample_noaa_records
        mock_client.get = AsyncMock(return_value=mock_response)

        result = await _fetch_noaa_async(mock_client, station_id, start, end)
        assert result == sample_noaa_records

    @pytest.mark.asyncio
    async def test_404_raises(self, station_id: str, date_range: tuple[date, date]) -> None:
        start, end = date_range
        mock_client = MagicMock()
        mock_response = MagicMock()
        mock_response.status_code = 404
        mock_response.text = "Not Found"
        mock_client.get = AsyncMock(return_value=mock_response)

        with pytest.raises(NOAARequestError, match="404"):
            await _fetch_noaa_async(mock_client, station_id, start, end)

    @pytest.mark.asyncio
    async def test_network_error_raises(
        self, station_id: str, date_range: tuple[date, date]
    ) -> None:
        start, end = date_range
        mock_client = MagicMock()
        mock_client.get = AsyncMock(side_effect=httpx.ConnectError("nope"))

        with pytest.raises(NOAARequestError, match="Network error"):
            await _fetch_noaa_async(mock_client, station_id, start, end)


# ---------------------------------------------------------------------------
# Temperature / datetime parsing
# ---------------------------------------------------------------------------


class TestParseTemperature:
    """Tests for ``_parse_temperature``."""

    def test_celsius_key(self) -> None:
        """Celsius value is returned directly."""
        assert _parse_temperature({"TMP_C": "22.5"}) == 22.5

    def test_isd_tmp_tenths_with_quality(self) -> None:
        """ISD ``TMP`` values are tenths of °C with an optional quality code."""
        assert _parse_temperature({"TMP": "+0120,1"}) == pytest.approx(12.0)
        assert _parse_temperature({"TMP": "-0055,5"}) == pytest.approx(-5.5)

    def test_isd_tmp_missing_sentinel(self) -> None:
        """ISD missing sentinel ``±9999`` returns ``None``."""
        assert _parse_temperature({"TMP": "+9999,9"}) is None
        assert _parse_temperature({"TMP": "-9999,9"}) is None

    def test_missing_returns_none(self) -> None:
        """Missing temperature fields return ``None``."""
        assert _parse_temperature({"other": "value"}) is None

    def test_non_numeric_returns_none(self) -> None:
        """Non-numeric temperature values return ``None``."""
        assert _parse_temperature({"TMP": "N/A"}) is None

    def test_hourly_dry_bulb_key(self) -> None:
        """The ``HourlyDryBulbTemperature`` key is recognised as Fahrenheit."""
        assert _parse_temperature({"HourlyDryBulbTemperature": "50.0"}) == pytest.approx(
            10.0, abs=0.01
        )


class TestParseObservationDatetime:
    """Tests for ``_parse_observation_datetime``."""

    def test_iso_format(self) -> None:
        dt = _parse_observation_datetime({"DATE": "2024-06-01T12:30:00"})
        assert dt == datetime(2024, 6, 1, 12, 30, 0, tzinfo=UTC)

    def test_z_suffix(self) -> None:
        dt = _parse_observation_datetime({"DATE": "2024-06-01T12:30:00Z"})
        assert dt == datetime(2024, 6, 1, 12, 30, 0, tzinfo=UTC)

    def test_space_separator(self) -> None:
        dt = _parse_observation_datetime({"date": "2024-06-01 12:30:00"})
        assert dt == datetime(2024, 6, 1, 12, 30, 0, tzinfo=UTC)

    def test_missing_returns_none(self) -> None:
        assert _parse_observation_datetime({}) is None

    def test_unparseable_returns_none(self) -> None:
        assert _parse_observation_datetime({"DATE": "not-a-date"}) is None


# ---------------------------------------------------------------------------
# Hourly to daily max aggregation
# ---------------------------------------------------------------------------


class TestHourlyToDailyMax:
    """Tests for ``_hourly_to_daily_extreme``."""

    def test_computes_daily_max(self) -> None:
        records = [
            {"DATE": "2024-06-01T00:00:00", "TMP": "+0100,1"},
            {"DATE": "2024-06-01T12:00:00", "TMP": "+0200,1"},
            {"DATE": "2024-06-01T23:00:00", "TMP": "+0150,1"},
            {"DATE": "2024-06-02T10:00:00", "TMP": "+0250,1"},
        ]
        result = _hourly_to_daily_extreme(records, TempMetric.HIGH)
        assert result[date(2024, 6, 1)] == pytest.approx(20.0, abs=0.01)
        assert result[date(2024, 6, 2)] == pytest.approx(25.0, abs=0.01)

    def test_computes_daily_min(self) -> None:
        """LOW metric takes the daily minimum from hourly readings."""
        records = [
            {"DATE": "2024-06-01T00:00:00", "TMP": "+0100,1"},
            {"DATE": "2024-06-01T12:00:00", "TMP": "+0200,1"},
            {"DATE": "2024-06-01T23:00:00", "TMP": "+0150,1"},
        ]
        result = _hourly_to_daily_extreme(records, TempMetric.LOW)
        assert result[date(2024, 6, 1)] == pytest.approx(10.0, abs=0.01)

    def test_skips_records_without_datetime(self) -> None:
        records = [
            {"DATE": "bad-date", "TMP": "+0100,1"},
            {"DATE": "2024-06-01T12:00:00", "TMP": "+0200,1"},
        ]
        result = _hourly_to_daily_extreme(records, TempMetric.HIGH)
        assert len(result) == 1
        assert result[date(2024, 6, 1)] == pytest.approx(20.0, abs=0.01)

    def test_skips_records_without_temperature(self) -> None:
        records = [{"DATE": "2024-06-01T12:00:00", "other": "value"}]
        result = _hourly_to_daily_extreme(records, TempMetric.HIGH)
        assert date(2024, 6, 1) not in result

    def test_empty_input(self) -> None:
        assert _hourly_to_daily_extreme([], TempMetric.HIGH) == {}

    def test_day_with_all_missing_temps(self) -> None:
        records = [
            {"DATE": "2024-06-01T00:00:00", "TMP": "N/A"},
            {"DATE": "2024-06-01T01:00:00", "TMP": "missing"},
        ]
        result = _hourly_to_daily_extreme(records, TempMetric.HIGH)
        assert date(2024, 6, 1) not in result


# ---------------------------------------------------------------------------
# NoaaClient construction
# ---------------------------------------------------------------------------


class TestNoaaClientConstruction:
    """Tests for NoaaClient initialisation and configuration."""

    def test_default_config(self) -> None:
        client = NoaaClient()
        assert isinstance(client.config, NoaaClientConfig)
        assert client.config.cache_ttl_hours == DEFAULT_CACHE_TTL_HOURS
        assert client.config.request_timeout_seconds == 30.0
        assert client.config.max_retries == 3

    def test_custom_config(self) -> None:
        config = NoaaClientConfig(
            cache_ttl_hours=12.0,
            request_timeout_seconds=10.0,
            max_retries=1,
        )
        client = NoaaClient(config=config)
        assert client.config.cache_ttl_hours == 12.0
        assert client.config.max_retries == 1

    def test_explicit_cache(self) -> None:
        cache = ForecastCache()
        client = NoaaClient(cache=cache)
        assert client._cache is cache  # noqa: SLF001

    def test_clear_cache(self) -> None:
        client = NoaaClient()
        client._cache.set("k", [{"x": 1}])  # noqa: SLF001
        removed = client.clear_cache()
        assert removed == 1
        assert len(client) == 0

    def test_len(self) -> None:
        client = NoaaClient()
        assert len(client) == 0
        client._cache.set("k", [{"x": 1}])  # noqa: SLF001
        assert len(client) == 1


# ---------------------------------------------------------------------------
# NoaaClient.fetch_station_data (sync)
# ---------------------------------------------------------------------------


class TestFetchStationData:
    """Tests for NoaaClient.fetch_station_data."""

    def test_success(
        self,
        client: NoaaClient,
        station_id: str,
        station_name: str,
        date_range: tuple[date, date],
        sample_noaa_records: list[dict[str, Any]],
    ) -> None:
        start, end = date_range
        mock_client = MagicMock(spec=httpx.Client)
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.headers = {"content-type": "application/json"}
        mock_response.json.return_value = sample_noaa_records
        mock_client.get.return_value = mock_response

        result = client.fetch_station_data(station_id, station_name, start, end, client=mock_client)

        assert isinstance(result, StationData)
        assert result.station_id == station_id
        assert result.station_name == station_name
        assert len(result.dates) == 3
        assert result.dates == [date(2024, 6, 1), date(2024, 6, 2), date(2024, 6, 3)]
        assert all(t is not None for t in result.temperatures)
        assert result.coverage_ratio == 1.0

    def test_caches_after_fetch(
        self,
        client: NoaaClient,
        station_id: str,
        station_name: str,
        date_range: tuple[date, date],
        sample_noaa_records: list[dict[str, Any]],
    ) -> None:
        """After a successful API call the records are cached in memory."""
        start, end = date_range
        mock_client = MagicMock(spec=httpx.Client)
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.headers = {"content-type": "application/json"}
        mock_response.json.return_value = sample_noaa_records
        mock_client.get.return_value = mock_response

        client.fetch_station_data(station_id, station_name, start, end, client=mock_client)
        assert len(client) == 1

    def test_cache_replay(
        self,
        client: NoaaClient,
        station_id: str,
        station_name: str,
        date_range: tuple[date, date],
        sample_noaa_records: list[dict[str, Any]],
    ) -> None:
        """Second call with the same args hits the in-memory cache; HTTP not called twice."""
        start, end = date_range
        mock_client = MagicMock(spec=httpx.Client)
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.headers = {"content-type": "application/json"}
        mock_response.json.return_value = sample_noaa_records
        mock_client.get.return_value = mock_response

        client.fetch_station_data(station_id, station_name, start, end, client=mock_client)
        client.fetch_station_data(station_id, station_name, start, end, client=mock_client)
        mock_client.get.assert_called_once()

    def test_preloaded_cache_skips_http(
        self,
        station_id: str,
        station_name: str,
        date_range: tuple[date, date],
        sample_noaa_records: list[dict[str, Any]],
    ) -> None:
        """A preloaded cache is honoured — no HTTP call at all."""
        cache = ForecastCache()
        # Preload: hash the same key the client will use.
        from weather_forecast.fetcher.noaa import _cache_key

        start, end = date_range
        cache.set(_cache_key(station_id, start, end), sample_noaa_records)
        client = NoaaClient(cache=cache)
        mock_client = MagicMock(spec=httpx.Client)

        result = client.fetch_station_data(station_id, station_name, start, end, client=mock_client)

        mock_client.get.assert_not_called()
        assert len(result.dates) == 3

    def test_missing_data_returns_none_temperatures(
        self,
        client: NoaaClient,
        station_id: str,
        station_name: str,
        date_range: tuple[date, date],
    ) -> None:
        start, end = date_range
        sparse_records = [{"DATE": "2024-06-01T12:00:00", "TMP": "+0200,1"}]
        mock_client = MagicMock(spec=httpx.Client)
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.headers = {"content-type": "application/json"}
        mock_response.json.return_value = sparse_records
        mock_client.get.return_value = mock_response

        result = client.fetch_station_data(station_id, station_name, start, end, client=mock_client)

        assert result.dates == [date(2024, 6, 1), date(2024, 6, 2), date(2024, 6, 3)]
        assert result.temperatures[0] is not None
        assert result.temperatures[1] is None
        assert result.temperatures[2] is None
        assert result.coverage_ratio == pytest.approx(1 / 3)

    def test_invalid_date_range_raises(
        self, client: NoaaClient, station_id: str, station_name: str
    ) -> None:
        with pytest.raises(ValueError, match="must not be before"):
            client.fetch_station_data(station_id, station_name, date(2024, 6, 3), date(2024, 6, 1))

    def test_api_error_propagates(
        self,
        client: NoaaClient,
        station_id: str,
        station_name: str,
        date_range: tuple[date, date],
    ) -> None:
        start, end = date_range
        mock_client = MagicMock(spec=httpx.Client)
        mock_response = MagicMock()
        mock_response.status_code = 500
        mock_response.text = "Internal Server Error"
        mock_client.get.return_value = mock_response

        with pytest.raises(NOAARequestError):
            client.fetch_station_data(station_id, station_name, start, end, client=mock_client)

    def test_closes_client_when_owned(
        self,
        station_id: str,
        station_name: str,
        date_range: tuple[date, date],
        sample_noaa_records: list[dict[str, Any]],
    ) -> None:
        """If no client is supplied, the internally created one is closed."""
        start, end = date_range
        client = NoaaClient()
        mock_client = MagicMock(spec=httpx.Client)
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.headers = {"content-type": "application/json"}
        mock_response.json.return_value = sample_noaa_records
        mock_client.get.return_value = mock_response

        with patch("weather_forecast.fetcher.noaa._build_client", return_value=mock_client):
            client.fetch_station_data(station_id, station_name, start, end)

        mock_client.close.assert_called_once()

    def test_does_not_close_provided_client(
        self,
        client: NoaaClient,
        station_id: str,
        station_name: str,
        date_range: tuple[date, date],
        sample_noaa_records: list[dict[str, Any]],
    ) -> None:
        start, end = date_range
        mock_client = MagicMock(spec=httpx.Client)
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.headers = {"content-type": "application/json"}
        mock_response.json.return_value = sample_noaa_records
        mock_client.get.return_value = mock_response

        client.fetch_station_data(station_id, station_name, start, end, client=mock_client)

        mock_client.close.assert_not_called()


# ---------------------------------------------------------------------------
# NoaaClient.fetch_station_data_async
# ---------------------------------------------------------------------------


class TestFetchStationDataAsync:
    """Tests for NoaaClient.fetch_station_data_async."""

    @pytest.mark.asyncio
    async def test_success_no_cache(
        self,
        client: NoaaClient,
        station_id: str,
        station_name: str,
        date_range: tuple[date, date],
        sample_noaa_records: list[dict[str, Any]],
    ) -> None:
        start, end = date_range
        with patch("weather_forecast.fetcher.noaa.httpx.AsyncClient") as mock_async_client_cls:
            mock_response = MagicMock()
            mock_response.status_code = 200
            mock_response.json.return_value = sample_noaa_records

            mock_http = MagicMock()
            mock_http.get = AsyncMock(return_value=mock_response)
            mock_http.__aenter__ = AsyncMock(return_value=mock_http)
            mock_http.__aexit__ = AsyncMock(return_value=None)
            mock_async_client_cls.return_value = mock_http

            result = await client.fetch_station_data_async(station_id, station_name, start, end)

        assert isinstance(result, StationData)
        assert result.station_id == station_id
        assert len(result.dates) == 3
        assert all(t is not None for t in result.temperatures)

    @pytest.mark.asyncio
    async def test_cache_replay(
        self,
        client: NoaaClient,
        station_id: str,
        station_name: str,
        date_range: tuple[date, date],
        sample_noaa_records: list[dict[str, Any]],
    ) -> None:
        start, end = date_range
        with patch("weather_forecast.fetcher.noaa.httpx.AsyncClient") as mock_async_client_cls:
            mock_response = MagicMock()
            mock_response.status_code = 200
            mock_response.json.return_value = sample_noaa_records

            mock_http = MagicMock()
            mock_http.get = AsyncMock(return_value=mock_response)
            mock_http.__aenter__ = AsyncMock(return_value=mock_http)
            mock_http.__aexit__ = AsyncMock(return_value=None)
            mock_async_client_cls.return_value = mock_http

            await client.fetch_station_data_async(station_id, station_name, start, end)
            await client.fetch_station_data_async(station_id, station_name, start, end)

        # httpx.AsyncClient itself is constructed once (the first call).
        # The second call should bypass it entirely.
        assert mock_async_client_cls.call_count == 1

    @pytest.mark.asyncio
    async def test_api_error_propagates(
        self,
        client: NoaaClient,
        station_id: str,
        station_name: str,
        date_range: tuple[date, date],
    ) -> None:
        start, end = date_range
        with patch("weather_forecast.fetcher.noaa.httpx.AsyncClient") as mock_async_client_cls:
            mock_response = MagicMock()
            mock_response.status_code = 404
            mock_response.text = "Not Found"

            mock_http = MagicMock()
            mock_http.get = AsyncMock(return_value=mock_response)
            mock_http.__aenter__ = AsyncMock(return_value=mock_http)
            mock_http.__aexit__ = AsyncMock(return_value=None)
            mock_async_client_cls.return_value = mock_http

            with pytest.raises(NOAARequestError, match="404"):
                await client.fetch_station_data_async(station_id, station_name, start, end)

    @pytest.mark.asyncio
    async def test_invalid_date_range_raises(
        self, client: NoaaClient, station_id: str, station_name: str
    ) -> None:
        with pytest.raises(ValueError, match="must not be before"):
            await client.fetch_station_data_async(
                station_id, station_name, date(2024, 6, 3), date(2024, 6, 1)
            )


class TestResolveCalibrationWindow:
    """Tests for ``NoaaClient.resolve_calibration_window``."""

    @staticmethod
    def _station(
        station_id: str,
        station_name: str,
        dates: list[date],
        temperatures: list[float | None],
    ) -> StationData:
        return StationData(
            station_id=station_id,
            station_name=station_name,
            dates=dates,
            temperatures=temperatures,
            source_url="https://www.ncei.noaa.gov/access/services/data/v1",
        )

    @pytest.mark.asyncio
    async def test_uses_as_of_window_when_enough_valid_days(
        self, client: NoaaClient, station_id: str, station_name: str
    ) -> None:
        as_of = date(2025, 8, 24)
        historical_days = 60
        start = as_of - timedelta(days=historical_days)
        days = [start + timedelta(days=i) for i in range(historical_days + 1)]
        station = self._station(station_id, station_name, days, [20.0] * len(days))

        with patch.object(
            client, "fetch_station_data_async", new=AsyncMock(return_value=station)
        ) as fetch:
            resolved = await client.resolve_calibration_window(
                station_id,
                station_name,
                historical_days=historical_days,
                as_of=as_of,
                min_valid_days=30,
            )

        assert resolved == (start, as_of)
        assert fetch.await_count == 1

    @pytest.mark.asyncio
    async def test_falls_back_to_lagged_window(
        self, client: NoaaClient, station_id: str, station_name: str
    ) -> None:
        as_of = date(2026, 7, 25)
        historical_days = 60
        empty = self._station(
            station_id,
            station_name,
            [as_of - timedelta(days=i) for i in range(historical_days + 1)],
            [None] * (historical_days + 1),
        )
        probe_end = date(2025, 8, 24)
        probe_start = probe_end - timedelta(days=6)
        probe = self._station(
            station_id,
            station_name,
            [probe_start + timedelta(days=i) for i in range(7)],
            [18.0, 19.0, 20.0, 21.0, 20.5, 19.5, 18.5],
        )

        async def fake_fetch(
            station_id: str,
            station_name: str,
            start: date,
            end: date,
            metric: TempMetric = TempMetric.HIGH,
        ) -> StationData:
            if end == as_of:
                return empty
            # Any probe that covers the seeded observation week.
            if start <= probe_end and end >= probe_start:
                return probe
            return self._station(station_id, station_name, [start], [None])

        with patch.object(client, "fetch_station_data_async", new=fake_fetch):
            start, end = await client.resolve_calibration_window(
                station_id,
                station_name,
                historical_days=historical_days,
                as_of=as_of,
                min_valid_days=30,
                max_lag_days=400,
                probe_days=7,
            )

        assert end == probe_end
        assert start == probe_end - timedelta(days=historical_days)

    @pytest.mark.asyncio
    async def test_prefers_seasonal_prior_year_window(
        self, client: NoaaClient, station_id: str, station_name: str
    ) -> None:
        as_of = date(2026, 9, 30)
        historical_days = 60
        seasonal_end = date(2025, 9, 30)
        seasonal_start = seasonal_end - timedelta(days=historical_days)
        seasonal_days = [
            seasonal_start + timedelta(days=i) for i in range(historical_days + 1)
        ]
        seasonal = self._station(
            station_id, station_name, seasonal_days, [15.0] * len(seasonal_days)
        )

        async def fake_fetch(
            station_id: str,
            station_name: str,
            start: date,
            end: date,
            metric: TempMetric = TempMetric.HIGH,
        ) -> StationData:
            if end == seasonal_end:
                return seasonal
            span = (end - start).days + 1
            return self._station(
                station_id,
                station_name,
                [start + timedelta(days=i) for i in range(span)],
                [None] * span,
            )

        with patch.object(client, "fetch_station_data_async", new=fake_fetch):
            start, end = await client.resolve_calibration_window(
                station_id,
                station_name,
                historical_days=historical_days,
                as_of=as_of,
                min_valid_days=30,
                max_lag_days=400,
            )

        assert (start, end) == (seasonal_start, seasonal_end)

    @pytest.mark.asyncio
    async def test_raises_when_no_observations(
        self, client: NoaaClient, station_id: str, station_name: str
    ) -> None:
        as_of = date(2026, 7, 25)

        async def empty_fetch(
            station_id: str,
            station_name: str,
            start: date,
            end: date,
            metric: TempMetric = TempMetric.HIGH,
        ) -> StationData:
            span = (end - start).days + 1
            return self._station(
                station_id,
                station_name,
                [start + timedelta(days=i) for i in range(span)],
                [None] * span,
            )

        with (
            patch.object(client, "fetch_station_data_async", new=empty_fetch),
            pytest.raises(NOAAParseError, match="No NOAA observations"),
        ):
            await client.resolve_calibration_window(
                station_id,
                station_name,
                historical_days=60,
                as_of=as_of,
                min_valid_days=30,
                max_lag_days=21,
                probe_days=7,
            )
