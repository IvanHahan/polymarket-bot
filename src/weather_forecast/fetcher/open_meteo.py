"""Open-Meteo API client with in-memory caching and retry logic.

Fetches daily high or low temperature forecasts from multiple Open-Meteo
endpoints: best_match (general forecast), ECMWF, and GFS.

The :class:`OpenMeteoClient` owns a :class:`ForecastCache` (in-memory,
TTL-bounded) and exposes :meth:`fetch_single_model`,
:meth:`fetch_ensemble`, and :meth:`fetch_historical_ensemble` as
instance methods. It replaces the previous module-level functions that
cached to ``data/forecasts/*.json`` — that on-disk cache broke in
Docker when the container user (uid 1000) could not write to a bind
mount owned by the host user. Per T-060a the ``forecasts`` table was
dropped from the schema; forecasts are in-memory per run, so the
cache belongs there too.

All requests use async httpx with exponential backoff retries
(configurable via :class:`OpenMeteoClientConfig`).
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from datetime import date, timedelta
from typing import TYPE_CHECKING, Any, cast

import httpx
from loguru import logger
from pydantic import BaseModel, Field

from weather_forecast.fetcher.cache import ForecastCache
from weather_forecast.models.forecast import EnsembleForecast, Forecast
from weather_forecast.models.market import TempMetric

if TYPE_CHECKING:
    from collections.abc import Sequence

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

BASE_URL_FORECAST = "https://api.open-meteo.com/v1/forecast"
BASE_URL_ECMWF = "https://api.open-meteo.com/v1/ecmwf"
BASE_URL_GFS = "https://api.open-meteo.com/v1/gfs"
BASE_URL_ARCHIVE = "https://historical-forecast-api.open-meteo.com/v1/forecast"
# Previous model runs: serves each past day's forecast *as it was issued*
# N days earlier, via ``temperature_2m_previous_dayN`` hourly variables.
# The archive endpoint above cannot do this — it returns the best/most
# recent run for a past date, which is near-analysis data and therefore
# understates true forecast error at the horizons the bot trades.
BASE_URL_PREVIOUS_RUNS = "https://previous-runs-api.open-meteo.com/v1/forecast"

DEFAULT_FORECAST_DAYS = 2
DEFAULT_TEMPERATURE_UNIT = "celsius"
DEFAULT_TIMEZONE = "UTC"

DEFAULT_RETRY_DELAYS: list[float] = [1.0, 2.0, 4.0]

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
# Config
# ---------------------------------------------------------------------------


class OpenMeteoClientConfig(BaseModel):
    """Tuning knobs for :class:`OpenMeteoClient`.

    Attributes:
        cache_ttl_hours: TTL for every cached API response. Open-Meteo
            forecasts refresh every ~6h, so the default matches that
            cadence. Archive data never changes, so callers can pass a
            much larger value when reusing the client for historical
            fetches.
        request_timeout_seconds: Per-request httpx timeout.
        retry_delays: Sleep between retries, in seconds. The number
            of attempts is ``len(retry_delays)``.
    """

    cache_ttl_hours: float = Field(default=6.0, gt=0.0)
    request_timeout_seconds: float = Field(default=30.0, gt=0.0)
    retry_delays: list[float] = Field(default_factory=lambda: list(DEFAULT_RETRY_DELAYS))


# ---------------------------------------------------------------------------
# Cache key helpers (private)
# ---------------------------------------------------------------------------


def _cache_key(
    lat: float, lon: float, model: str, days: int, metric: TempMetric = TempMetric.HIGH
) -> str:
    """Build a deterministic cache key for a forecast request."""
    payload = f"{lat:.6f}:{lon:.6f}:{model}:{days}:{metric.value}"
    return hashlib.sha256(payload.encode()).hexdigest()[:16]


def _archive_cache_key(
    lat: float,
    lon: float,
    start_date: str,
    end_date: str,
    metric: TempMetric = TempMetric.HIGH,
) -> str:
    """Build a deterministic cache key for an archive request."""
    payload = f"archive:{lat:.6f}:{lon:.6f}:{start_date}:{end_date}:{metric.value}"
    return hashlib.sha256(payload.encode()).hexdigest()[:16]


def _daily_temp_field(metric: TempMetric) -> str:
    """Open-Meteo daily variable name for the requested extreme."""
    return "temperature_2m_max" if metric is TempMetric.HIGH else "temperature_2m_min"


def _lead_time_hourly_field(lead_days: int) -> str:
    """Hourly variable name for a forecast issued ``lead_days`` days early.

    ``lead_days=0`` is the run for the day itself (near-analysis);
    ``lead_days=3`` is what the model predicted three days out.
    """
    if lead_days <= 0:
        return "temperature_2m"
    return f"temperature_2m_previous_day{lead_days}"


# ---------------------------------------------------------------------------
# Retry helper
# ---------------------------------------------------------------------------


async def _http_get_with_retry(
    client: httpx.AsyncClient,
    url: str,
    params: dict[str, Any],
    delays: list[float],
    timeout: float,
) -> dict[str, Any]:
    """Perform an HTTP GET with exponential backoff retries.

    Args:
        client: Async httpx client instance.
        url: Target URL.
        params: Query parameters.
        delays: Sleep between retries, in seconds. The number of
            attempts is ``len(delays)``.
        timeout: Per-request timeout in seconds.

    Returns:
        Parsed JSON response body.

    Raises:
        OpenMeteoRetryExhaustedError: If all retries are exhausted.
        OpenMeteoHTTPError: If a non-retryable HTTP status is received.
    """
    last_exception: Exception | None = None

    for attempt, delay in enumerate(delays):
        try:
            response = await client.get(url, params=params, timeout=timeout)
            if response.status_code == 200:
                # httpx.Response.json() is typed to return Any (it can't
                # know the payload shape); Open-Meteo always responds with
                # a JSON object, never a bare list/scalar.
                return cast("dict[str, Any]", response.json())
            if 400 <= response.status_code < 500 and response.status_code != 429:
                body = response.text[:500] if response.text else ""
                raise OpenMeteoHTTPError(
                    f"HTTP {response.status_code} from {url}: {body}",
                    status_code=response.status_code,
                )
            body = response.text[:500] if response.text else ""
            raise OpenMeteoHTTPError(
                f"HTTP {response.status_code} from {url}: {body}",
                status_code=response.status_code,
            )
        except (httpx.RequestError, OpenMeteoHTTPError, json.JSONDecodeError) as exc:
            last_exception = exc
            if (
                isinstance(exc, OpenMeteoHTTPError)
                and exc.status_code is not None
                and 400 <= exc.status_code < 500
                and exc.status_code != 429
            ):
                raise
            if attempt < len(delays) - 1:
                await asyncio.sleep(delay)
            continue

    raise OpenMeteoRetryExhaustedError(
        f"Failed to fetch {url} after {len(delays)} attempts"
    ) from last_exception


# ---------------------------------------------------------------------------
# Response parsing
# ---------------------------------------------------------------------------


def _parse_best_match_response(
    city: str,
    lat: float,
    lon: float,
    data: dict[str, Any],
    metric: TempMetric = TempMetric.HIGH,
) -> Forecast:
    """Parse a best_match (general forecast) API response.

    Args:
        city: Human-readable city name.
        lat: Latitude.
        lon: Longitude.
        data: Raw JSON response from Open-Meteo.
        metric: Daily high vs low extreme to extract.

    Returns:
        Parsed Forecast model.

    Raises:
        OpenMeteoParseError: If required fields are missing or malformed.
    """
    daily = data.get("daily")
    if not isinstance(daily, dict):
        raise OpenMeteoParseError("Missing or invalid 'daily' field in forecast response")

    field = _daily_temp_field(metric)
    temperatures = daily.get(field)
    dates = daily.get("time")

    if not isinstance(temperatures, list):
        raise OpenMeteoParseError(f"Missing or invalid '{field}' in daily data")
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
            metric=metric,
        )
    except (ValueError, TypeError) as exc:
        raise OpenMeteoParseError(f"Failed to parse best_match forecast: {exc}") from exc


def _parse_hourly_to_daily_extreme(
    city: str,
    lat: float,
    lon: float,
    model_name: str,
    data: dict[str, Any],
    temp_field: str,
    metric: TempMetric = TempMetric.HIGH,
) -> Forecast:
    """Parse an hourly API response and compute daily high or low temperatures.

    Args:
        city: Human-readable city name.
        lat: Latitude.
        lon: Longitude.
        model_name: Name of the model (e.g. "ecmwf", "gfs").
        data: Raw JSON response from Open-Meteo.
        temp_field: Key for the temperature array in the hourly data.
        metric: Daily high vs low extreme to aggregate.

    Returns:
        Parsed Forecast with daily extreme temperatures.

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

    daily_extreme: dict[str, float] = {}
    for t_str, temp in zip(times, temperatures, strict=True):
        if temp is None:
            continue
        date_str = str(t_str)[:10]
        if date_str not in daily_extreme:
            daily_extreme[date_str] = temp
        elif metric is TempMetric.HIGH and temp > daily_extreme[date_str]:
            daily_extreme[date_str] = temp
        elif metric is TempMetric.LOW and temp < daily_extreme[date_str]:
            daily_extreme[date_str] = temp

    sorted_dates = sorted(daily_extreme.keys())
    sorted_temps = [float(daily_extreme[d]) for d in sorted_dates]

    try:
        return Forecast(
            city=city,
            lat=lat,
            lon=lon,
            model_name=model_name,
            temperatures=sorted_temps,
            dates=sorted_dates,
            metric=metric,
        )
    except (ValueError, TypeError) as exc:
        raise OpenMeteoParseError(f"Failed to parse {model_name} forecast: {exc}") from exc


# ---------------------------------------------------------------------------
# Archive (historical) API — one request per location, multiple models
# ---------------------------------------------------------------------------

ARCHIVE_MODEL_MAP: dict[str, str] = {
    "best_match": "best_match",
    "ecmwf": "ecmwf_ifs",
    "gfs": "gfs_seamless",
}


def _parse_archive_response(
    city: str,
    lat: float,
    lon: float,
    data: dict[str, Any],
    models: list[str],
    metric: TempMetric = TempMetric.HIGH,
) -> list[Forecast]:
    """Parse an archive API response into per-model Forecast objects."""
    daily = data.get("daily")
    if not isinstance(daily, dict):
        raise OpenMeteoParseError("Missing or invalid 'daily' field in archive response")

    dates = daily.get("time")
    if not isinstance(dates, list):
        raise OpenMeteoParseError("Missing or invalid 'time' in archive daily data")

    field = _daily_temp_field(metric)
    forecasts: list[Forecast] = []
    for model in models:
        archive_name = ARCHIVE_MODEL_MAP.get(model, model)
        temps = daily.get(f"{field}_{archive_name}")
        if not temps and model == "best_match":
            # The API omits the "best_match" suffix when it is the only
            # requested model, but includes it (temperature_2m_max_best_match)
            # when multiple models are requested.
            temps = daily.get(field)

        if not isinstance(temps, list) or not temps:
            logger.warning("No temperature data for model {} in archive response", model)
            continue
        if not dates:
            logger.warning("No date data in archive response")
            continue
        if len(temps) != len(dates):
            logger.warning(
                "Mismatched lengths for model {}: dates={}, temps={}",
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
                    metric=metric,
                )
            )
        except (ValueError, TypeError) as exc:
            logger.warning("Failed to parse archive data for model {}: {}", model, exc)
            continue

    if not forecasts:
        raise OpenMeteoParseError(f"No valid model data in archive response for {city}")

    return forecasts


# ---------------------------------------------------------------------------
# Client
# ---------------------------------------------------------------------------


class OpenMeteoClient:
    """Async client for the Open-Meteo forecast and archive APIs.

    Owns a :class:`ForecastCache` instance (constructed with the
    config's TTL if not provided) and reads from / writes to it
    automatically on every fetch. The cache is process-local; cache
    hits are shared across all coroutines using the same client.

    Typical usage (constructed once in
    :func:`weather_forecast.jobs.scheduler.start_scheduler`)::

        client = OpenMeteoClient(settings.open_meteo)
        ensemble = await client.fetch_ensemble(http, "London", 51.5, -0.13)

    Attributes:
        config: Effective client configuration.
    """

    def __init__(
        self,
        config: OpenMeteoClientConfig | None = None,
        cache: ForecastCache | None = None,
    ) -> None:
        """Initialize the client.

        Args:
            config: Client tuning. Defaults to
                :class:`OpenMeteoClientConfig` with the library defaults
                (6h TTL, 30s timeout, three retries).
            cache: Optional shared cache. If omitted, a cache with
                ``config.cache_ttl_hours`` is constructed and owned by
                this client. Pass an explicit cache to share state
                across multiple clients or for test isolation.
        """
        self.config = config or OpenMeteoClientConfig()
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
        """Remove all cached API responses.

        Returns:
            Number of cache entries removed.
        """
        return self._cache.clear()

    def __len__(self) -> int:
        """Return the current number of cached entries."""
        return len(self._cache)

    # ------------------------------------------------------------------
    # Single-model forecast
    # ------------------------------------------------------------------

    async def fetch_single_model(
        self,
        client: httpx.AsyncClient,
        city: str,
        lat: float,
        lon: float,
        model: str,
        days: int = DEFAULT_FORECAST_DAYS,
        metric: TempMetric = TempMetric.HIGH,
    ) -> Forecast:
        """Fetch a forecast for a single model from Open-Meteo.

        Supports three model identifiers:
            - "best_match"  -> /v1/forecast (daily high or low)
            - "ecmwf"       -> /v1/ecmwf (hourly, aggregate daily extreme)
            - "gfs"         -> /v1/gfs (hourly, aggregate daily extreme)

        Args:
            client: Async httpx client to use for the request.
            city: Human-readable city name.
            lat: Latitude of the location.
            lon: Longitude of the location.
            model: Model identifier (best_match, ecmwf, gfs).
            days: Number of forecast days to request.
            metric: Daily high vs low extreme to return.

        Returns:
            Parsed Forecast for the requested model.

        Raises:
            OpenMeteoError: On network, HTTP, parsing, or retry exhaustion errors.
            ValueError: If an unsupported model is requested.
        """
        key = _cache_key(lat, lon, model, days, metric)
        cached = self._cache.get(key)
        if isinstance(cached, dict):
            try:
                forecast = Forecast.from_dict(cached)
                if forecast.metric == metric:
                    return forecast
            except (ValueError, TypeError):
                pass

        if model == "best_match":
            url = BASE_URL_FORECAST
            params: dict[str, Any] = {
                "latitude": lat,
                "longitude": lon,
                "daily": _daily_temp_field(metric),
                "forecast_days": days,
                "temperature_unit": DEFAULT_TEMPERATURE_UNIT,
                "timezone": DEFAULT_TIMEZONE,
            }
            raw = await _http_get_with_retry(
                client, url, params, self.config.retry_delays, self.config.request_timeout_seconds
            )
            forecast = _parse_best_match_response(city, lat, lon, raw, metric)

        elif model == "ecmwf":
            url = BASE_URL_ECMWF
            params = {
                "latitude": lat,
                "longitude": lon,
                "hourly": "temperature_2m",
                "forecast_days": days,
            }
            raw = await _http_get_with_retry(
                client, url, params, self.config.retry_delays, self.config.request_timeout_seconds
            )
            forecast = _parse_hourly_to_daily_extreme(
                city, lat, lon, "ecmwf", raw, "temperature_2m", metric
            )

        elif model == "gfs":
            url = BASE_URL_GFS
            params = {
                "latitude": lat,
                "longitude": lon,
                "hourly": "temperature_2m",
                "forecast_days": days,
            }
            raw = await _http_get_with_retry(
                client, url, params, self.config.retry_delays, self.config.request_timeout_seconds
            )
            forecast = _parse_hourly_to_daily_extreme(
                city, lat, lon, "gfs", raw, "temperature_2m", metric
            )

        else:
            raise ValueError(f"Unsupported model: {model!r}. Use 'best_match', 'ecmwf', or 'gfs'.")

        self._cache.set(key, forecast.to_dict())
        return forecast

    # ------------------------------------------------------------------
    # Multi-model ensemble
    # ------------------------------------------------------------------

    async def fetch_ensemble(
        self,
        client: httpx.AsyncClient,
        city: str,
        lat: float,
        lon: float,
        models: list[str] | None = None,
        days: int = DEFAULT_FORECAST_DAYS,
        metric: TempMetric = TempMetric.HIGH,
    ) -> EnsembleForecast:
        """Fetch forecasts from multiple Open-Meteo models concurrently.

        Args:
            client: Async httpx client to use for requests.
            city: Human-readable city name.
            lat: Latitude of the location.
            lon: Longitude of the location.
            models: List of model identifiers to fetch. Defaults to all three.
            days: Number of forecast days to request.
            metric: Daily high vs low extreme to return.

        Returns:
            EnsembleForecast containing one Forecast per model that
            succeeded.

        Raises:
            OpenMeteoError: If every model fetch failed.
        """
        model_list = models if models is not None else ["best_match", "ecmwf", "gfs"]

        results = await asyncio.gather(
            *[
                self.fetch_single_model(
                    client, city, lat, lon, model, days=days, metric=metric
                )
                for model in model_list
            ],
            return_exceptions=True,
        )

        model_forecasts: dict[str, Forecast] = {}
        errors: list[str] = []

        for model, result in zip(model_list, results, strict=True):
            # Check BaseException (not just Exception): asyncio.gather's
            # return_exceptions=True can hand back any raised exception
            # object, and narrowing on the broader type is also what lets
            # mypy prove the else branch is a Forecast, not "Forecast |
            # BaseException".
            if isinstance(result, BaseException):
                errors.append(f"{model}: {result}")
            else:
                model_forecasts[model] = result

        if not model_forecasts:
            raise OpenMeteoError(f"All model fetches failed for {city}: {'; '.join(errors)}")

        return EnsembleForecast(
            city=city,
            lat=lat,
            lon=lon,
            model_forecasts=model_forecasts,
            metric=metric,
        )

    # ------------------------------------------------------------------
    # Previous model runs (lead-time-resolved history)
    # ------------------------------------------------------------------

    async def fetch_lead_time_hourly(
        self,
        client: httpx.AsyncClient,
        lat: float,
        lon: float,
        lead_days: Sequence[int],
        past_days: int,
        *,
        timezone: str = "auto",
    ) -> dict[int, tuple[list[str], list[float | None]]]:
        """Fetch past hourly temperatures as forecast at several lead times.

        Used by the calibration report to measure how forecast error
        grows with horizon. Each requested lead time comes back as its
        own hourly series covering the same window, so the caller can
        reduce them to daily extremes and difference them against
        station observations.

        The default ``timezone="auto"`` makes the API return local
        timestamps, so reducing to daily extremes yields the station's
        **local** calendar day — the window these markets settle on.

        Args:
            client: Async httpx client to use for the request.
            lat: Latitude of the location.
            lon: Longitude of the location.
            lead_days: Lead times in days. ``0`` means the run for the
                day itself; ``1..7`` mean forecasts issued that many
                days ahead.
            past_days: How many past days to cover.
            timezone: Open-Meteo timezone parameter. ``"auto"`` resolves
                to the location's local zone.

        Returns:
            Mapping from lead time to ``(timestamps, temperatures)``.
            Lead times the API omitted are absent from the mapping.

        Raises:
            ValueError: If ``lead_days`` is empty or ``past_days`` is
                not positive.
            OpenMeteoError: On network, HTTP, or retry exhaustion.
        """
        if not lead_days:
            msg = "lead_days must not be empty"
            raise ValueError(msg)
        if past_days <= 0:
            msg = f"past_days must be positive, got {past_days}"
            raise ValueError(msg)

        fields = {lead: _lead_time_hourly_field(lead) for lead in lead_days}
        params: dict[str, Any] = {
            "latitude": lat,
            "longitude": lon,
            "hourly": ",".join(dict.fromkeys(fields.values())),
            "past_days": past_days,
            "forecast_days": 1,
            "temperature_unit": DEFAULT_TEMPERATURE_UNIT,
            "timezone": timezone,
        }

        raw: dict[str, Any] = await _http_get_with_retry(
            client,
            BASE_URL_PREVIOUS_RUNS,
            params,
            self.config.retry_delays,
            self.config.request_timeout_seconds,
        )

        hourly = raw.get("hourly")
        if not isinstance(hourly, dict):
            raise OpenMeteoParseError("Missing or invalid 'hourly' field in previous-runs response")
        times = hourly.get("time")
        if not isinstance(times, list):
            raise OpenMeteoParseError("Missing or invalid 'time' in previous-runs hourly data")

        series: dict[int, tuple[list[str], list[float | None]]] = {}
        for lead, field in fields.items():
            values = hourly.get(field)
            if not isinstance(values, list):
                logger.warning("No hourly data for lead time {}d (field {})", lead, field)
                continue
            if len(values) != len(times):
                logger.warning(
                    "Mismatched lengths for lead {}d: times={}, values={}",
                    lead,
                    len(times),
                    len(values),
                )
                continue
            series[lead] = (
                [str(t) for t in times],
                [None if v is None else float(v) for v in values],
            )
        return series

    # ------------------------------------------------------------------
    # Historical (archive) fetch
    # ------------------------------------------------------------------

    async def fetch_historical_ensemble(
        self,
        client: httpx.AsyncClient,
        city: str,
        lat: float,
        lon: float,
        models: list[str] | None = None,
        start_date: date | None = None,
        end_date: date | None = None,
        metric: TempMetric = TempMetric.HIGH,
    ) -> EnsembleForecast:
        """Fetch historical daily extremes from the Open-Meteo archive API.

        Makes a single request that returns data for all requested models
        (best_match, ECMWF, GFS) for the given date range.

        Args:
            client: Async httpx client to use for the request.
            city: Human-readable city name.
            lat: Latitude of the location.
            lon: Longitude of the location.
            models: List of model identifiers to fetch. Defaults to all three.
            start_date: Start of the historical range (inclusive). Defaults to 60 days ago.
            end_date: End of the historical range (inclusive). Defaults to today.
            metric: Daily high vs low extreme to return.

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

        key = _archive_cache_key(lat, lon, start_str, end_str, metric)
        cached = self._cache.get(key)
        if isinstance(cached, dict):
            try:
                forecasts = _parse_archive_response(
                    city, lat, lon, cached, model_list, metric
                )
                return EnsembleForecast(
                    city=city,
                    lat=lat,
                    lon=lon,
                    model_forecasts={f.model_name: f for f in forecasts},
                    metric=metric,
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
            "daily": _daily_temp_field(metric),
            "temperature_unit": DEFAULT_TEMPERATURE_UNIT,
            "timezone": DEFAULT_TIMEZONE,
        }
        if archive_models:
            params["models"] = ",".join(archive_models)

        raw: dict[str, Any] = await _http_get_with_retry(
            client,
            BASE_URL_ARCHIVE,
            params,
            self.config.retry_delays,
            self.config.request_timeout_seconds,
        )

        self._cache.set(key, raw)

        forecasts = _parse_archive_response(city, lat, lon, raw, model_list, metric)
        return EnsembleForecast(
            city=city,
            lat=lat,
            lon=lon,
            model_forecasts={f.model_name: f for f in forecasts},
            metric=metric,
        )




__all__ = [
    "BASE_URL_FORECAST",
    "BASE_URL_ECMWF",
    "BASE_URL_GFS",
    "BASE_URL_ARCHIVE",
    "BASE_URL_PREVIOUS_RUNS",
    "DEFAULT_FORECAST_DAYS",
    "DEFAULT_RETRY_DELAYS",
    "OpenMeteoError",
    "OpenMeteoHTTPError",
    "OpenMeteoParseError",
    "OpenMeteoRetryExhaustedError",
    "OpenMeteoClient",
    "OpenMeteoClientConfig",
]
