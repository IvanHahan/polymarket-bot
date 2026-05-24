"""Unit tests for the NOAA ISD station data fetcher.

These tests mock all external HTTP calls and exercise the parsing, caching,
and error-handling paths of ``weather_forecast.fetcher.noaa``.
"""

from __future__ import annotations

import json
import os
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

from weather_forecast.fetcher.noaa import (
    CACHE_TTL_DAYS,
    NOAACacheError,
    NOAAError,
    NOAAParseError,
    NOAARequestError,
    _build_client,
    _cache_is_fresh,
    _cache_path,
    _fetch_noaa,
    _hourly_to_daily_max,
    _parse_observation_datetime,
    _parse_temperature,
    _read_cache,
    _write_cache,
    fetch_station_data,
    fetch_station_data_async,
)
from weather_forecast.models.forecast import StationData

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
            # Vary temperature so max is clearly identifiable.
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
def tmp_cache_dir(tmp_path: Path) -> Path:
    """Temporary cache directory isolated per test."""
    return tmp_path / "cache"


# ---------------------------------------------------------------------------
# Cache helpers
# ---------------------------------------------------------------------------


class TestCachePath:
    """Tests for ``_cache_path``."""

    def test_cache_path_format(self, station_id: str, date_range: tuple[date, date]) -> None:
        """Cache file name contains station id and date range."""
        start, end = date_range
        path = _cache_path(station_id, start, end)
        assert path.name == f"{station_id}_{start.isoformat()}_{end.isoformat()}.json"

    def test_cache_dir_created(self, station_id: str, date_range: tuple[date, date]) -> None:
        """`_cache_path` creates the cache directory if it does not exist."""
        start, end = date_range
        with patch("weather_forecast.fetcher.noaa.CACHE_DIR", Path("data/historical")):
            path = _cache_path(station_id, start, end)
            assert path.parent.exists()


class TestCacheIsFresh:
    """Tests for ``_cache_is_fresh``."""

    def test_missing_file_is_not_fresh(self, tmp_path: Path) -> None:
        """A non-existent cache file is reported as stale."""
        assert _cache_is_fresh(tmp_path / "missing.json") is False

    def test_recent_file_is_fresh(self, tmp_path: Path) -> None:
        """A file written just now is within the TTL."""
        cache_file = tmp_path / "fresh.json"
        cache_file.write_text("{}")
        assert _cache_is_fresh(cache_file, ttl_days=CACHE_TTL_DAYS) is True

    def test_old_file_is_stale(self, tmp_path: Path) -> None:
        """A file older than the TTL is reported as stale."""
        cache_file = tmp_path / "stale.json"
        cache_file.write_text("{}")
        old_mtime = (datetime.now(UTC) - timedelta(days=CACHE_TTL_DAYS + 1)).timestamp()
        os.utime(cache_file, (old_mtime, old_mtime))
        assert _cache_is_fresh(cache_file, ttl_days=CACHE_TTL_DAYS) is False


class TestReadCache:
    """Tests for ``_read_cache``."""

    def test_reads_valid_json_list(self, tmp_path: Path) -> None:
        """A well-formed JSON list is returned as Python objects."""
        cache_file = tmp_path / "data.json"
        data = [{"a": 1}, {"b": 2}]
        cache_file.write_text(json.dumps(data))
        assert _read_cache(cache_file) == data

    def test_raises_on_missing_file(self, tmp_path: Path) -> None:
        """Reading a missing file raises ``NOAACacheError``."""
        with pytest.raises(NOAACacheError):
            _read_cache(tmp_path / "missing.json")

    def test_raises_on_malformed_json(self, tmp_path: Path) -> None:
        """Invalid JSON raises ``NOAACacheError``."""
        cache_file = tmp_path / "bad.json"
        cache_file.write_text("not json")
        with pytest.raises(NOAACacheError):
            _read_cache(cache_file)

    def test_raises_on_non_list(self, tmp_path: Path) -> None:
        """A JSON object (not a list) raises ``NOAACacheError``."""
        cache_file = tmp_path / "obj.json"
        cache_file.write_text('{"results": []}')
        with pytest.raises(NOAACacheError):
            _read_cache(cache_file)


class TestWriteCache:
    """Tests for ``_write_cache``."""

    def test_writes_json(self, tmp_path: Path) -> None:
        """Records are serialized to JSON on disk."""
        cache_file = tmp_path / "out.json"
        records = [{"x": 1}]
        _write_cache(cache_file, records)
        assert json.loads(cache_file.read_text()) == records

    def test_raises_on_unwritable_path(self, tmp_path: Path) -> None:
        """Writing to a read-only directory raises ``NOAACacheError``."""
        ro_dir = tmp_path / "readonly"
        ro_dir.mkdir()
        os.chmod(ro_dir, 0o555)
        try:
            with pytest.raises(NOAACacheError):
                _write_cache(ro_dir / "out.json", [])
        finally:
            os.chmod(ro_dir, 0o755)


# ---------------------------------------------------------------------------
# HTTP client
# ---------------------------------------------------------------------------


class TestBuildClient:
    """Tests for ``_build_client``."""

    def test_returns_httpx_client(self) -> None:
        """The factory returns an ``httpx.Client`` instance."""
        client = _build_client()
        assert isinstance(client, httpx.Client)
        client.close()

    def test_custom_timeout(self) -> None:
        """The timeout parameter is respected."""
        client = _build_client(timeout=5.0)
        assert client.timeout.connect == 5.0
        client.close()


# ---------------------------------------------------------------------------
# _fetch_noaa
# ---------------------------------------------------------------------------


class TestFetchNOAA:
    """Tests for ``_fetch_noaa`` with mocked HTTP responses."""

    def test_success_list_response(
        self, station_id: str, date_range: tuple[date, date], sample_noaa_records: list[dict[str, Any]]
    ) -> None:
        """A plain JSON list response is returned as records."""
        start, end = date_range
        mock_client = MagicMock(spec=httpx.Client)
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.headers = {"content-type": "application/json"}
        mock_response.json.return_value = sample_noaa_records
        mock_client.get.return_value = mock_response

        result = _fetch_noaa(mock_client, station_id, start, end)
        assert result == sample_noaa_records
        mock_client.get.assert_called_once()

    def test_success_dict_with_results(
        self, station_id: str, date_range: tuple[date, date], sample_noaa_records: list[dict[str, Any]]
    ) -> None:
        """A dict with ``results`` key unwraps the inner list."""
        start, end = date_range
        mock_client = MagicMock(spec=httpx.Client)
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.headers = {"content-type": "application/json"}
        mock_response.json.return_value = {"results": sample_noaa_records}
        mock_client.get.return_value = mock_response

        result = _fetch_noaa(mock_client, station_id, start, end)
        assert result == sample_noaa_records

    def test_404_raises_request_error(self, station_id: str, date_range: tuple[date, date]) -> None:
        """HTTP 404 is translated to ``NOAARequestError``."""
        start, end = date_range
        mock_client = MagicMock(spec=httpx.Client)
        mock_response = MagicMock()
        mock_response.status_code = 404
        mock_response.text = "Not Found"
        mock_client.get.return_value = mock_response

        with pytest.raises(NOAARequestError, match="404"):
            _fetch_noaa(mock_client, station_id, start, end)

    def test_500_raises_request_error(self, station_id: str, date_range: tuple[date, date]) -> None:
        """HTTP 5xx is translated to ``NOAARequestError``."""
        start, end = date_range
        mock_client = MagicMock(spec=httpx.Client)
        mock_response = MagicMock()
        mock_response.status_code = 503
        mock_response.text = "Service Unavailable"
        mock_client.get.return_value = mock_response

        with pytest.raises(NOAARequestError, match="503"):
            _fetch_noaa(mock_client, station_id, start, end)

    def test_network_error_raises_request_error(
        self, station_id: str, date_range: tuple[date, date]
    ) -> None:
        """An ``httpx.RequestError`` is wrapped in ``NOAARequestError``."""
        start, end = date_range
        mock_client = MagicMock(spec=httpx.Client)
        mock_client.get.side_effect = httpx.ConnectError("Connection refused")

        with pytest.raises(NOAARequestError, match="Network error"):
            _fetch_noaa(mock_client, station_id, start, end)

    def test_malformed_json_raises_parse_error(
        self, station_id: str, date_range: tuple[date, date]
    ) -> None:
        """Non-JSON body raises ``NOAAParseError``."""
        start, end = date_range
        mock_client = MagicMock(spec=httpx.Client)
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.headers = {"content-type": "application/json"}
        mock_response.json.side_effect = json.JSONDecodeError("msg", "doc", 0)
        mock_client.get.return_value = mock_response

        with pytest.raises(NOAAParseError, match="decode JSON"):
            _fetch_noaa(mock_client, station_id, start, end)

    def test_unexpected_structure_raises_parse_error(
        self, station_id: str, date_range: tuple[date, date]
    ) -> None:
        """An unexpected JSON shape raises ``NOAAParseError``."""
        start, end = date_range
        mock_client = MagicMock(spec=httpx.Client)
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.headers = {"content-type": "application/json"}
        mock_response.json.return_value = {"unexpected": "shape"}
        mock_client.get.return_value = mock_response

        with pytest.raises(NOAAParseError, match="Unexpected"):
            _fetch_noaa(mock_client, station_id, start, end)


# ---------------------------------------------------------------------------
# Temperature / datetime parsing
# ---------------------------------------------------------------------------


class TestParseTemperature:
    """Tests for ``_parse_temperature``."""

    def test_celsius_key(self) -> None:
        """Celsius value is returned directly."""
        assert _parse_temperature({"TMP_C": "22.5"}) == 22.5

    def test_fahrenheit_key_converts(self) -> None:
        """Fahrenheit value is converted to Celsius."""
        # 68 F = 20 C
        assert _parse_temperature({"TMP": "68.0"}) == pytest.approx(20.0, abs=0.01)

    def test_missing_returns_none(self) -> None:
        """Missing temperature fields return ``None``."""
        assert _parse_temperature({"other": "value"}) is None

    def test_non_numeric_returns_none(self) -> None:
        """Non-numeric temperature values return ``None``."""
        assert _parse_temperature({"TMP": "N/A"}) is None

    def test_hourly_dry_bulb_key(self) -> None:
        """The ``HourlyDryBulbTemperature`` key is recognised."""
        assert _parse_temperature({"HourlyDryBulbTemperature": "50.0"}) == pytest.approx(
            10.0, abs=0.01
        )


class TestParseObservationDatetime:
    """Tests for ``_parse_observation_datetime``."""

    def test_iso_format(self) -> None:
        """Standard ISO format is parsed correctly."""
        dt = _parse_observation_datetime({"DATE": "2024-06-01T12:30:00"})
        assert dt == datetime(2024, 6, 1, 12, 30, 0, tzinfo=UTC)

    def test_z_suffix(self) -> None:
        """ISO format with trailing Z is parsed correctly."""
        dt = _parse_observation_datetime({"DATE": "2024-06-01T12:30:00Z"})
        assert dt == datetime(2024, 6, 1, 12, 30, 0, tzinfo=UTC)

    def test_space_separator(self) -> None:
        """Space-separated format is parsed correctly."""
        dt = _parse_observation_datetime({"date": "2024-06-01 12:30:00"})
        assert dt == datetime(2024, 6, 1, 12, 30, 0, tzinfo=UTC)

    def test_missing_returns_none(self) -> None:
        """Missing date field returns ``None``."""
        assert _parse_observation_datetime({}) is None

    def test_unparseable_returns_none(self) -> None:
        """Unrecognised format returns ``None``."""
        assert _parse_observation_datetime({"DATE": "not-a-date"}) is None


# ---------------------------------------------------------------------------
# Hourly to daily max aggregation
# ---------------------------------------------------------------------------


class TestHourlyToDailyMax:
    """Tests for ``_hourly_to_daily_max``."""

    def test_computes_daily_max(self) -> None:
        """Maximum temperature per calendar day is extracted."""
        records = [
            {"DATE": "2024-06-01T00:00:00", "TMP": "50.0"},
            {"DATE": "2024-06-01T12:00:00", "TMP": "68.0"},  # max -> 20 C
            {"DATE": "2024-06-01T23:00:00", "TMP": "59.0"},
            {"DATE": "2024-06-02T10:00:00", "TMP": "77.0"},  # max -> 25 C
        ]
        result = _hourly_to_daily_max(records)
        assert result[date(2024, 6, 1)] == pytest.approx(20.0, abs=0.01)
        assert result[date(2024, 6, 2)] == pytest.approx(25.0, abs=0.01)

    def test_skips_records_without_datetime(self) -> None:
        """Records lacking a parseable date are ignored."""
        records = [
            {"DATE": "bad-date", "TMP": "100.0"},
            {"DATE": "2024-06-01T12:00:00", "TMP": "68.0"},
        ]
        result = _hourly_to_daily_max(records)
        assert len(result) == 1
        assert result[date(2024, 6, 1)] == pytest.approx(20.0, abs=0.01)

    def test_skips_records_without_temperature(self) -> None:
        """Records lacking a temperature are ignored."""
        records = [
            {"DATE": "2024-06-01T12:00:00", "other": "value"},
        ]
        result = _hourly_to_daily_max(records)
        assert date(2024, 6, 1) not in result

    def test_empty_input(self) -> None:
        """Empty record list returns an empty dictionary."""
        assert _hourly_to_daily_max([]) == {}

    def test_day_with_all_missing_temps(self) -> None:
        """A day with only unparseable temperatures maps to ``None``."""
        records = [
            {"DATE": "2024-06-01T00:00:00", "TMP": "N/A"},
            {"DATE": "2024-06-01T01:00:00", "TMP": "missing"},
        ]
        result = _hourly_to_daily_max(records)
        # No valid temps -> day not in dict at all (defaultdict behaviour)
        assert date(2024, 6, 1) not in result


# ---------------------------------------------------------------------------
# fetch_station_data (sync)
# ---------------------------------------------------------------------------


class TestFetchStationData:
    """Tests for the synchronous ``fetch_station_data`` entry point."""

    def test_success_no_cache(
        self,
        station_id: str,
        station_name: str,
        date_range: tuple[date, date],
        sample_noaa_records: list[dict[str, Any]],
        tmp_cache_dir: Path,
    ) -> None:
        """A successful fetch returns aligned dates and daily max temperatures."""
        start, end = date_range
        mock_client = MagicMock(spec=httpx.Client)
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.headers = {"content-type": "application/json"}
        mock_response.json.return_value = sample_noaa_records
        mock_client.get.return_value = mock_response

        result = fetch_station_data(
            station_id,
            station_name,
            start,
            end,
            use_cache=False,
            client=mock_client,
        )

        assert isinstance(result, StationData)
        assert result.station_id == station_id
        assert result.station_name == station_name
        assert len(result.dates) == 3
        assert result.dates == [date(2024, 6, 1), date(2024, 6, 2), date(2024, 6, 3)]
        # All three days should have a computed max temperature.
        assert all(t is not None for t in result.temperatures)
        assert len(result.temperatures) == 3
        assert result.coverage_ratio == 1.0

    def test_uses_cache_when_fresh(
        self,
        station_id: str,
        station_name: str,
        date_range: tuple[date, date],
        sample_noaa_records: list[dict[str, Any]],
        tmp_cache_dir: Path,
    ) -> None:
        """When a fresh cache exists the HTTP client is not invoked."""
        start, end = date_range
        cache_file = tmp_cache_dir / f"{station_id}_{start.isoformat()}_{end.isoformat()}.json"
        cache_file.parent.mkdir(parents=True, exist_ok=True)
        cache_file.write_text(json.dumps(sample_noaa_records))

        mock_client = MagicMock(spec=httpx.Client)

        result = fetch_station_data(
            station_id,
            station_name,
            start,
            end,
            use_cache=True,
            cache_dir=tmp_cache_dir,
            client=mock_client,
        )

        mock_client.get.assert_not_called()
        assert result.station_id == station_id
        assert len(result.dates) == 3

    def test_writes_cache_after_fetch(
        self,
        station_id: str,
        station_name: str,
        date_range: tuple[date, date],
        sample_noaa_records: list[dict[str, Any]],
        tmp_cache_dir: Path,
    ) -> None:
        """After a successful API call the response is written to cache."""
        start, end = date_range
        mock_client = MagicMock(spec=httpx.Client)
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.headers = {"content-type": "application/json"}
        mock_response.json.return_value = sample_noaa_records
        mock_client.get.return_value = mock_response

        fetch_station_data(
            station_id,
            station_name,
            start,
            end,
            use_cache=True,
            cache_dir=tmp_cache_dir,
            client=mock_client,
        )

        cache_file = tmp_cache_dir / f"{station_id}_{start.isoformat()}_{end.isoformat()}.json"
        assert cache_file.exists()
        assert json.loads(cache_file.read_text()) == sample_noaa_records

    def test_missing_data_returns_none_temperatures(
        self,
        station_id: str,
        station_name: str,
        date_range: tuple[date, date],
        tmp_cache_dir: Path,
    ) -> None:
        """Days with no observations produce ``None`` in the temperature list."""
        start, end = date_range
        # Only provide data for June 1st — June 2nd and 3rd will be missing.
        sparse_records = [
            {"DATE": "2024-06-01T12:00:00", "TMP": "68.0"},
        ]
        mock_client = MagicMock(spec=httpx.Client)
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.headers = {"content-type": "application/json"}
        mock_response.json.return_value = sparse_records
        mock_client.get.return_value = mock_response

        result = fetch_station_data(
            station_id,
            station_name,
            start,
            end,
            use_cache=False,
            client=mock_client,
        )

        assert result.dates == [date(2024, 6, 1), date(2024, 6, 2), date(2024, 6, 3)]
        assert result.temperatures[0] is not None
        assert result.temperatures[1] is None
        assert result.temperatures[2] is None
        assert result.coverage_ratio == pytest.approx(1 / 3)

    def test_invalid_date_range_raises(self, station_id: str, station_name: str) -> None:
        """`end` before `start` raises `ValueError`."""
        with pytest.raises(ValueError, match="must not be before"):
            fetch_station_data(
                station_id,
                station_name,
                date(2024, 6, 3),
                date(2024, 6, 1),
                use_cache=False,
            )

    def test_api_error_propagates(
        self,
        station_id: str,
        station_name: str,
        date_range: tuple[date, date],
    ) -> None:
        """HTTP errors from NOAA are surfaced as ``NOAARequestError``."""
        start, end = date_range
        mock_client = MagicMock(spec=httpx.Client)
        mock_response = MagicMock()
        mock_response.status_code = 500
        mock_response.text = "Internal Server Error"
        mock_client.get.return_value = mock_response

        with pytest.raises(NOAARequestError):
            fetch_station_data(
                station_id,
                station_name,
                start,
                end,
                use_cache=False,
                client=mock_client,
            )

    def test_closes_client_when_owned(
        self,
        station_id: str,
        station_name: str,
        date_range: tuple[date, date],
        sample_noaa_records: list[dict[str, Any]],
    ) -> None:
        """If no client is supplied, the internally created one is closed."""
        start, end = date_range
        mock_client = MagicMock(spec=httpx.Client)
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.headers = {"content-type": "application/json"}
        mock_response.json.return_value = sample_noaa_records
        mock_client.get.return_value = mock_response

        with patch("weather_forecast.fetcher.noaa._build_client", return_value=mock_client):
            fetch_station_data(
                station_id,
                station_name,
                start,
                end,
                use_cache=False,
            )

        mock_client.close.assert_called_once()

    def test_does_not_close_provided_client(
        self,
        station_id: str,
        station_name: str,
        date_range: tuple[date, date],
        sample_noaa_records: list[dict[str, Any]],
    ) -> None:
        """If a client is supplied by the caller it is not closed."""
        start, end = date_range
        mock_client = MagicMock(spec=httpx.Client)
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.headers = {"content-type": "application/json"}
        mock_response.json.return_value = sample_noaa_records
        mock_client.get.return_value = mock_response

        fetch_station_data(
            station_id,
            station_name,
            start,
            end,
            use_cache=False,
            client=mock_client,
        )

        mock_client.close.assert_not_called()

    def test_cache_read_failure_falls_back_to_api(
        self,
        station_id: str,
        station_name: str,
        date_range: tuple[date, date],
        sample_noaa_records: list[dict[str, Any]],
        tmp_cache_dir: Path,
    ) -> None:
        """A corrupt cache file triggers an API fetch rather than crashing."""
        start, end = date_range
        cache_file = tmp_cache_dir / f"{station_id}_{start.isoformat()}_{end.isoformat()}.json"
        cache_file.parent.mkdir(parents=True, exist_ok=True)
        cache_file.write_text("not json")  # corrupt

        mock_client = MagicMock(spec=httpx.Client)
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.headers = {"content-type": "application/json"}
        mock_response.json.return_value = sample_noaa_records
        mock_client.get.return_value = mock_response

        result = fetch_station_data(
            station_id,
            station_name,
            start,
            end,
            use_cache=True,
            cache_dir=tmp_cache_dir,
            client=mock_client,
        )

        mock_client.get.assert_called_once()
        assert len(result.dates) == 3


# ---------------------------------------------------------------------------
# fetch_station_data_async
# ---------------------------------------------------------------------------


class TestFetchStationDataAsync:
    """Tests for the async ``fetch_station_data_async`` entry point."""

    @pytest.mark.asyncio
    async def test_success_no_cache(
        self,
        station_id: str,
        station_name: str,
        date_range: tuple[date, date],
        sample_noaa_records: list[dict[str, Any]],
        tmp_cache_dir: Path,
    ) -> None:
        """Async fetch returns correct ``StationData``."""
        start, end = date_range

        with patch(
            "weather_forecast.fetcher.noaa.httpx.AsyncClient"
        ) as mock_async_client_cls:
            mock_response = MagicMock()
            mock_response.status_code = 200
            mock_response.json.return_value = sample_noaa_records

            mock_client = MagicMock()
            mock_client.get = AsyncMock(return_value=mock_response)
            mock_client.__aenter__ = AsyncMock(return_value=mock_client)
            mock_client.__aexit__ = AsyncMock(return_value=None)
            mock_async_client_cls.return_value = mock_client

            result = await fetch_station_data_async(
                station_id,
                station_name,
                start,
                end,
                use_cache=False,
            )

        assert isinstance(result, StationData)
        assert result.station_id == station_id
        assert len(result.dates) == 3
        assert all(t is not None for t in result.temperatures)

    @pytest.mark.asyncio
    async def test_uses_cache_when_fresh(
        self,
        station_id: str,
        station_name: str,
        date_range: tuple[date, date],
        sample_noaa_records: list[dict[str, Any]],
        tmp_cache_dir: Path,
    ) -> None:
        """Fresh cache bypasses the async HTTP call entirely."""
        start, end = date_range
        cache_file = tmp_cache_dir / f"{station_id}_{start.isoformat()}_{end.isoformat()}.json"
        cache_file.parent.mkdir(parents=True, exist_ok=True)
        cache_file.write_text(json.dumps(sample_noaa_records))

        with patch(
            "weather_forecast.fetcher.noaa.httpx.AsyncClient"
        ) as mock_async_client_cls:
            result = await fetch_station_data_async(
                station_id,
                station_name,
                start,
                end,
                use_cache=True,
                cache_dir=tmp_cache_dir,
            )

        mock_async_client_cls.assert_not_called()
        assert result.station_id == station_id
        assert len(result.dates) == 3

    @pytest.mark.asyncio
    async def test_api_error_propagates(
        self,
        station_id: str,
        station_name: str,
        date_range: tuple[date, date],
    ) -> None:
        """Async HTTP errors are surfaced as ``NOAARequestError``."""
        start, end = date_range

        with patch(
            "weather_forecast.fetcher.noaa.httpx.AsyncClient"
        ) as mock_async_client_cls:
            mock_response = MagicMock()
            mock_response.status_code = 404
            mock_response.text = "Not Found"

            mock_client = MagicMock()
            mock_client.get = AsyncMock(return_value=mock_response)
            mock_client.__aenter__ = AsyncMock(return_value=mock_client)
            mock_client.__aexit__ = AsyncMock(return_value=None)
            mock_async_client_cls.return_value = mock_client

            with pytest.raises(NOAARequestError, match="404"):
                await fetch_station_data_async(
                    station_id,
                    station_name,
                    start,
                    end,
                    use_cache=False,
                )

    @pytest.mark.asyncio
    async def test_invalid_date_range_raises(
        self, station_id: str, station_name: str
    ) -> None:
        """`end` before `start` raises `ValueError` in async path."""
        with pytest.raises(ValueError, match="must not be before"):
            await fetch_station_data_async(
                station_id,
                station_name,
                date(2024, 6, 3),
                date(2024, 6, 1),
                use_cache=False,
            )


# ---------------------------------------------------------------------------
# StationData model integration
# ---------------------------------------------------------------------------


class TestStationDataModel:
    """Tests exercising the ``StationData`` Pydantic model directly."""

    def test_valid_temperatures_property(self) -> None:
        """``valid_temperatures`` excludes ``None`` entries."""
        data = StationData(
            station_id="037720099999",
            station_name="London Heathrow",
            dates=[date(2024, 6, 1), date(2024, 6, 2), date(2024, 6, 3)],
            temperatures=[20.0, None, 22.5],
            source_url="https://example.com/noaa",
        )
        assert data.valid_temperatures == [20.0, 22.5]

    def test_coverage_ratio_full(self) -> None:
        """Coverage ratio is 1.0 when all days have data."""
        data = StationData(
            station_id="037720099999",
            station_name="London Heathrow",
            dates=[date(2024, 6, 1), date(2024, 6, 2)],
            temperatures=[20.0, 21.0],
            source_url="https://example.com/noaa",
        )
        assert data.coverage_ratio == 1.0

    def test_coverage_ratio_partial(self) -> None:
        """Coverage ratio reflects the proportion of non-missing days."""
        data = StationData(
            station_id="037720099999",
            station_name="London Heathrow",
            dates=[date(2024, 6, 1), date(2024, 6, 2), date(2024, 6, 3)],
            temperatures=[20.0, None, None],
            source_url="https://example.com/noaa",
        )
        assert data.coverage_ratio == pytest.approx(1 / 3)

    def test_coverage_ratio_empty(self) -> None:
        """Coverage ratio is 0.0 when there are no dates at all."""
        data = StationData(
            station_id="037720099999",
            station_name="London Heathrow",
            dates=[],
            temperatures=[],
            source_url="https://example.com/noaa",
        )
        assert data.coverage_ratio == 0.0

    def test_frozen_model(self) -> None:
        """The model is immutable after creation."""
        data = StationData(
            station_id="037720099999",
            station_name="London Heathrow",
            dates=[date(2024, 6, 1)],
            temperatures=[20.0],
            source_url="https://example.com/noaa",
        )
        with pytest.raises(Exception):
            data.station_id = "other"

    def test_mismatched_lengths_raises(self) -> None:
        """Mismatched ``dates`` and ``temperatures`` lengths fail validation."""
        with pytest.raises(Exception):
            StationData(
                station_id="037720099999",
                station_name="London Heathrow",
                dates=[date(2024, 6, 1), date(2024, 6, 2)],
                temperatures=[20.0],
                source_url="https://example.com/noaa",
            )

    def test_empty_station_id_raises(self) -> None:
        """Empty station_id fails Pydantic validation."""
        with pytest.raises(Exception):
            StationData(
                station_id="",
                station_name="London Heathrow",
                dates=[date(2024, 6, 1)],
                temperatures=[20.0],
                source_url="https://example.com/noaa",
            )


# ---------------------------------------------------------------------------
# Exception hierarchy
# ---------------------------------------------------------------------------


class TestExceptionHierarchy:
    """Tests ensuring the custom exception hierarchy behaves correctly."""

    def test_all_inherit_noaa_error(self) -> None:
        """All custom exceptions inherit from ``NOAAError``."""
        assert issubclass(NOAARequestError, NOAAError)
        assert issubclass(NOAAParseError, NOAAError)
        assert issubclass(NOAACacheError, NOAAError)

    def test_exception_chaining(self) -> None:
        """Original exceptions are preserved via ``__cause__``."""
        original = ValueError("original")
        try:
            raise NOAARequestError("wrapped") from original
        except NOAARequestError as wrapped:
            assert wrapped.__cause__ is original
