"""NOAA ISD (Integrated Surface Database) station data fetcher.

Fetches historical hourly weather observations from NOAA NCEI and derives
daily maximum or minimum temperatures for bias-correction calibration.

The :class:`NoaaClient` owns a :class:`ForecastCache` (in-memory,
TTL-bounded) and exposes :meth:`fetch_station_data` (sync) and
:meth:`fetch_station_data_async` as instance methods. It replaces the
previous module-level functions that cached to
``data/historical/*.json`` — that on-disk cache broke in Docker when
the container user (uid 1000) could not write to a bind mount owned
by the host user.
"""

from __future__ import annotations

import hashlib
import json
from collections import defaultdict
from datetime import UTC, date, datetime, timedelta
from typing import Any

import httpx
from loguru import logger
from pydantic import BaseModel, Field, HttpUrl

from weather_forecast.fetcher.cache import ForecastCache
from weather_forecast.models.forecast import StationData
from weather_forecast.models.market import TempMetric

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

NOAA_DATA_URL = "https://www.ncei.noaa.gov/access/services/data/v1"
DEFAULT_DATASET = "global-hourly"
DEFAULT_FORMAT = "json"
DEFAULT_CACHE_TTL_HOURS = 24.0 * 7.0  # 7 days, same as the previous on-disk default

# Temperature field names used by NOAA global-hourly JSON responses.
# ``TMP`` is the ISD air-temperature field: signed tenths of °C plus an
# optional quality code (e.g. ``+0120,1`` → 12.0°C). Plain Fahrenheit
# fields still appear on some ASOS-derived products.
_TEMP_ISD_KEYS = ("TMP",)
_TEMP_F_KEYS = ("TEMP", "HourlyDryBulbTemperature")
_TEMP_C_KEYS = ("TMP_C", "HourlyDryBulbTemperature_C")
_ISD_MISSING_TENTHS = 9999


# ---------------------------------------------------------------------------
# Exceptions
# ---------------------------------------------------------------------------


class NOAAError(Exception):
    """Base exception for NOAA fetcher errors."""


class NOAARequestError(NOAAError):
    """Raised when the HTTP request to NOAA fails after retries."""


class NOAAParseError(NOAAError):
    """Raised when the NOAA response cannot be parsed."""


# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------


class NoaaClientConfig(BaseModel):
    """Tuning knobs for :class:`NoaaClient`.

    Attributes:
        cache_ttl_hours: TTL for cached station observations. The
            historical data does not change once published, so a
            multi-day default is appropriate.
        request_timeout_seconds: Per-request httpx timeout.
        max_retries: Number of transport-level retries (httpx's
            ``HTTPTransport(retries=...)``).
    """

    cache_ttl_hours: float = Field(default=DEFAULT_CACHE_TTL_HOURS, gt=0.0)
    request_timeout_seconds: float = Field(default=30.0, gt=0.0)
    max_retries: int = Field(default=3, ge=0)


# ---------------------------------------------------------------------------
# Cache key helper (private)
# ---------------------------------------------------------------------------


def _cache_key(station_id: str, start: date, end: date) -> str:
    """Build a deterministic cache key for a station date-range fetch."""
    payload = f"noaa:{station_id}:{start.isoformat()}:{end.isoformat()}"
    return hashlib.sha256(payload.encode()).hexdigest()[:16]


# ---------------------------------------------------------------------------
# HTTP client builders
# ---------------------------------------------------------------------------


def _build_client(config: NoaaClientConfig) -> httpx.Client:
    """Create a sync ``httpx.Client`` with sensible defaults."""
    transport = httpx.HTTPTransport(retries=config.max_retries)
    return httpx.Client(timeout=config.request_timeout_seconds, transport=transport)


def _build_async_client(config: NoaaClientConfig) -> httpx.AsyncClient:
    """Create an ``httpx.AsyncClient`` with sensible defaults."""
    transport = httpx.AsyncHTTPTransport(retries=config.max_retries)
    return httpx.AsyncClient(timeout=config.request_timeout_seconds, transport=transport)


# ---------------------------------------------------------------------------
# HTTP fetch (shared between sync and async paths)
# ---------------------------------------------------------------------------


def _parse_status_error(
    response: httpx.Response,
    station_id: str,
    start: date,
    end: date,
) -> None:
    """Raise :class:`NOAARequestError` for non-2xx status codes."""
    if response.status_code == 404:
        raise NOAARequestError(
            f"NOAA returned 404 for station {station_id} "
            f"(range {start.isoformat()} to {end.isoformat()}). "
            "Station may not exist or may have no data for the requested period."
        )
    if response.status_code >= 500:
        raise NOAARequestError(f"NOAA server error {response.status_code} for station {station_id}")
    if response.status_code != 200:
        raise NOAARequestError(
            f"NOAA returned HTTP {response.status_code} for station {station_id}: "
            f"{response.text[:200]}"
        )


def _extract_records(payload: Any, station_id: str) -> list[dict[str, Any]]:
    """Normalize a decoded JSON payload to a list of observation records."""
    if isinstance(payload, dict) and "results" in payload:
        records = payload["results"]
    elif isinstance(payload, list):
        records = payload
    else:
        raise NOAAParseError(
            f"Unexpected NOAA JSON structure for station {station_id}: "
            f"expected list or dict with 'results', got {type(payload).__name__}"
        )
    if not isinstance(records, list):
        raise NOAAParseError(
            f"NOAA records for station {station_id} are not a list (got {type(records).__name__})"
        )
    return records


def _fetch_noaa_sync(
    client: httpx.Client,
    station_id: str,
    start: date,
    end: date,
) -> list[dict[str, Any]]:
    """Perform the synchronous HTTP GET to NOAA NCEI data service."""
    params = {
        "dataset": DEFAULT_DATASET,
        "stations": station_id,
        "startDate": start.isoformat(),
        "endDate": end.isoformat(),
        "format": DEFAULT_FORMAT,
    }

    logger.debug(
        "Fetching NOAA data",
        extra={
            "station_id": station_id,
            "start": start.isoformat(),
            "end": end.isoformat(),
            "url": NOAA_DATA_URL,
        },
    )

    try:
        response = client.get(NOAA_DATA_URL, params=params)
    except httpx.RequestError as exc:
        raise NOAARequestError(
            f"Network error fetching NOAA data for station {station_id}: {exc}"
        ) from exc

    _parse_status_error(response, station_id, start, end)

    try:
        payload = response.json()
    except json.JSONDecodeError as exc:
        raise NOAAParseError(
            f"Failed to decode JSON response for station {station_id}: {exc}"
        ) from exc

    return _extract_records(payload, station_id)


async def _fetch_noaa_async(
    client: httpx.AsyncClient,
    station_id: str,
    start: date,
    end: date,
) -> list[dict[str, Any]]:
    """Perform the asynchronous HTTP GET to NOAA NCEI data service."""
    params = {
        "dataset": DEFAULT_DATASET,
        "stations": station_id,
        "startDate": start.isoformat(),
        "endDate": end.isoformat(),
        "format": DEFAULT_FORMAT,
    }

    logger.debug(
        "Fetching NOAA data (async)",
        extra={
            "station_id": station_id,
            "start": start.isoformat(),
            "end": end.isoformat(),
            "url": NOAA_DATA_URL,
        },
    )

    try:
        response = await client.get(NOAA_DATA_URL, params=params)
    except httpx.RequestError as exc:
        raise NOAARequestError(
            f"Network error fetching NOAA data for station {station_id}: {exc}"
        ) from exc

    _parse_status_error(response, station_id, start, end)

    try:
        payload = response.json()
    except json.JSONDecodeError as exc:
        raise NOAAParseError(
            f"Failed to decode JSON response for station {station_id}: {exc}"
        ) from exc

    return _extract_records(payload, station_id)


# ---------------------------------------------------------------------------
# Temperature parsing
# ---------------------------------------------------------------------------


def _parse_isd_temperature(raw: Any) -> float | None:
    """Parse an ISD ``TMP`` value into Celsius.

    ISD encodes air temperature as signed tenths of a degree Celsius, often
    with a comma-separated quality flag (``+0120,1`` → 12.0°C). The missing
    sentinel is ``±9999``.

    Args:
        raw: Raw ``TMP`` field from a NOAA global-hourly record.

    Returns:
        Temperature in Celsius, or ``None`` if missing/unparseable.
    """
    if raw is None:
        return None
    text = str(raw).strip()
    if not text or text in {"N/A", "missing", "null"}:
        return None
    if "," in text:
        text = text.split(",", 1)[0].strip()
    try:
        tenths = int(text)
    except ValueError:
        return None
    if abs(tenths) >= _ISD_MISSING_TENTHS:
        return None
    return tenths / 10.0


def _parse_temperature(record: dict[str, Any]) -> float | None:
    """Extract the temperature in Celsius from a single NOAA observation record.

    Prefers ISD ``TMP`` (tenths °C), then explicit Celsius keys, then
    Fahrenheit keys converted to Celsius.

    Args:
        record: A single observation dictionary from the NOAA API.

    Returns:
        Temperature in Celsius, or ``None`` if the record has no readable
        temperature field.
    """
    for key in _TEMP_ISD_KEYS:
        raw = record.get(key)
        if raw is not None:
            parsed = _parse_isd_temperature(raw)
            if parsed is not None:
                return parsed

    for key in _TEMP_C_KEYS:
        raw = record.get(key)
        if raw is not None:
            try:
                return float(raw)
            except (ValueError, TypeError):
                continue

    for key in _TEMP_F_KEYS:
        raw = record.get(key)
        if raw is not None:
            try:
                temp_f = float(raw)
                return (temp_f - 32.0) * 5.0 / 9.0
            except (ValueError, TypeError):
                continue

    return None


def count_valid_observation_days(station_data: StationData) -> int:
    """Count days with a non-null temperature in ``station_data``."""
    return sum(1 for temp in station_data.temperatures if temp is not None)


def _parse_observation_datetime(record: dict[str, Any]) -> datetime | None:
    """Parse the observation timestamp from a NOAA record."""
    raw = record.get("DATE") or record.get("date") or record.get("Date")
    if not raw:
        return None
    for fmt in ("%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%SZ"):
        try:
            return datetime.strptime(str(raw), fmt).replace(tzinfo=UTC)
        except ValueError:
            continue
    return None


def _hourly_to_daily_extreme(
    records: list[dict[str, Any]],
    metric: TempMetric,
) -> dict[date, float | None]:
    """Aggregate hourly observations into daily high or low temperatures.

    Args:
        records: List of raw NOAA observation records.
        metric: Whether to take the daily maximum (``TempMetric.HIGH``) or
            minimum (``TempMetric.LOW``) across hourly readings.

    Returns:
        Mapping from calendar date to the extreme temperature observed on
        that day.  Dates with no valid temperature readings map to ``None``.
    """
    temps_by_date: dict[date, list[float]] = defaultdict(list)

    for record in records:
        obs_dt = _parse_observation_datetime(record)
        if obs_dt is None:
            continue
        temp = _parse_temperature(record)
        if temp is not None:
            temps_by_date[obs_dt.date()].append(temp)

    aggregate = max if metric is TempMetric.HIGH else min
    daily_extreme: dict[date, float | None] = {}
    for d, temps in temps_by_date.items():
        daily_extreme[d] = aggregate(temps) if temps else None

    return daily_extreme


def _build_station_data(
    station_id: str,
    station_name: str,
    start: date,
    end: date,
    records: list[dict[str, Any]],
    metric: TempMetric = TempMetric.HIGH,
) -> StationData:
    """Build a :class:`StationData` from raw records, aligning missing days with ``None``.

    Args:
        station_id: NOAA ISD station identifier.
        station_name: Human-readable station name.
        start: Start of the requested date range (inclusive).
        end: End of the requested date range (inclusive).
        records: Raw hourly NOAA observation records (cached or freshly fetched).
        metric: Daily high vs low extreme to derive from hourly readings.
    """
    daily_extreme = _hourly_to_daily_extreme(records, metric)

    dates: list[date] = []
    temperatures: list[float | None] = []
    current = start
    while current <= end:
        dates.append(current)
        temperatures.append(daily_extreme.get(current))
        current += timedelta(days=1)

    missing_count = sum(1 for t in temperatures if t is None)
    if missing_count > 0:
        logger.warning(
            "Missing temperature data for some dates",
            extra={
                "station_id": station_id,
                "missing_dates": missing_count,
                "total_dates": len(dates),
            },
        )

    source_url = (
        f"{NOAA_DATA_URL}?dataset={DEFAULT_DATASET}"
        f"&stations={station_id}"
        f"&startDate={start.isoformat()}"
        f"&endDate={end.isoformat()}"
        f"&format={DEFAULT_FORMAT}"
    )

    return StationData(
        station_id=station_id,
        station_name=station_name,
        dates=dates,
        temperatures=temperatures,
        metric=metric,
        source_url=HttpUrl(source_url),
    )


# ---------------------------------------------------------------------------
# Client
# ---------------------------------------------------------------------------


class NoaaClient:
    """Sync + async client for the NOAA NCEI ISD data service.

    Owns a :class:`ForecastCache` (constructed with the config's TTL
    if not provided) and reads from / writes to it automatically on
    every fetch. The cache is process-local; cache hits are shared
    across all callers using the same client.

    Typical usage (constructed once in
    :func:`weather_forecast.jobs.scheduler.start_scheduler`)::

        client = NoaaClient(settings.noaa)
        station = client.fetch_station_data("03772099999", "London", start, end)
        # Or async:
        station = await client.fetch_station_data_async("03772099999", "London", start, end)

    Attributes:
        config: Effective client configuration.
    """

    def __init__(
        self,
        config: NoaaClientConfig | None = None,
        cache: ForecastCache | None = None,
    ) -> None:
        """Initialize the client.

        Args:
            config: Client tuning. Defaults to :class:`NoaaClientConfig`
                with the library defaults (7-day TTL, 30s timeout,
                3 transport retries).
            cache: Optional shared cache. If omitted, a cache with
                ``config.cache_ttl_hours`` is constructed and owned by
                this client.
        """
        self.config = config or NoaaClientConfig()
        self._cache = (
            cache
            if cache is not None
            else ForecastCache(
                ttl_hours=self.config.cache_ttl_hours,
            )
        )

    # ------------------------------------------------------------------
    # Cache management
    # ------------------------------------------------------------------

    def clear_cache(self) -> int:
        """Remove all cached station observations.

        Returns:
            Number of cache entries removed.
        """
        return self._cache.clear()

    def __len__(self) -> int:
        """Return the current number of cached entries."""
        return len(self._cache)

    async def resolve_calibration_window(
        self,
        station_id: str,
        station_name: str,
        historical_days: int,
        *,
        as_of: date | None = None,
        min_valid_days: int = 30,
        max_lag_days: int = 750,
        probe_days: int = 7,
        seasonal_lookback_years: int = 3,
    ) -> tuple[date, date]:
        """Find a ``[start, end]`` window with enough NOAA observations.

        Tries, in order:

        1. ``[as_of - historical_days, as_of]``
        2. The same calendar window 1..N years earlier (seasonal match —
           preferred when NCEI ingest has multi-month gaps)
        3. Coarse backward probes until any observations appear

        Args:
            station_id: NOAA ISD station identifier.
            station_name: Human-readable station name.
            historical_days: Desired calibration window length in days.
            as_of: Nominal end date (defaults to today UTC calendar date).
            min_valid_days: Minimum non-null daily extremes required.
            max_lag_days: How far before ``as_of`` to search for data.
            probe_days: Minimum probe width; actual probes use at least
                30 days to limit NCEI round-trips under long ingest lag.
            seasonal_lookback_years: Prior years to try before free-form
                lag probing.

        Returns:
            Inclusive ``(start_date, end_date)`` suitable for bias jobs.

        Raises:
            NOAAParseError: If no usable observations exist within
                ``max_lag_days`` of ``as_of``.
        """
        if historical_days <= 0:
            raise ValueError("historical_days must be positive")
        if as_of is None:
            as_of = date.today()

        async def _try_window(end: date) -> tuple[date, date] | None:
            start = end - timedelta(days=historical_days)
            station = await self.fetch_station_data_async(
                station_id=station_id,
                station_name=station_name,
                start=start,
                end=end,
                metric=TempMetric.HIGH,
            )
            if count_valid_observation_days(station) >= min_valid_days:
                return start, end
            return None

        resolved = await _try_window(as_of)
        if resolved is not None:
            return resolved

        logger.warning(
            "NOAA window ending {} for {} lacks {} valid day(s); "
            "trying seasonal prior-year windows then lag probe (max {}d)",
            as_of.isoformat(),
            station_id,
            min_valid_days,
            max_lag_days,
        )

        for years_back in range(1, max(0, seasonal_lookback_years) + 1):
            try:
                seasonal_end = as_of.replace(year=as_of.year - years_back)
            except ValueError:
                # Feb 29 on non-leap prior year → Feb 28.
                seasonal_end = as_of.replace(month=2, day=28, year=as_of.year - years_back)
            seasonal = await _try_window(seasonal_end)
            if seasonal is not None:
                logger.info(
                    "Using seasonal NOAA calibration window {}..{} for {} "
                    "({} year(s) before as_of={})",
                    seasonal[0].isoformat(),
                    seasonal[1].isoformat(),
                    station_id,
                    years_back,
                    as_of.isoformat(),
                )
                return seasonal

        earliest = as_of - timedelta(days=max_lag_days)
        # Coarse monthly probes — weekly stepping was too chatty against NCEI
        # when the ingest lag is hundreds of days.
        probe_span = max(probe_days, 30)
        probe_end = as_of - timedelta(days=1)
        while probe_end >= earliest:
            probe_start = max(earliest, probe_end - timedelta(days=probe_span - 1))
            probe = await self.fetch_station_data_async(
                station_id=station_id,
                station_name=station_name,
                start=probe_start,
                end=probe_end,
                metric=TempMetric.HIGH,
            )
            observed = [
                obs_date
                for obs_date, temp in zip(probe.dates, probe.temperatures, strict=False)
                if temp is not None
            ]
            if observed:
                end_date = max(observed)
                start_date = end_date - timedelta(days=historical_days)
                logger.info(
                    "Using lagged NOAA calibration window {}..{} for {} "
                    "({} day(s) behind as_of={})",
                    start_date.isoformat(),
                    end_date.isoformat(),
                    station_id,
                    (as_of - end_date).days,
                    as_of.isoformat(),
                )
                return start_date, end_date
            probe_end = probe_start - timedelta(days=1)

        raise NOAAParseError(
            f"No NOAA observations for station {station_id} within "
            f"{max_lag_days} day(s) before {as_of.isoformat()}"
        )

    # ------------------------------------------------------------------
    # Public sync API
    # ------------------------------------------------------------------

    def fetch_station_data(
        self,
        station_id: str,
        station_name: str,
        start: date,
        end: date,
        metric: TempMetric = TempMetric.HIGH,
        *,
        client: httpx.Client | None = None,
    ) -> StationData:
        """Fetch historical daily high or low temperatures from NOAA ISD (sync).

        Raw hourly observations are cached once per station and date range;
        both ``TempMetric.HIGH`` and ``TempMetric.LOW`` can be derived from
        the same cached fetch.

        Args:
            station_id: NOAA ISD station identifier (e.g. ``"037720099999"``).
            station_name: Human-readable station name (e.g. ``"London Heathrow"``).
            start: Start of the date range (inclusive).
            end: End of the date range (inclusive).
            metric: Daily high vs low extreme to derive from hourly readings.
            client: Optional ``httpx.Client`` to reuse across calls.

        Returns:
            A ``StationData`` model containing daily temperatures for
            every calendar date in the requested range. Missing days are
            represented by ``None`` entries so ``dates`` and
            ``temperatures`` remain aligned.

        Raises:
            NOAARequestError: If the HTTP request fails after retries.
            NOAAParseError: If the response cannot be parsed.
        """
        if end < start:
            raise ValueError(f"end date {end} must not be before start date {start}")

        key = _cache_key(station_id, start, end)
        cached = self._cache.get(key)
        if cached is not None and isinstance(cached, list):
            return _build_station_data(station_id, station_name, start, end, cached, metric)

        own_client = client is None
        http_client = client or _build_client(self.config)
        try:
            records = _fetch_noaa_sync(http_client, station_id, start, end)
        finally:
            if own_client:
                http_client.close()

        self._cache.set(key, records)
        return _build_station_data(station_id, station_name, start, end, records, metric)

    # ------------------------------------------------------------------
    # Public async API
    # ------------------------------------------------------------------

    async def fetch_station_data_async(
        self,
        station_id: str,
        station_name: str,
        start: date,
        end: date,
        metric: TempMetric = TempMetric.HIGH,
    ) -> StationData:
        """Fetch historical daily high or low temperatures from NOAA ISD (async).

        Raw hourly observations are cached once per station and date range;
        both ``TempMetric.HIGH`` and ``TempMetric.LOW`` can be derived from
        the same cached fetch.

        Args:
            station_id: NOAA ISD station identifier.
            station_name: Human-readable station name.
            start: Start of the date range (inclusive).
            end: End of the date range (inclusive).
            metric: Daily high vs low extreme to derive from hourly readings.

        Returns:
            A ``StationData`` model containing daily temperatures for the
            requested metric.

        Raises:
            NOAARequestError: If the HTTP request fails after retries.
            NOAAParseError: If the response cannot be parsed.
        """
        if end < start:
            raise ValueError(f"end date {end} must not be before start date {start}")

        key = _cache_key(station_id, start, end)
        cached = self._cache.get(key)
        if cached is not None and isinstance(cached, list):
            return _build_station_data(station_id, station_name, start, end, cached, metric)

        async with _build_async_client(self.config) as http_client:
            records = await _fetch_noaa_async(http_client, station_id, start, end)

        self._cache.set(key, records)
        return _build_station_data(station_id, station_name, start, end, records, metric)


__all__ = [
    "NOAA_DATA_URL",
    "DEFAULT_DATASET",
    "DEFAULT_FORMAT",
    "DEFAULT_CACHE_TTL_HOURS",
    "NOAAError",
    "NOAARequestError",
    "NOAAParseError",
    "NoaaClient",
    "NoaaClientConfig",
    "count_valid_observation_days",
]
