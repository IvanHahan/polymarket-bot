"""NOAA ISD (Integrated Surface Database) station data fetcher.

Fetches historical hourly weather observations from NOAA NCEI and derives
daily maximum temperatures for bias-correction calibration.
"""

from __future__ import annotations

import json
import logging
from collections import defaultdict
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx

from weather_forecast.models.forecast import StationData

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

NOAA_DATA_URL = "https://www.ncei.noaa.gov/access/services/data/v1"
DEFAULT_DATASET = "global-hourly"
DEFAULT_FORMAT = "json"
CACHE_TTL_DAYS = 7
CACHE_DIR = Path("data/historical")

# Temperature field names used by NOAA global-hourly JSON responses.
# The API may report temperature in either Fahrenheit or Celsius depending
# on the station; we handle both.
_TEMP_F_KEYS = ("TMP", "TEMP", "HourlyDryBulbTemperature")
_TEMP_C_KEYS = ("TMP_C", "HourlyDryBulbTemperature_C")


# ---------------------------------------------------------------------------
# Exceptions
# ---------------------------------------------------------------------------


class NOAAError(Exception):
    """Base exception for NOAA fetcher errors."""


class NOAARequestError(NOAAError):
    """Raised when the HTTP request to NOAA fails after retries."""


class NOAAParseError(NOAAError):
    """Raised when the NOAA response cannot be parsed."""


class NOAACacheError(NOAAError):
    """Raised when a cache read/write operation fails."""


# ---------------------------------------------------------------------------
# Cache helpers
# ---------------------------------------------------------------------------


def _cache_path(station_id: str, start: date, end: date) -> Path:
    """Return the filesystem path for a cached NOAA response.

    Args:
        station_id: NOAA ISD station identifier.
        start: Start of the requested date range.
        end: End of the requested date range.

    Returns:
        Path to the cache file.
    """
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    filename = f"{station_id}_{start.isoformat()}_{end.isoformat()}.json"
    return CACHE_DIR / filename


def _cache_is_fresh(cache_path: Path, ttl_days: int = CACHE_TTL_DAYS) -> bool:
    """Check whether a cached file is still within its TTL.

    Args:
        cache_path: Path to the cache file.
        ttl_days: Maximum age of the cache in days.

    Returns:
        True if the file exists and is younger than ``ttl_days``.
    """
    if not cache_path.exists():
        return False
    mtime = datetime.fromtimestamp(cache_path.stat().st_mtime, tz=UTC)
    return datetime.now(UTC) - mtime < timedelta(days=ttl_days)


def _read_cache(cache_path: Path) -> list[dict[str, Any]]:
    """Read cached NOAA response data from disk.

    Args:
        cache_path: Path to the cache file.

    Returns:
        List of observation records.

    Raises:
        NOAACacheError: If the cache file cannot be read or parsed.
    """
    try:
        with open(cache_path, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, json.JSONDecodeError) as exc:
        raise NOAACacheError(f"Failed to read cache {cache_path}: {exc}") from exc

    if not isinstance(data, list):
        raise NOAACacheError(f"Cache {cache_path} does not contain a JSON list")
    return data


def _write_cache(cache_path: Path, records: list[dict[str, Any]]) -> None:
    """Write NOAA response data to the filesystem cache.

    Args:
        cache_path: Path to the cache file.
        records: List of observation records to persist.

    Raises:
        NOAACacheError: If the file cannot be written.
    """
    try:
        with open(cache_path, "w", encoding="utf-8") as fh:
            json.dump(records, fh, indent=2)
    except OSError as exc:
        raise NOAACacheError(f"Failed to write cache {cache_path}: {exc}") from exc


# ---------------------------------------------------------------------------
# HTTP client with retries
# ---------------------------------------------------------------------------


def _build_client(timeout: float = 30.0) -> httpx.Client:
    """Create an ``httpx.Client`` with sensible defaults.

    Args:
        timeout: Request timeout in seconds.

    Returns:
        Configured HTTP client.
    """
    transport = httpx.HTTPTransport(retries=3)
    return httpx.Client(timeout=timeout, transport=transport)


def _fetch_noaa(
    client: httpx.Client,
    station_id: str,
    start: date,
    end: date,
    dataset: str = DEFAULT_DATASET,
    data_format: str = DEFAULT_FORMAT,
) -> list[dict[str, Any]]:
    """Perform the HTTP GET to NOAA NCEI data service.

    Args:
        client: HTTP client to use for the request.
        station_id: NOAA ISD station identifier.
        start: Start of the date range (inclusive).
        end: End of the date range (inclusive).
        dataset: NOAA dataset name (default ``global-hourly``).
        data_format: Response format (``json`` or ``csv``).

    Returns:
        Raw list of observation records from the NOAA API.

    Raises:
        NOAARequestError: If the request fails or returns an unexpected status.
        NOAAParseError: If the response body cannot be parsed.
    """
    params = {
        "dataset": dataset,
        "stations": station_id,
        "startDate": start.isoformat(),
        "endDate": end.isoformat(),
        "format": data_format,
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

    if response.status_code == 404:
        # Station not found or no data for the range — not retryable.
        raise NOAARequestError(
            f"NOAA returned 404 for station {station_id} "
            f"(range {start.isoformat()} to {end.isoformat()}). "
            "Station may not exist or may have no data for the requested period."
        )

    if response.status_code >= 500:
        raise NOAARequestError(
            f"NOAA server error {response.status_code} for station {station_id}"
        )

    if response.status_code != 200:
        raise NOAARequestError(
            f"NOAA returned HTTP {response.status_code} for station {station_id}: "
            f"{response.text[:200]}"
        )

    content_type = response.headers.get("content-type", "")

    if "application/json" in content_type or data_format == "json":
        try:
            payload = response.json()
        except json.JSONDecodeError as exc:
            raise NOAAParseError(
                f"Failed to decode JSON response for station {station_id}: {exc}"
            ) from exc

        if isinstance(payload, dict) and "results" in payload:
            records = payload["results"]
        elif isinstance(payload, list):
            records = payload
        else:
            raise NOAAParseError(
                f"Unexpected NOAA JSON structure for station {station_id}: "
                f"expected list or dict with 'results', got {type(payload).__name__}"
            )
    else:
        # CSV fallback — not implemented in this version.
        raise NOAAParseError(
            f"CSV parsing not implemented; station {station_id} returned {content_type}"
        )

    if not isinstance(records, list):
        raise NOAAParseError(
            f"NOAA records for station {station_id} are not a list "
            f"(got {type(records).__name__})"
        )

    return records


# ---------------------------------------------------------------------------
# Temperature parsing
# ---------------------------------------------------------------------------


def _parse_temperature(record: dict[str, Any]) -> float | None:
    """Extract the temperature in Celsius from a single NOAA observation record.

    NOAA global-hourly records may contain temperature under several keys
    depending on the station and dataset version.  This function tries the
    most common ones and converts Fahrenheit to Celsius when necessary.

    Args:
        record: A single observation dictionary from the NOAA API.

    Returns:
        Temperature in Celsius, or ``None`` if the record has no readable
        temperature field.
    """
    # Try Celsius keys first.
    for key in _TEMP_C_KEYS:
        raw = record.get(key)
        if raw is not None:
            try:
                return float(raw)
            except (ValueError, TypeError):
                continue

    # Try Fahrenheit keys and convert.
    for key in _TEMP_F_KEYS:
        raw = record.get(key)
        if raw is not None:
            try:
                temp_f = float(raw)
                return (temp_f - 32.0) * 5.0 / 9.0
            except (ValueError, TypeError):
                continue

    return None


def _parse_observation_datetime(record: dict[str, Any]) -> datetime | None:
    """Parse the observation timestamp from a NOAA record.

    Args:
        record: A single observation dictionary from the NOAA API.

    Returns:
        UTC datetime of the observation, or ``None`` if unparseable.
    """
    raw = record.get("DATE") or record.get("date") or record.get("Date")
    if not raw:
        return None
    for fmt in ("%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%SZ"):
        try:
            return datetime.strptime(str(raw), fmt).replace(tzinfo=UTC)
        except ValueError:
            continue
    return None


def _hourly_to_daily_max(records: list[dict[str, Any]]) -> dict[date, float | None]:
    """Aggregate hourly observations into daily maximum temperatures.

    Args:
        records: List of raw NOAA observation records.

    Returns:
        Mapping from calendar date to the maximum temperature observed on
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

    daily_max: dict[date, float | None] = {}
    for d, temps in temps_by_date.items():
        daily_max[d] = max(temps) if temps else None

    return daily_max


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def fetch_station_data(
    station_id: str,
    station_name: str,
    start: date,
    end: date,
    *,
    use_cache: bool = True,
    cache_dir: Path | None = None,
    client: httpx.Client | None = None,
) -> StationData:
    """Fetch historical daily maximum temperatures from NOAA ISD.

    Data is transparently cached on disk with a 7-day TTL.  If a fresh cache
    entry exists it is returned directly; otherwise the NOAA API is queried
    and the result is cached for subsequent calls.

    Args:
        station_id: NOAA ISD station identifier (e.g. ``"037720099999"``).
        station_name: Human-readable station name (e.g. ``"London Heathrow"``).
        start: Start of the date range (inclusive).
        end: End of the date range (inclusive).
        use_cache: Whether to read from / write to the filesystem cache.
        cache_dir: Override the default cache directory.
        client: Optional ``httpx.Client`` to reuse across calls.

    Returns:
        A ``StationData`` model containing daily max temperatures for every
        calendar date in the requested range.  Missing days are represented
        by ``None`` entries so that ``dates`` and ``temperatures`` remain
        aligned.

    Raises:
        NOAARequestError: If the HTTP request fails after retries.
        NOAAParseError: If the response cannot be parsed.
        NOAACacheError: If cache I/O fails and ``use_cache`` is enabled.
    """
    if end < start:
        raise ValueError(f"end date {end} must not be before start date {start}")

    cache_path = (cache_dir or CACHE_DIR) and _cache_path(station_id, start, end)
    if cache_dir is not None:
        cache_path = cache_dir / f"{station_id}_{start.isoformat()}_{end.isoformat()}.json"
        cache_path.parent.mkdir(parents=True, exist_ok=True)
    else:
        cache_path = _cache_path(station_id, start, end)

    # Attempt cache read.
    if use_cache and _cache_is_fresh(cache_path):
        logger.info(
            "Using cached NOAA data",
            extra={"station_id": station_id, "cache_path": str(cache_path)},
        )
        try:
            records = _read_cache(cache_path)
        except NOAACacheError:
            logger.warning(
                "Cache read failed, falling back to API",
                extra={"station_id": station_id, "cache_path": str(cache_path)},
            )
            records = None
    else:
        records = None

    # Fetch from API if cache miss or stale.
    if records is None:
        close_client = client is None
        http_client = client or _build_client()
        try:
            records = _fetch_noaa(http_client, station_id, start, end)
        finally:
            if close_client:
                http_client.close()

        if use_cache:
            try:
                _write_cache(cache_path, records)
            except NOAACacheError:
                logger.warning(
                    "Failed to write cache",
                    extra={"station_id": station_id, "cache_path": str(cache_path)},
                )

    # Parse hourly records into daily maxima.
    daily_max = _hourly_to_daily_max(records)

    # Build aligned date / temperature lists, filling missing days with None.
    dates: list[date] = []
    temperatures: list[float | None] = []
    current = start
    while current <= end:
        dates.append(current)
        temperatures.append(daily_max.get(current))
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
        source_url=source_url,
    )


async def fetch_station_data_async(
    station_id: str,
    station_name: str,
    start: date,
    end: date,
    *,
    use_cache: bool = True,
    cache_dir: Path | None = None,
) -> StationData:
    """Async variant of :func:`fetch_station_data`.

    Args:
        station_id: NOAA ISD station identifier.
        station_name: Human-readable station name.
        start: Start of the date range (inclusive).
        end: End of the date range (inclusive).
        use_cache: Whether to read from / write to the filesystem cache.
        cache_dir: Override the default cache directory.

    Returns:
        A ``StationData`` model containing daily max temperatures.

    Raises:
        NOAARequestError: If the HTTP request fails after retries.
        NOAAParseError: If the response cannot be parsed.
        NOAACacheError: If cache I/O fails and ``use_cache`` is enabled.
    """
    if end < start:
        raise ValueError(f"end date {end} must not be before start date {start}")

    cache_path = (cache_dir or CACHE_DIR) and _cache_path(station_id, start, end)
    if cache_dir is not None:
        cache_path = cache_dir / f"{station_id}_{start.isoformat()}_{end.isoformat()}.json"
        cache_path.parent.mkdir(parents=True, exist_ok=True)
    else:
        cache_path = _cache_path(station_id, start, end)

    # Attempt cache read.
    records: list[dict[str, Any]] | None = None
    if use_cache and _cache_is_fresh(cache_path):
        logger.info(
            "Using cached NOAA data",
            extra={"station_id": station_id, "cache_path": str(cache_path)},
        )
        try:
            records = _read_cache(cache_path)
        except NOAACacheError:
            logger.warning(
                "Cache read failed, falling back to API",
                extra={"station_id": station_id, "cache_path": str(cache_path)},
            )

    # Fetch from API if cache miss or stale.
    if records is None:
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

        transport = httpx.AsyncHTTPTransport(retries=3)
        async with httpx.AsyncClient(timeout=30.0, transport=transport) as client:
            try:
                response = await client.get(NOAA_DATA_URL, params=params)
            except httpx.RequestError as exc:
                raise NOAARequestError(
                    f"Network error fetching NOAA data for station {station_id}: {exc}"
                ) from exc

            if response.status_code == 404:
                raise NOAARequestError(
                    f"NOAA returned 404 for station {station_id} "
                    f"(range {start.isoformat()} to {end.isoformat()})"
                )
            if response.status_code >= 500:
                raise NOAARequestError(
                    f"NOAA server error {response.status_code} for station {station_id}"
                )
            if response.status_code != 200:
                raise NOAARequestError(
                    f"NOAA returned HTTP {response.status_code} for station {station_id}: "
                    f"{response.text[:200]}"
                )

            try:
                payload = response.json()
            except json.JSONDecodeError as exc:
                raise NOAAParseError(
                    f"Failed to decode JSON response for station {station_id}: {exc}"
                ) from exc

            if isinstance(payload, dict) and "results" in payload:
                records = payload["results"]
            elif isinstance(payload, list):
                records = payload
            else:
                raise NOAAParseError(
                    f"Unexpected NOAA JSON structure for station {station_id}"
                )

        if use_cache:
            try:
                _write_cache(cache_path, records)
            except NOAACacheError:
                logger.warning(
                    "Failed to write cache",
                    extra={"station_id": station_id, "cache_path": str(cache_path)},
                )

    # Parse hourly records into daily maxima.
    daily_max = _hourly_to_daily_max(records)

    # Build aligned date / temperature lists.
    dates: list[date] = []
    temperatures: list[float | None] = []
    current = start
    while current <= end:
        dates.append(current)
        temperatures.append(daily_max.get(current))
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
        source_url=source_url,
    )
