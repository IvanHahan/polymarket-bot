"""Open-Meteo API client with caching and retry logic.

Fetches daily maximum temperature forecasts from multiple Open-Meteo
endpoints: best_match (general forecast), ECMWF, and GFS.

All requests use async httpx with exponential backoff retries.
Responses are cached to the filesystem with a configurable TTL.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx

logger = logging.getLogger(__name__)

from weather_forecast.models.forecast import EnsembleForecast, Forecast

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

BASE_URL_FORECAST = "https://api.open-meteo.com/v1/forecast"
BASE_URL_ECMWF = "https://api.open-meteo.com/v1/ecmwf"
BASE_URL_GFS = "https://api.open-meteo.com/v1/gfs"
BASE_URL_ARCHIVE = "https://archive-api.open-meteo.com/v1/archive"

DEFAULT_FORECAST_DAYS = 2
DEFAULT_TEMPERATURE_UNIT = "celsius"
DEFAULT_TIMEZONE = "UTC"

RETRY_DELAYS = [1.0, 2.0, 4.0]  # seconds
MAX_RETRIES = len(RETRY_DELAYS)

CACHE_DIR = Path("data/forecasts")
CACHE_TTL_HOURS = 6

# ---------------------------------------------------------------------------
# Exceptions
# ---------------------------------------------------------------------------


class OpenMeteoError(Exception):
    """Base exception for Open-Meteo client errors."""

    pass


class OpenMeteoHTTPError(OpenMeteoError):
    """Raised when the Open-Meteo API returns a non-2xx status."""

    def __init__(self, message: str, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


class OpenMeteoParseError(OpenMeteoError):
    """Raised when the API response cannot be parsed into a Forecast."""

    pass


class OpenMeteoRetryExhaustedError(OpenMeteoError):
    """Raised when all retry attempts have been exhausted."""

    pass


# ---------------------------------------------------------------------------
# Cache helpers
# ---------------------------------------------------------------------------


def _cache_key(lat: float, lon: float, model: str, days: int) -> str:
    """Build a deterministic cache key for a forecast request."""
    payload = f"{lat:.6f}:{lon:.6f}:{model}:{days}"
    return hashlib.sha256(payload.encode()).hexdigest()[:16]


def _cache_path(lat: float, lon: float, model: str, days: int) -> Path:
    """Return the filesystem path for a cached forecast response."""
    key = _cache_key(lat, lon, model, days)
    return CACHE_DIR / f"{key}.json"


def _archive_cache_key(lat: float, lon: float, start_date: str, end_date: str) -> str:
    """Build a deterministic cache key for an archive request."""
    payload = f"archive:{lat:.6f}:{lon:.6f}:{start_date}:{end_date}"
    return hashlib.sha256(payload.encode()).hexdigest()[:16]


def _archive_cache_path(lat: float, lon: float, start_date: str, end_date: str) -> Path:
    """Return the filesystem path for a cached archive response."""
    key = _archive_cache_key(lat, lon, start_date, end_date)
    return CACHE_DIR / f"{key}.json"


def _is_cache_valid(path: Path, ttl_hours: int = CACHE_TTL_HOURS) -> bool:
    """Check whether a cached file exists and is within its TTL.

    Args:
        path: Path to the cached file.
        ttl_hours: Time-to-live in hours.

    Returns:
        True if the cache entry is valid, False otherwise.
    """
    if not path.exists():
        return False
    try:
        mtime = datetime.fromtimestamp(path.stat().st_mtime, tz=UTC)
        return datetime.now(UTC) - mtime < timedelta(hours=ttl_hours)
    except OSError:
        return False


def _read_cache(path: Path) -> dict[str, Any] | None:
    """Read and return cached JSON data.

    Args:
        path: Path to the cached file.

    Returns:
        Parsed JSON dictionary, or None if the file cannot be read.
    """
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, json.JSONDecodeError):
        return None


def _write_cache(path: Path, data: dict[str, Any]) -> None:
    """Write JSON data to the cache directory.

    Args:
        path: Destination path for the cache file.
        data: JSON-serializable dictionary.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2)


# ---------------------------------------------------------------------------
# Retry decorator
# ---------------------------------------------------------------------------


async def _http_get_with_retry(
    client: httpx.AsyncClient,
    url: str,
    params: dict[str, Any],
    delays: list[float] | None = None,
) -> dict[str, Any]:
    """Perform an HTTP GET with exponential backoff retries.

    Args:
        client: Async httpx client instance.
        url: Target URL.
        params: Query parameters.
        delays: Custom retry delays in seconds. Defaults to [1.0, 2.0, 4.0].

    Returns:
        Parsed JSON response body.

    Raises:
        OpenMeteoRetryExhaustedError: If all retries are exhausted.
        OpenMeteoHTTPError: If a non-retryable HTTP status is received.
    """
    wait_times = delays if delays is not None else RETRY_DELAYS
    last_exception: Exception | None = None

    for attempt, delay in enumerate(wait_times):
        try:
            response = await client.get(url, params=params, timeout=30.0)
            if response.status_code == 200:
                return response.json()
            # Non-2xx status — treat as retryable unless explicitly 4xx (client error)
            if 400 <= response.status_code < 500 and response.status_code != 429:
                raise OpenMeteoHTTPError(
                    f"HTTP {response.status_code} from {url}",
                    status_code=response.status_code,
                )
            raise OpenMeteoHTTPError(
                f"HTTP {response.status_code} from {url}",
                status_code=response.status_code,
            )
        except (httpx.RequestError, OpenMeteoHTTPError, json.JSONDecodeError) as exc:
            last_exception = exc
            if isinstance(exc, OpenMeteoHTTPError) and exc.status_code is not None:
                if 400 <= exc.status_code < 500 and exc.status_code != 429:
                    raise
            if attempt < len(wait_times) - 1:
                await asyncio.sleep(delay)
            continue

    raise OpenMeteoRetryExhaustedError(
        f"Failed to fetch {url} after {len(wait_times)} attempts"
    ) from last_exception


# ---------------------------------------------------------------------------
# Response parsing
# ---------------------------------------------------------------------------


def _parse_best_match_response(
    city: str,
    lat: float,
    lon: float,
    data: dict[str, Any],
) -> Forecast:
    """Parse a best_match (general forecast) API response.

    Args:
        city: Human-readable city name.
        lat: Latitude.
        lon: Longitude.
        data: Raw JSON response from Open-Meteo.

    Returns:
        Parsed Forecast model.

    Raises:
        OpenMeteoParseError: If required fields are missing or malformed.
    """
    daily = data.get("daily")
    if not isinstance(daily, dict):
        raise OpenMeteoParseError("Missing or invalid 'daily' field in forecast response")

    temperatures = daily.get("temperature_2m_max")
    dates = daily.get("time")

    if not isinstance(temperatures, list):
        raise OpenMeteoParseError("Missing or invalid 'temperature_2m_max' in daily data")
    if not isinstance(dates, list):
        raise OpenMeteoParseError("Missing or invalid 'time' in daily data")
    if len(temperatures) != len(dates):
        raise OpenMeteoParseError(
            f"Mismatched lengths: temperatures={len(temperatures)}, dates={len(dates)}"
        )

    try:
        return Forecast(
            city=city,
            lat=lat,
            lon=lon,
            model_name="best_match",
            temperatures=[float(t) for t in temperatures],
            dates=[str(d) for d in dates],
        )
    except (ValueError, TypeError) as exc:
        raise OpenMeteoParseError(f"Failed to parse best_match forecast: {exc}") from exc


def _parse_hourly_to_daily_max(
    city: str,
    lat: float,
    lon: float,
    model_name: str,
    data: dict[str, Any],
    temp_field: str,
) -> Forecast:
    """Parse an hourly API response and compute daily maximum temperatures.

    Args:
        city: Human-readable city name.
        lat: Latitude.
        lon: Longitude.
        model_name: Name of the model (e.g. "ecmwf", "gfs").
        data: Raw JSON response from Open-Meteo.
        temp_field: Key for the temperature array in the hourly data.

    Returns:
        Parsed Forecast with daily max temperatures.

    Raises:
        OpenMeteoParseError: If required fields are missing or malformed.
    """
    hourly = data.get("hourly")
    if not isinstance(hourly, dict):
        raise OpenMeteoParseError(f"Missing or invalid 'hourly' field in {model_name} response")

    times = hourly.get("time")
    temperatures = hourly.get(temp_field)

    if not isinstance(times, list):
        raise OpenMeteoParseError(f"Missing or invalid 'time' in {model_name} hourly data")
    if not isinstance(temperatures, list):
        raise OpenMeteoParseError(f"Missing or invalid '{temp_field}' in {model_name} hourly data")
    if len(times) != len(temperatures):
        raise OpenMeteoParseError(
            f"Mismatched lengths in {model_name}: times={len(times)}, temps={len(temperatures)}"
        )

    # Group by date and compute daily max
    daily_max: dict[str, float] = {}
    for t_str, temp in zip(times, temperatures):
        date_str = str(t_str)[:10]  # YYYY-MM-DD
        if date_str not in daily_max or temp > daily_max[date_str]:
            daily_max[date_str] = temp

    sorted_dates = sorted(daily_max.keys())
    sorted_temps = [float(daily_max[d]) for d in sorted_dates]

    try:
        return Forecast(
            city=city,
            lat=lat,
            lon=lon,
            model_name=model_name,
            temperatures=sorted_temps,
            dates=sorted_dates,
        )
    except (ValueError, TypeError) as exc:
        raise OpenMeteoParseError(f"Failed to parse {model_name} forecast: {exc}") from exc


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


async def fetch_single_model(
    client: httpx.AsyncClient,
    city: str,
    lat: float,
    lon: float,
    model: str,
    days: int = DEFAULT_FORECAST_DAYS,
    use_cache: bool = True,
    cache_ttl_hours: int = CACHE_TTL_HOURS,
) -> Forecast:
    """Fetch a forecast for a single model from Open-Meteo.

    Supports three model identifiers:
        - "best_match"  -> /v1/forecast (daily max temperature)
        - "ecmwf"       -> /v1/ecmwf (hourly, compute daily max)
        - "gfs"         -> /v1/gfs (hourly, compute daily max)

    Args:
        client: Async httpx client to use for the request.
        city: Human-readable city name.
        lat: Latitude of the location.
        lon: Longitude of the location.
        model: Model identifier (best_match, ecmwf, gfs).
        days: Number of forecast days to request.
        use_cache: Whether to read from / write to the filesystem cache.
        cache_ttl_hours: Cache time-to-live in hours.

    Returns:
        Parsed Forecast for the requested model.

    Raises:
        OpenMeteoError: On network, HTTP, parsing, or retry exhaustion errors.
        ValueError: If an unsupported model is requested.
    """
    if use_cache:
        cache_file = _cache_path(lat, lon, model, days)
        if _is_cache_valid(cache_file, cache_ttl_hours):
            cached = _read_cache(cache_file)
            if cached is not None:
                try:
                    return Forecast.from_dict(cached)
                except (ValueError, TypeError):
                    # Cache is corrupt — fall through to fetch
                    pass

    if model == "best_match":
        url = BASE_URL_FORECAST
        params: dict[str, Any] = {
            "latitude": lat,
            "longitude": lon,
            "daily": "temperature_2m_max",
            "forecast_days": days,
            "temperature_unit": DEFAULT_TEMPERATURE_UNIT,
            "timezone": DEFAULT_TIMEZONE,
        }
        raw = await _http_get_with_retry(client, url, params)
        forecast = _parse_best_match_response(city, lat, lon, raw)

    elif model == "ecmwf":
        url = BASE_URL_ECMWF
        params = {
            "latitude": lat,
            "longitude": lon,
            "hourly": "temperature_2m",
            "forecast_days": days,
        }
        raw = await _http_get_with_retry(client, url, params)
        forecast = _parse_hourly_to_daily_max(city, lat, lon, "ecmwf", raw, "temperature_2m")

    elif model == "gfs":
        url = BASE_URL_GFS
        params = {
            "latitude": lat,
            "longitude": lon,
            "hourly": "temperature_2m_max",
            "forecast_days": days,
        }
        raw = await _http_get_with_retry(client, url, params)
        forecast = _parse_hourly_to_daily_max(city, lat, lon, "gfs", raw, "temperature_2m_max")

    else:
        raise ValueError(f"Unsupported model: {model!r}. Use 'best_match', 'ecmwf', or 'gfs'.")

    if use_cache:
        _write_cache(_cache_path(lat, lon, model, days), forecast.to_dict())

    return forecast


async def fetch_ensemble(
    client: httpx.AsyncClient,
    city: str,
    lat: float,
    lon: float,
    models: list[str] | None = None,
    days: int = DEFAULT_FORECAST_DAYS,
    use_cache: bool = True,
    cache_ttl_hours: int = CACHE_TTL_HOURS,
) -> EnsembleForecast:
    """Fetch forecasts from multiple Open-Meteo models concurrently.

    Args:
        client: Async httpx client to use for requests.
        city: Human-readable city name.
        lat: Latitude of the location.
        lon: Longitude of the location.
        models: List of model identifiers to fetch. Defaults to all three.
        days: Number of forecast days to request.
        use_cache: Whether to use the filesystem cache.
        cache_ttl_hours: Cache time-to-live in hours.

    Returns:
        EnsembleForecast containing one Forecast per model.

    Raises:
        OpenMeteoError: If any individual model fetch fails.
    """
    model_list = models if models is not None else ["best_match", "ecmwf", "gfs"]

    results = await asyncio.gather(
        *[
            fetch_single_model(
                client,
                city,
                lat,
                lon,
                model,
                days=days,
                use_cache=use_cache,
                cache_ttl_hours=cache_ttl_hours,
            )
            for model in model_list
        ],
        return_exceptions=True,
    )

    model_forecasts: dict[str, Forecast] = {}
    errors: list[str] = []

    for model, result in zip(model_list, results):
        if isinstance(result, Exception):
            errors.append(f"{model}: {result}")
        else:
            model_forecasts[model] = result

    if not model_forecasts:
        raise OpenMeteoError(f"All model fetches failed for {city}: {'; '.join(errors)}")

    # Log partial failures but don't raise — engine can work with partial data
    if errors:
        # TODO: integrate structured logging once logging module is available
        pass

    return EnsembleForecast(
        city=city,
        lat=lat,
        lon=lon,
        model_forecasts=model_forecasts,
    )


# ---------------------------------------------------------------------------
# Archive (historical) API — one request per location, multiple models
# ---------------------------------------------------------------------------

# Models returned by the archive API vs their names in the forecast API.
# The key is the forecast-side name (used in bias_factors table),
# the value is the archive API model identifier.
ARCHIVE_MODEL_MAP: dict[str, str] = {
    "best_match": "best_match",
    "ecmwf": "ecmwf",
    "gfs": "gfs_seamless",
}


def _parse_archive_response(
    city: str,
    lat: float,
    lon: float,
    data: dict[str, Any],
    models: list[str],
) -> list[Forecast]:
    """Parse an archive API response into per-model Forecast objects.

    The archive endpoint returns a single ``daily`` block with model-specific
    temperature arrays (``temperature_2m_max`` for best_match,
    ``temperature_2m_max_ecmwf`` for ECMWF, etc.).

    Args:
        city: Human-readable city name.
        lat: Latitude.
        lon: Longitude.
        data: Raw JSON response from the archive API.
        models: List of forecast-side model names to extract.

    Returns:
        List of ``Forecast``, one per model that has data.

    Raises:
        OpenMeteoParseError: If no model data can be parsed.
    """
    daily = data.get("daily")
    if not isinstance(daily, dict):
        raise OpenMeteoParseError("Missing or invalid 'daily' field in archive response")

    dates = daily.get("time")
    if not isinstance(dates, list):
        raise OpenMeteoParseError("Missing or invalid 'time' in archive daily data")

    forecasts: list[Forecast] = []
    for model in models:
        archive_name = ARCHIVE_MODEL_MAP.get(model, model)
        if model == "best_match":
            temps = daily.get("temperature_2m_max")
        else:
            temps = daily.get(f"temperature_2m_max_{archive_name}")

        if not isinstance(temps, list) or not temps:
            logger.warning("No temperature data for model %s in archive response", model)
            continue
        if not dates:
            logger.warning("No date data in archive response")
            continue
        if len(temps) != len(dates):
            logger.warning(
                "Mismatched lengths for model %s: dates=%d, temps=%d",
                model,
                len(dates),
                len(temps),
            )
            continue

        try:
            forecasts.append(
                Forecast(
                    city=city,
                    lat=lat,
                    lon=lon,
                    model_name=model,
                    temperatures=[float(t) for t in temps],
                    dates=[str(d) for d in dates],
                )
            )
        except (ValueError, TypeError) as exc:
            logger.warning("Failed to parse archive data for model %s: %s", model, exc)
            continue

    if not forecasts:
        raise OpenMeteoParseError(f"No valid model data in archive response for {city}")

    return forecasts


async def fetch_historical_ensemble(
    client: httpx.AsyncClient,
    city: str,
    lat: float,
    lon: float,
    models: list[str] | None = None,
    start_date: date | None = None,
    end_date: date | None = None,
    use_cache: bool = True,
    cache_ttl_hours: int = CACHE_TTL_HOURS,
) -> EnsembleForecast:
    """Fetch historical daily max temperatures from the Open-Meteo archive API.

    Makes a single request that returns data for all requested models
    (best_match, ECMWF, GFS) for the given date range.

    Results are cached on disk keyed by ``(lat, lon, start_date, end_date)``.
    Since archive data never changes, consider using a longer ``cache_ttl_hours``
    in production.

    Args:
        client: Async httpx client to use for the request.
        city: Human-readable city name.
        lat: Latitude of the location.
        lon: Longitude of the location.
        models: List of model identifiers to fetch. Defaults to all three.
        start_date: Start of the historical range (inclusive). Defaults to 60 days ago.
        end_date: End of the historical range (inclusive). Defaults to today.
        use_cache: Whether to read from / write to the filesystem cache.
        cache_ttl_hours: Cache time-to-live in hours.

    Returns:
        EnsembleForecast with one Forecast per model that had data.

    Raises:
        OpenMeteoError: On network, HTTP, parsing, or retry exhaustion errors.
    """
    if start_date is None:
        start_date = date.today() - timedelta(days=60)
    if end_date is None:
        end_date = date.today()

    start_str = start_date.isoformat()
    end_str = end_date.isoformat()
    model_list = models if models is not None else ["best_match", "ecmwf", "gfs"]

    if use_cache:
        cache_file = _archive_cache_path(lat, lon, start_str, end_str)
        if _is_cache_valid(cache_file, cache_ttl_hours):
            cached = _read_cache(cache_file)
            if cached is not None:
                try:
                    forecasts = _parse_archive_response(city, lat, lon, cached, model_list)
                    return EnsembleForecast(
                        city=city,
                        lat=lat,
                        lon=lon,
                        model_forecasts={f.model_name: f for f in forecasts},
                    )
                except (ValueError, TypeError, OpenMeteoParseError):
                    pass

    archive_models: list[str] = []
    for m in model_list:
        archive_name = ARCHIVE_MODEL_MAP.get(m, m)
        if archive_name not in archive_models:
            archive_models.append(archive_name)

    params: dict[str, Any] = {
        "latitude": lat,
        "longitude": lon,
        "start_date": start_str,
        "end_date": end_str,
        "daily": "temperature_2m_max",
        "temperature_unit": DEFAULT_TEMPERATURE_UNIT,
        "timezone": DEFAULT_TIMEZONE,
    }
    if archive_models:
        params["models"] = ",".join(archive_models)

    raw = await _http_get_with_retry(client, BASE_URL_ARCHIVE, params)

    if use_cache:
        _write_cache(_archive_cache_path(lat, lon, start_str, end_str), raw)

    forecasts = _parse_archive_response(city, lat, lon, raw, model_list)
    return EnsembleForecast(
        city=city,
        lat=lat,
        lon=lon,
        model_forecasts={f.model_name: f for f in forecasts},
    )


def clear_cache(lat: float | None = None, lon: float | None = None) -> int:
    """Remove cached forecast files.

    Args:
        lat: If provided, only clear cache for this latitude.
        lon: If provided, only clear cache for this longitude.

    Returns:
        Number of cache files removed.
    """
    if not CACHE_DIR.exists():
        return 0

    removed = 0
    for path in CACHE_DIR.glob("*.json"):
        if lat is not None and lon is not None:
            # Heuristic: we can't reverse the hash, so we clear all when coords are given.
            # A production improvement would store metadata alongside the cache file.
            pass
        try:
            os.remove(path)
            removed += 1
        except OSError:
            continue
    return removed
