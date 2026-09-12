"""Forecast calibration diagnostics.

Answers the question the trading thresholds cannot: *are the model's
probabilities any good?* Threshold tuning (``min_edge``, denylists)
only pays off when the probability feeding it is calibrated — a
distribution that is too narrow manufactures edge that does not exist,
and no ``min_edge`` is large enough to filter it out.

Two measurements live here:

**Residual statistics** — the spread of ``observed - forecast`` at a
given lead time. This is the sigma the probability model *should* be
using. :func:`residual_stats` computes it from paired forecast /
observation series.

**Reliability** — of all the buckets the model called 20% likely, how
many actually happened? :func:`reliability_bins` and
:func:`brier_score` turn ``(predicted_probability, outcome)`` pairs
into a calibration curve and a single score, so two sigma choices can
be compared head-to-head.

The module is deliberately free of I/O and config: callers supply the
already-fetched series and the sigma values to compare. That keeps the
math unit-testable and lets ``scripts/calibration.py`` own the
fetching.
"""

from __future__ import annotations

import math
from datetime import date
from typing import TYPE_CHECKING

from pydantic import BaseModel, Field

from weather_forecast.models.market import TempMetric

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

# Hourly samples required before a local day's extreme is trusted. The
# first and last day of a ``past_days`` window are partial; taking a
# daily max over 6 hours of overnight data would understate the high.
DEFAULT_MIN_HOURS_PER_DAY = 20


class ResidualStats(BaseModel):
    """Spread of ``observed - forecast`` over a set of paired days.

    Attributes:
        n: Number of paired (forecast, observation) days.
        bias: Mean residual in °C. Positive means the forecast runs
            cold (observations came in above it).
        std: Sample standard deviation of the residuals in °C. This is
            the empirical forecast error at whatever lead time the
            inputs came from — the value the probability model should
            use as sigma.
        mae: Mean absolute residual in °C.
        rmse: Root mean squared residual in °C.
    """

    n: int = Field(ge=0)
    bias: float
    std: float = Field(ge=0.0)
    mae: float = Field(ge=0.0)
    rmse: float = Field(ge=0.0)


class ReliabilityBin(BaseModel):
    """One row of a reliability (calibration) table.

    Attributes:
        lower: Inclusive lower edge of the predicted-probability bin.
        upper: Exclusive upper edge (inclusive for the final bin).
        count: Number of predictions that fell in the bin.
        mean_predicted: Mean predicted probability within the bin.
        observed_frequency: Fraction of those predictions that came
            true. A well-calibrated model has this close to
            :attr:`mean_predicted`; a lower value means the model is
            overconfident in that band.
    """

    lower: float = Field(ge=0.0, le=1.0)
    upper: float = Field(ge=0.0, le=1.0)
    count: int = Field(ge=0)
    mean_predicted: float = Field(ge=0.0, le=1.0)
    observed_frequency: float = Field(ge=0.0, le=1.0)


def daily_extremes(
    times: Sequence[str],
    temperatures: Sequence[float | None],
    metric: TempMetric = TempMetric.HIGH,
    *,
    min_hours: int = DEFAULT_MIN_HOURS_PER_DAY,
) -> dict[date, float]:
    """Reduce an hourly temperature series to one extreme per calendar day.

    The ``times`` are grouped by their date prefix, so when the series
    was fetched with ``timezone=auto`` the grouping follows the
    station's **local** calendar day — the same window Polymarket
    weather markets settle on.

    Args:
        times: Hourly ISO timestamps (``"2026-08-12T14:00"``). Only the
            first 10 characters are read, so both naive local and
            offset-suffixed forms work.
        temperatures: Hourly temperatures aligned with ``times``.
            ``None`` entries are skipped.
        metric: Whether to take the daily maximum or minimum.
        min_hours: Days with fewer non-null samples than this are
            dropped, so partial edge days do not skew the extreme.

    Returns:
        Mapping from local calendar date to that day's extreme in °C.

    Raises:
        ValueError: If ``times`` and ``temperatures`` differ in length.
    """
    if len(times) != len(temperatures):
        msg = f"times ({len(times)}) and temperatures ({len(temperatures)}) must align"
        raise ValueError(msg)

    grouped: dict[date, list[float]] = {}
    for stamp, value in zip(times, temperatures, strict=True):
        if value is None:
            continue
        try:
            day = date.fromisoformat(str(stamp)[:10])
        except ValueError:
            continue
        grouped.setdefault(day, []).append(float(value))

    reduce = max if metric is TempMetric.HIGH else min
    return {day: reduce(values) for day, values in grouped.items() if len(values) >= min_hours}


def residual_stats(
    forecasts: Mapping[date, float],
    observations: Mapping[date, float | None],
) -> ResidualStats:
    """Compute ``observed - forecast`` statistics over the overlapping days.

    Days missing from either series, or whose observation is ``None``,
    are skipped. The standard deviation uses the sample convention
    (``ddof=1``) because the residuals are a sample used to estimate
    the underlying forecast error, not a complete population.

    Args:
        forecasts: Forecast extreme per day, all issued at the same
            lead time.
        observations: Observed extreme per day (the settlement truth).

    Returns:
        The paired residual statistics. An empty overlap returns all
        zeros with ``n=0`` rather than raising, so a city with no
        station coverage degrades to a visibly empty row.
    """
    residuals = [
        float(observed) - forecasts[day]
        for day, observed in observations.items()
        if observed is not None and day in forecasts
    ]
    n = len(residuals)
    if n == 0:
        return ResidualStats(n=0, bias=0.0, std=0.0, mae=0.0, rmse=0.0)

    bias = sum(residuals) / n
    mae = sum(abs(r) for r in residuals) / n
    rmse = math.sqrt(sum(r * r for r in residuals) / n)
    if n > 1:
        variance = sum((r - bias) ** 2 for r in residuals) / (n - 1)
        std = math.sqrt(variance)
    else:
        std = 0.0

    return ResidualStats(n=n, bias=bias, std=std, mae=mae, rmse=rmse)


def reliability_bins(
    predictions: Sequence[tuple[float, bool]],
    *,
    n_bins: int = 10,
) -> list[ReliabilityBin]:
    """Bin ``(predicted_probability, outcome)`` pairs into a calibration table.

    Args:
        predictions: Pairs of predicted probability in ``[0, 1]`` and
            whether the event actually occurred.
        n_bins: Number of equal-width bins spanning ``[0, 1]``.

    Returns:
        One :class:`ReliabilityBin` per non-empty bin, ordered from
        lowest probability band upward. Empty bins are omitted so the
        printed table stays short.

    Raises:
        ValueError: If ``n_bins`` is not positive.
    """
    if n_bins <= 0:
        msg = f"n_bins must be positive, got {n_bins}"
        raise ValueError(msg)

    width = 1.0 / n_bins
    buckets: dict[int, list[tuple[float, bool]]] = {}
    for probability, outcome in predictions:
        clamped = min(max(float(probability), 0.0), 1.0)
        index = min(int(clamped / width), n_bins - 1)
        buckets.setdefault(index, []).append((clamped, outcome))

    table: list[ReliabilityBin] = []
    for index in sorted(buckets):
        entries = buckets[index]
        count = len(entries)
        table.append(
            ReliabilityBin(
                lower=index * width,
                upper=(index + 1) * width,
                count=count,
                mean_predicted=sum(p for p, _ in entries) / count,
                observed_frequency=sum(1 for _, hit in entries if hit) / count,
            )
        )
    return table


def brier_score(predictions: Sequence[tuple[float, bool]]) -> float:
    """Mean squared error of probabilistic predictions.

    Lower is better; 0.0 is perfect. The score is only meaningful
    relative to another score computed over the *same* prediction set,
    which is how :mod:`scripts.calibration` uses it — comparing the
    sigma the bot uses today against the empirical lead-time sigma.

    Args:
        predictions: Pairs of predicted probability and outcome.

    Returns:
        The Brier score, or ``0.0`` for an empty input.
    """
    if not predictions:
        return 0.0
    total = sum(
        (min(max(float(p), 0.0), 1.0) - (1.0 if hit else 0.0)) ** 2 for p, hit in predictions
    )
    return total / len(predictions)


__all__ = [
    "DEFAULT_MIN_HOURS_PER_DAY",
    "ReliabilityBin",
    "ResidualStats",
    "brier_score",
    "daily_extremes",
    "reliability_bins",
    "residual_stats",
]
