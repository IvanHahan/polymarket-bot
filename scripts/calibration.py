#!/usr/bin/env python3
"""Forecast calibration report — is the model's probability any good?

Measures two things the trading config cannot tell you:

1. **How wrong the forecast actually is, by lead time.** For each city
   it pulls the forecast *as it was issued* 1, 3, 5, 7... days ahead
   (Open-Meteo previous-runs API), reduces it to the station's local
   daily extreme, and differences it against NOAA station observations
   — the settlement truth. The standard deviation of those residuals
   is the sigma the probability model should be using at that horizon.

2. **Whether the resulting bucket probabilities are calibrated.** Using
   the same fitted normal the strategy uses, it scores every 1°C EXACT
   bucket around the forecast against what actually happened, and
   prints a reliability table plus a Brier score — once with the sigma
   the bot uses today, once with the empirical lead-time sigma. The
   gap between the two is the phantom edge the bot is trading on.

Usage:
    python scripts/calibration.py --days 60
    python scripts/calibration.py --days 90 --leads 1,3,5,7 --metric low
    python scripts/calibration.py --city london --json report.json
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

import httpx
from scipy import stats

sys.path.insert(0, "src")

from weather_forecast.city_registry import CityRecord, StationRecord, get_city_registry
from weather_forecast.config import get_settings
from weather_forecast.engine.bias import load_bias_factors_for_city
from weather_forecast.engine.calibration import (
    ReliabilityBin,
    ResidualStats,
    brier_score,
    daily_extremes,
    reliability_bins,
    residual_stats,
)
from weather_forecast.engine.probabilities import probability_for_bucket
from weather_forecast.fetcher.noaa import NoaaClient
from weather_forecast.fetcher.open_meteo import OpenMeteoClient
from weather_forecast.models.market import BucketKind, TempMetric

DEFAULT_LEADS = (1, 3, 5, 7)
# How far either side of the forecast mean to score EXACT buckets. The
# strategy only trades degrees near the mean, so scoring ±5°C covers
# every bucket it could realistically take a position on.
BUCKET_SPAN_DEGREES = 5


@dataclass
class LeadResult:
    """Residual + calibration results for one city at one lead time."""

    lead_days: int
    residuals: ResidualStats
    sigma_current: float
    brier_current: float
    brier_empirical: float
    bins_current: list[ReliabilityBin] = field(default_factory=list)
    bins_empirical: list[ReliabilityBin] = field(default_factory=list)

    @property
    def overconfidence(self) -> float:
        """How many times too narrow the current sigma is (>1 is bad)."""
        if self.sigma_current <= 0:
            return 0.0
        return self.residuals.std / self.sigma_current


@dataclass
class CityResult:
    """All lead-time results for a single city.

    Attributes:
        city_key: Registry key for the city.
        display_name: Human-readable city name.
        station_name: NOAA station the market settles against.
        truth_source: Which series the residuals were measured against
            — ``"station"`` when NOAA observations overlapped the
            forecast window, ``"analysis"`` when they did not and the
            model's own day-0 run was used as a stand-in.
        station_offset: Station-minus-analysis statistics over whatever
            window NOAA does cover. When ``truth_source`` is
            ``"analysis"`` this is the missing error component: add it
            in quadrature to get total sigma.
        station_lag_days: How far behind today NOAA's most recent
            observation is.
        leads: Per-lead-time results.
        error: Why the city was skipped, if it was.
    """

    city_key: str
    display_name: str
    station_name: str
    truth_source: str = "station"
    station_offset: ResidualStats | None = None
    station_lag_days: int | None = None
    leads: list[LeadResult] = field(default_factory=list)
    error: str | None = None

    def combined_sigma(self, lead: LeadResult) -> float:
        """Total sigma for a lead time, folding in station error.

        Forecast-vs-analysis error and analysis-vs-station error are
        driven by different things (model skill vs grid/siting), so
        they add in quadrature.
        """
        station_std = self.station_offset.std if self.station_offset else 0.0
        if self.truth_source == "station":
            return lead.residuals.std
        return (lead.residuals.std**2 + station_std**2) ** 0.5


def _parse_point(spec: str) -> tuple[str, CityRecord]:
    """Build an ad-hoc city from ``NAME:LAT:LON:STATION_ID[:STATION_NAME]``.

    Lets the report run against a location that is not in the ``cities``
    table — useful on a workstation with an empty DB, or to vet a new
    city's calibration before letting the bot trade it.

    Args:
        spec: Colon-separated point specification.

    Returns:
        A ``(city_key, CityRecord)`` pair.

    Raises:
        ValueError: If the specification has too few fields or the
            coordinates are not numeric.
    """
    parts = spec.split(":")
    if len(parts) < 4:
        msg = f"--point needs NAME:LAT:LON:STATION_ID, got {spec!r}"
        raise ValueError(msg)
    name, lat_raw, lon_raw, station_id = parts[0], parts[1], parts[2], parts[3]
    station_name = parts[4] if len(parts) > 4 else name
    return name.lower(), CityRecord(
        name=name,
        lat=float(lat_raw),
        lon=float(lon_raw),
        station=StationRecord(icao="----", name=station_name, id=station_id),
        active=True,
    )


def _current_sigma(city_name: str, metric: TempMetric, min_std: float) -> float:
    """Reproduce the sigma the strategy would use today for this city.

    Mirrors :func:`weather_forecast.engine.probabilities.fit_normal`'s
    floor logic: the stored bias residual std, raised to the configured
    ``ensemble_min_std`` floor. Live runs may end up higher when the
    three models disagree, so this is the optimistic (narrowest) case —
    which is exactly the one that manufactures edge.
    """
    factors = load_bias_factors_for_city(city_name, metric=metric)
    stored = max((f.std for f in factors.values() if f.std > 0), default=0.0)
    return max(stored, min_std)


def _score_buckets(
    forecasts: dict[date, float],
    observations: dict[date, float | None],
    bias: float,
    sigma: float,
) -> list[tuple[float, bool]]:
    """Score EXACT 1°C buckets around each day's forecast.

    For every paired day, the forecast mean is bias-corrected and a
    normal with ``sigma`` is fitted — the same construction the
    strategy uses. Each integer degree within
    :data:`BUCKET_SPAN_DEGREES` of that mean becomes one prediction:
    the model's probability for that 1°C bucket, paired with whether
    the observed extreme actually landed in it.

    Args:
        forecasts: Forecast extreme per day at one lead time.
        observations: Observed extreme per day.
        bias: Mean residual to add to the forecast (bias correction).
        sigma: Standard deviation for the fitted normal.

    Returns:
        ``(predicted_probability, outcome)`` pairs across all days.
    """
    if sigma <= 0:
        return []

    predictions: list[tuple[float, bool]] = []
    for day, observed in observations.items():
        if observed is None or day not in forecasts:
            continue
        mu = forecasts[day] + bias
        distribution = stats.norm(loc=mu, scale=sigma)
        observed_degree = int(float(observed) // 1)
        centre = int(round(mu))
        for degree in range(centre - BUCKET_SPAN_DEGREES, centre + BUCKET_SPAN_DEGREES + 1):
            probability = probability_for_bucket(distribution, float(degree), BucketKind.EXACT)
            predictions.append((probability, degree == observed_degree))
    return predictions


async def _station_offset(
    city: CityRecord,
    metric: TempMetric,
    days: int,
    observed: dict[date, float | None],
    open_meteo: OpenMeteoClient,
    http_client: httpx.AsyncClient,
) -> ResidualStats | None:
    """Measure station-minus-analysis error over the window NOAA covers.

    This is the component the lead-time residuals miss when the forecast
    window has no station coverage: grid-cell versus airport-sensor
    error, plus any rounding the settlement source applies.
    """
    if not observed:
        return None
    start, end = min(observed), max(observed)
    try:
        ensemble = await open_meteo.fetch_historical_ensemble(
            http_client,
            city.name,
            city.lat,
            city.lon,
            models=["best_match"],
            start_date=start,
            end_date=end,
            metric=metric,
        )
    except Exception:  # noqa: BLE001 - the offset is a bonus, not the headline
        return None

    forecast = ensemble.model_forecasts.get("best_match")
    if forecast is None:
        return None
    # ``Forecast.dates`` are ISO strings; the observations are ``date``
    # objects, so they must be parsed before the two can be joined.
    archive = {
        date.fromisoformat(day): temp
        for day, temp in zip(forecast.dates, forecast.temperatures, strict=False)
        if temp is not None
    }
    stats = residual_stats(archive, observed)
    return stats if stats.n > 0 else None


async def _station_observations(
    city: CityRecord,
    metric: TempMetric,
    days: int,
    noaa: NoaaClient,
) -> tuple[dict[date, float | None], int | None]:
    """Fetch NOAA observations and report how stale the station feed is.

    Returns the observations keyed by date plus the ingest lag in days
    (``None`` when no usable window exists). The lag matters on its own:
    NCEI can run a year behind, which silently pushes bias calibration
    onto a window that does not overlap the period being traded.
    """
    try:
        start, end = await noaa.resolve_calibration_window(
            station_id=city.station.id,
            station_name=city.station.name,
            historical_days=days,
        )
    except Exception:  # noqa: BLE001 - a station with no coverage is not fatal
        return {}, None

    station = await noaa.fetch_station_data_async(
        station_id=city.station.id,
        station_name=city.station.name,
        start=start,
        end=end,
        metric=metric,
    )
    observed = {
        day: temp
        for day, temp in zip(station.dates, station.temperatures, strict=True)
        if temp is not None
    }
    lag = (date.today() - max(observed)).days if observed else None
    return dict(observed), lag


async def _analyse_city(
    city_key: str,
    city: CityRecord,
    *,
    leads: tuple[int, ...],
    days: int,
    metric: TempMetric,
    min_std: float,
    min_days: int,
    open_meteo: OpenMeteoClient,
    noaa: NoaaClient,
    http_client: httpx.AsyncClient,
) -> CityResult:
    """Run the residual + calibration analysis for one city."""
    result = CityResult(
        city_key=city_key,
        display_name=city.name,
        station_name=city.station.name,
    )

    # Lead 0 is the model's run for the day itself. It doubles as the
    # stand-in truth series when NOAA has not caught up to the window.
    try:
        series = await open_meteo.fetch_lead_time_hourly(
            http_client,
            lat=city.lat,
            lon=city.lon,
            lead_days=(0, *leads),
            past_days=days,
        )
    except Exception as exc:  # noqa: BLE001 - report and continue to next city
        result.error = f"forecast fetch failed: {exc}"
        return result

    if 0 not in series:
        result.error = "no day-0 analysis series returned"
        return result
    analysis = daily_extremes(*series[0], metric)

    try:
        observed, result.station_lag_days = await _station_observations(city, metric, days, noaa)
    except Exception as exc:  # noqa: BLE001 - report and continue to next city
        result.error = f"station fetch failed: {exc}"
        return result

    overlap = {day: temp for day, temp in observed.items() if day in analysis}
    if len(overlap) >= min_days:
        observations: dict[date, float | None] = dict(overlap)
        result.truth_source = "station"
    else:
        # NOAA is too far behind to score the forecast window directly.
        # Fall back to the analysis and measure the station offset over
        # the older window NOAA does cover, so the caller can still add
        # the two error sources together.
        observations = dict(analysis)
        result.truth_source = "analysis"
        result.station_offset = await _station_offset(
            city, metric, days, observed, open_meteo, http_client
        )

    sigma_current = _current_sigma(city.name, metric, min_std)

    for lead in leads:
        if lead not in series:
            continue
        times, temperatures = series[lead]
        forecasts = daily_extremes(times, temperatures, metric)
        residuals = residual_stats(forecasts, observations)
        if residuals.n == 0:
            continue

        current = _score_buckets(forecasts, observations, residuals.bias, sigma_current)
        empirical = _score_buckets(forecasts, observations, residuals.bias, residuals.std)
        result.leads.append(
            LeadResult(
                lead_days=lead,
                residuals=residuals,
                sigma_current=sigma_current,
                brier_current=brier_score(current),
                brier_empirical=brier_score(empirical),
                bins_current=reliability_bins(current),
                bins_empirical=reliability_bins(empirical),
            )
        )

    if not result.leads and result.error is None:
        result.error = "no overlapping forecast/observation days"
    return result


def _print_report(results: list[CityResult], metric: TempMetric, days: int) -> None:
    """Print the human-readable report to stdout."""
    print(f"\nForecast calibration — daily {metric.value}, last {days} days")
    print("=" * 78)

    for result in results:
        print(f"\n{result.display_name}  (station: {result.station_name})")
        if result.error:
            print(f"  skipped: {result.error}")
            continue

        if result.station_lag_days is not None and result.station_lag_days > days:
            print(
                f"  NOAA station feed is {result.station_lag_days} days behind — "
                "bias factors are calibrated on a window that does not overlap"
            )
        if result.truth_source == "analysis":
            offset = result.station_offset
            detail = f"station offset std {offset.std:.2f}°C" if offset else "offset unmeasured"
            print(f"  truth = model analysis (no overlapping station data); {detail}")

        print(
            f"  {'lead':>5}  {'n':>4}  {'bias':>7}  {'actual':>7}  "
            f"{'in use':>7}  {'ratio':>6}  {'Brier now':>10}  {'Brier fix':>10}"
        )
        for lead in result.leads:
            total = result.combined_sigma(lead)
            ratio = total / lead.sigma_current if lead.sigma_current > 0 else 0.0
            print(
                f"  {lead.lead_days:>4}d  {lead.residuals.n:>4}  "
                f"{lead.residuals.bias:>+7.2f}  {total:>7.2f}  "
                f"{lead.sigma_current:>7.2f}  {ratio:>6.2f}x  "
                f"{lead.brier_current:>10.4f}  {lead.brier_empirical:>10.4f}"
            )

    print("\n" + "=" * 78)
    print("'actual'  = empirical forecast error at that lead time (°C, 1 sigma).")
    print("            When truth is the analysis, the station offset is folded in")
    print("            in quadrature so the number stays comparable.")
    print("'in use'  = sigma the strategy fits its normal with today, °C")
    print("'ratio'   = actual / in use. Above 1.0 means the model is overconfident:")
    print("            it assigns more probability to central buckets than reality")
    print("            supports, which shows up as edge that is not there.")
    print("'Brier'   = probability accuracy (lower is better), scored on 1°C EXACT")
    print("            buckets: 'now' uses the current sigma, 'fix' uses 'actual'.")


def _print_reliability(results: list[CityResult]) -> None:
    """Print reliability tables for the shortest and longest lead times."""
    for result in results:
        if result.error or not result.leads:
            continue
        for lead in (result.leads[0], result.leads[-1]):
            if lead is result.leads[-1] and len(result.leads) == 1:
                continue
            print(f"\n{result.display_name} — reliability at {lead.lead_days}d (current sigma)")
            print(f"  {'predicted':>12}  {'observed':>9}  {'n':>6}")
            for row in lead.bins_current:
                if row.count == 0:
                    continue
                print(
                    f"  {row.mean_predicted:>11.1%}  {row.observed_frequency:>8.1%}  {row.count:>6}"
                )


def _to_payload(results: list[CityResult], metric: TempMetric, days: int) -> dict[str, Any]:
    """Build the JSON-serialisable form of the report."""
    return {
        "metric": metric.value,
        "days": days,
        "cities": [
            {
                "city_key": result.city_key,
                "display_name": result.display_name,
                "station_name": result.station_name,
                "truth_source": result.truth_source,
                "station_lag_days": result.station_lag_days,
                "station_offset_std": (
                    round(result.station_offset.std, 4) if result.station_offset else None
                ),
                "error": result.error,
                "leads": [
                    {
                        "lead_days": lead.lead_days,
                        "n": lead.residuals.n,
                        "bias": round(lead.residuals.bias, 4),
                        "empirical_std": round(lead.residuals.std, 4),
                        "combined_std": round(result.combined_sigma(lead), 4),
                        "sigma_in_use": round(lead.sigma_current, 4),
                        "overconfidence_ratio": round(lead.overconfidence, 4),
                        "mae": round(lead.residuals.mae, 4),
                        "rmse": round(lead.residuals.rmse, 4),
                        "brier_current": round(lead.brier_current, 6),
                        "brier_empirical": round(lead.brier_empirical, 6),
                        "reliability_current": [b.model_dump() for b in lead.bins_current],
                    }
                    for lead in result.leads
                ],
            }
            for result in results
        ],
    }


async def _amain(args: argparse.Namespace) -> int:
    """Async entry point: resolve cities, analyse each, print the report."""
    settings = get_settings()
    leads = tuple(int(x) for x in str(args.leads).split(",") if x.strip())
    metric = TempMetric.LOW if args.metric == "low" else TempMetric.HIGH

    if args.point:
        cities = dict(_parse_point(spec) for spec in args.point)
    else:
        cities = dict(get_city_registry().active())
        if args.city:
            wanted = {c.strip().lower() for c in args.city.split(",")}
            cities = {k: v for k, v in cities.items() if k.lower() in wanted}
        if not cities:
            print(
                "No matching active cities. Has city discovery run? "
                "Use --point NAME:LAT:LON:STATION_ID to analyse an ad-hoc location.",
                file=sys.stderr,
            )
            return 1

    open_meteo = OpenMeteoClient()
    noaa = NoaaClient()
    results: list[CityResult] = []

    async with httpx.AsyncClient(timeout=60.0) as http_client:
        for city_key, city in cities.items():
            results.append(
                await _analyse_city(
                    city_key,
                    city,
                    leads=leads,
                    days=args.days,
                    metric=metric,
                    min_std=settings.weather_strategy.ensemble_min_std,
                    min_days=args.min_days,
                    open_meteo=open_meteo,
                    noaa=noaa,
                    http_client=http_client,
                )
            )

    _print_report(results, metric, args.days)
    if args.reliability:
        _print_reliability(results)

    if args.json:
        Path(args.json).write_text(json.dumps(_to_payload(results, metric, args.days), indent=2))
        print(f"\nWrote {args.json}")
    return 0


def main() -> int:
    """Parse arguments and run the calibration report."""
    parser = argparse.ArgumentParser(description="Forecast calibration report")
    parser.add_argument("--days", type=int, default=60, help="Lookback window in days")
    parser.add_argument(
        "--leads",
        default=",".join(str(x) for x in DEFAULT_LEADS),
        help="Comma-separated forecast lead times in days",
    )
    parser.add_argument("--metric", choices=("high", "low"), default="high")
    parser.add_argument(
        "--min-days",
        type=int,
        default=20,
        help="Station days needed before NOAA is used as truth (else the analysis is)",
    )
    parser.add_argument("--city", help="Comma-separated city keys (default: all active)")
    parser.add_argument(
        "--point",
        action="append",
        metavar="NAME:LAT:LON:STATION_ID[:STATION_NAME]",
        help="Analyse an ad-hoc location instead of the city registry (repeatable)",
    )
    parser.add_argument("--json", help="Write the full report to this JSON path")
    parser.add_argument(
        "--reliability",
        action="store_true",
        help="Also print per-city reliability tables",
    )
    args = parser.parse_args()
    return asyncio.run(_amain(args))


if __name__ == "__main__":
    raise SystemExit(main())
