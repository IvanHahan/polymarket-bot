"""Bias correction engine.

Computes the systematic offset between weather model forecasts and actual
NOAA station observations, then applies that correction to future forecasts.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

# ``_execute`` is the DB layer's cross-driver placeholder translator (sqlite ``?``
# <-> psycopg ``%s``); reused here so the four bias-factor queries below round-trip
# on PostgreSQL, not just SQLite. Found by the T-036 smoke test: a raw
# ``conn.execute("... WHERE city = ?")`` raised ``0 placeholders`` on psycopg.
from loguru import logger

from weather_forecast.db.connection import get_connection
from weather_forecast.db.queries import _execute
from weather_forecast.models.forecast import Forecast, StationData
from weather_forecast.models.market import TempMetric

# Minimum number of overlapping days needed for a reliable bias estimate.
MIN_OVERLAP_DAYS = 30

# Default fallback std when only a single overlap day is available.
DEFAULT_FALLBACK_STD = 1.0


class BiasError(Exception):
    """Base exception for bias correction errors."""


class InsufficientDataError(BiasError):
    """Raised when fewer than MIN_OVERLAP_DAYS of data are available."""


@dataclass(frozen=True)
class BiasFactor:
    """A computed bias correction factor for a city + model + metric combination.

    Attributes:
        city: City name.
        model_name: Weather model name (e.g. "best_match", "ecmwf").
        bias: Mean offset to add to forecast temperatures (°C).
            Positive means the model underpredicts (cold bias).
        sample_size: Number of days used to compute the bias.
        std: Standard deviation of the residuals (°C).
        computed_at: UTC timestamp when the bias was computed.
        metric: Daily high vs low the bias applies to.
    """

    city: str
    model_name: str
    bias: float
    sample_size: int
    std: float
    computed_at: datetime
    metric: TempMetric = TempMetric.HIGH


def _metric_from_row(row: Any) -> TempMetric:
    """Parse ``TempMetric`` from a DB row, defaulting to HIGH when absent."""
    try:
        return TempMetric(row["metric"])
    except (KeyError, ValueError):
        return TempMetric.HIGH


def _computed_at_from_row(value: Any) -> datetime:
    """Normalize ``computed_at`` from SQLite (str) or Postgres (datetime).

    SQLite stores ISO strings; psycopg returns ``datetime`` / ``date`` objects
    for timestamp columns. ``datetime.fromisoformat`` only accepts ``str``.
    """
    if isinstance(value, datetime):
        if value.tzinfo is None:
            return value.replace(tzinfo=UTC)
        return value
    if isinstance(value, str):
        parsed = datetime.fromisoformat(value)
        if parsed.tzinfo is None:
            return parsed.replace(tzinfo=UTC)
        return parsed
    raise TypeError(f"computed_at must be str or datetime, got {type(value).__name__}")


def compute_bias(
    station_data: StationData,
    forecast: Forecast,
) -> BiasFactor:
    """Compute the mean bias between station observations and a forecast.

    For every date that appears in both the station data and the forecast,
    computes ``actual - forecast``. The bias is the mean of these deltas.
    If fewer than :data:`MIN_OVERLAP_DAYS` overlap, the bias falls back to
    ``0.0`` and a warning is logged.

    Args:
        station_data: Historical daily temperatures from a NOAA station.
        forecast: A model forecast with aligned dates and temperatures.

    Returns:
        A ``BiasFactor`` with the computed correction.

    Raises:
        ValueError: If the forecast or station data has no valid overlapping
            dates at all.
    """
    if station_data.metric != forecast.metric:
        logger.warning(
            "Metric mismatch for bias computation: city={}, model={}, station={}, forecast={}",
            forecast.city,
            forecast.model_name,
            station_data.metric,
            forecast.metric,
        )
    if not forecast.dates:
        raise ValueError("forecast has no dates")
    if not station_data.dates:
        raise ValueError("station_data has no dates")

    # Build a lookup from date string -> forecast temperature.
    forecast_by_date: dict[str, float] = {}
    for d, t in zip(forecast.dates, forecast.temperatures, strict=False):
        forecast_by_date[d] = t

    # Build a lookup from date -> station temperature (convert date objects).
    station_by_date: dict[str, float] = {}
    for obs_date, obs_temp in zip(station_data.dates, station_data.temperatures, strict=False):
        if obs_temp is not None:
            station_by_date[obs_date.isoformat()] = obs_temp

    # Find overlapping dates with valid data.
    overlaps: list[float] = []
    for date_str, actual in station_by_date.items():
        predicted = forecast_by_date.get(date_str)
        if predicted is not None:
            overlaps.append(actual - predicted)

    if not overlaps:
        raise ValueError(
            f"no overlapping dates with valid data for "
            f"city={forecast.city}, model={forecast.model_name}"
        )

    sample_size = len(overlaps)
    if sample_size < MIN_OVERLAP_DAYS:
        logger.warning(
            "Insufficient overlap for bias computation: "
            "city={}, model={}, overlap={} (minimum={}). "
            "Falling back to zero bias.",
            forecast.city,
            forecast.model_name,
            sample_size,
            MIN_OVERLAP_DAYS,
        )
        bias = 0.0
        std = DEFAULT_FALLBACK_STD
    else:
        bias = sum(overlaps) / sample_size
        # Population std (we have the full overlap period).
        variance = sum((d - bias) ** 2 for d in overlaps) / sample_size
        std = variance**0.5 if variance > 0 else 0.0

    return BiasFactor(
        city=forecast.city,
        model_name=forecast.model_name,
        metric=forecast.metric,
        bias=bias,
        sample_size=sample_size,
        std=std,
        computed_at=datetime.now(UTC),
    )


def apply_bias(
    forecast: Forecast,
    bias_factor: BiasFactor,
) -> Forecast:
    """Apply a bias correction to a forecast.

    Adds ``bias_factor.bias`` to every temperature in the forecast and
    returns a new ``Forecast`` instance.

    Args:
        forecast: The original forecast to correct.
        bias_factor: Computed bias factor for this city and model.

    Returns:
        A new ``Forecast`` with bias-corrected temperatures.

    Raises:
        ValueError: If the city, model_name, or metric does not match.
    """
    if forecast.city != bias_factor.city:
        raise ValueError(f"city mismatch: forecast={forecast.city}, bias={bias_factor.city}")
    if forecast.model_name != bias_factor.model_name:
        raise ValueError(
            f"model mismatch: forecast={forecast.model_name}, bias={bias_factor.model_name}"
        )
    if forecast.metric != bias_factor.metric:
        raise ValueError(f"metric mismatch: forecast={forecast.metric}, bias={bias_factor.metric}")

    corrected_temps = [t + bias_factor.bias for t in forecast.temperatures]

    return Forecast(
        city=forecast.city,
        lat=forecast.lat,
        lon=forecast.lon,
        model_name=forecast.model_name,
        temperatures=corrected_temps,
        dates=list(forecast.dates),
        metric=forecast.metric,
    )


def compute_bias_for_ensemble(
    station_data: StationData,
    forecasts: list[Forecast],
) -> list[BiasFactor]:
    """Compute bias factors for every forecast in an ensemble.

    Args:
        station_data: Historical station observations.
        forecasts: List of forecasts (one per model) for the same city.

    Returns:
        List of ``BiasFactor`` objects, one per forecast. Forecasts that
        have no overlapping data are skipped.
    """
    results: list[BiasFactor] = []
    for forecast in forecasts:
        try:
            factor = compute_bias(station_data, forecast)
            results.append(factor)
        except ValueError as exc:
            logger.warning(
                "Skipping bias for {}/{}: {}",
                forecast.city,
                forecast.model_name,
                exc,
            )
    return results


# ---------------------------------------------------------------------------
# Database persistence
# ---------------------------------------------------------------------------


def count_bias_factors() -> int:
    """Return the number of rows in ``bias_factors``."""
    with get_connection() as conn:
        cursor = _execute(conn, "SELECT COUNT(*) AS n FROM bias_factors")
        row = cursor.fetchone()
    if row is None:
        return 0
    return int(row["n"] if isinstance(row, dict) else row[0])


def store_bias_factor(factor: BiasFactor) -> None:
    """Persist a bias factor to the database.

    Uses an upsert: if a row already exists for the same city + model + metric,
    it is replaced with the new values.

    Args:
        factor: The bias factor to persist.
    """
    with get_connection() as conn:
        _execute(
            conn,
            """
            INSERT INTO bias_factors
                (city, model_name, metric, bias, sample_size, std, computed_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(city, model_name, metric) DO UPDATE SET
                bias = excluded.bias,
                sample_size = excluded.sample_size,
                std = excluded.std,
                computed_at = excluded.computed_at
            """,
            (
                factor.city,
                factor.model_name,
                factor.metric.value,
                factor.bias,
                factor.sample_size,
                factor.std,
                factor.computed_at.isoformat(),
            ),
        )


def load_bias_factor(
    city: str,
    model_name: str,
    metric: TempMetric = TempMetric.HIGH,
) -> BiasFactor | None:
    """Load the most recent bias factor for a city + model + metric.

    Args:
        city: City name.
        model_name: Weather model name.
        metric: Daily high vs low the bias applies to.

    Returns:
        The latest ``BiasFactor`` or ``None`` if none exists.
    """
    with get_connection() as conn:
        cursor = _execute(
            conn,
            """
            SELECT city, model_name, metric, bias, sample_size, std, computed_at
            FROM bias_factors
            WHERE city = ? AND model_name = ? AND metric = ?
            ORDER BY computed_at DESC
            LIMIT 1
            """,
            (city, model_name, metric.value),
        )
        row = cursor.fetchone()

    if row is None:
        return None

    return BiasFactor(
        city=row["city"],
        model_name=row["model_name"],
        metric=_metric_from_row(row),
        bias=row["bias"],
        sample_size=row["sample_size"],
        std=row["std"],
        computed_at=_computed_at_from_row(row["computed_at"]),
    )


def load_bias_factors_for_city(
    city: str,
    metric: TempMetric = TempMetric.HIGH,
) -> dict[str, BiasFactor]:
    """Load the latest bias factor for every model for a city and metric.

    Args:
        city: City name.
        metric: Daily high vs low the bias applies to.

    Returns:
        Mapping from model_name to ``BiasFactor``.
    """
    with get_connection() as conn:
        cursor = _execute(
            conn,
            """
            SELECT city, model_name, metric, bias, sample_size, std, computed_at
            FROM bias_factors
            WHERE city = ? AND metric = ?
            ORDER BY model_name, computed_at DESC
            """,
            (city, metric.value),
        )
        rows = cursor.fetchall()

    # Keep only the most recent per model (rows are ordered by model_name,
    # computed_at DESC so the first row for each model is the latest).
    seen: set[str] = set()
    result: dict[str, BiasFactor] = {}
    for row in rows:
        model = row["model_name"]
        if model in seen:
            continue
        seen.add(model)
        result[model] = BiasFactor(
            city=row["city"],
            model_name=model,
            metric=_metric_from_row(row),
            bias=row["bias"],
            sample_size=row["sample_size"],
            std=row["std"],
            computed_at=_computed_at_from_row(row["computed_at"]),
        )
    return result


def delete_bias_factor(
    city: str,
    model_name: str,
    metric: TempMetric = TempMetric.HIGH,
) -> None:
    """Delete a bias factor from the database.

    Args:
        city: City name.
        model_name: Weather model name.
        metric: Daily high vs low the bias applies to.
    """
    with get_connection() as conn:
        _execute(
            conn,
            "DELETE FROM bias_factors WHERE city = ? AND model_name = ? AND metric = ?",
            (city, model_name, metric.value),
        )


# ---------------------------------------------------------------------------
# Automated daily recalculation
# ---------------------------------------------------------------------------


def recalculate_bias_for_city(
    city: str,
    station_data: StationData,
    forecasts: list[Forecast],
) -> list[BiasFactor]:
    """Recompute and store bias factors for all models of a city.

    This is the entry-point intended for daily pipeline runs.

    Args:
        city: City name (used for logging).
        station_data: Historical station observations.
        forecasts: Current forecasts from each model.

    Returns:
        List of computed (and stored) bias factors.
    """
    logger.info("Recalculating bias for city={}", city)
    factors = compute_bias_for_ensemble(station_data, forecasts)
    for factor in factors:
        store_bias_factor(factor)
        logger.info(
            "Stored bias: city={} model={} bias={:.3f}°C n={} std={:.3f}",
            factor.city,
            factor.model_name,
            factor.bias,
            factor.sample_size,
            factor.std,
        )
    return factors
