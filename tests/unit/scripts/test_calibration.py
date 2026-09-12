"""Unit tests for the calibration report script."""

from __future__ import annotations

import os
import sys
from datetime import date
from pathlib import Path

os.environ["_WEATHER_BOT_SKIP_IMPORT_VALIDATION"] = "1"

import pytest

# ``scripts`` is not an installed package, so the repo root has to be on
# the path before the script under test can be imported.
sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "src"))

from scripts.calibration import CityResult, LeadResult, _parse_point, _score_buckets
from weather_forecast.engine.calibration import ResidualStats


def _lead(std: float, sigma_current: float = 1.0) -> LeadResult:
    """Build a LeadResult with the given empirical and in-use sigma."""
    return LeadResult(
        lead_days=5,
        residuals=ResidualStats(n=30, bias=0.0, std=std, mae=0.0, rmse=0.0),
        sigma_current=sigma_current,
        brier_current=0.0,
        brier_empirical=0.0,
    )


class TestParsePoint:
    """Ad-hoc points let the report run without a populated registry."""

    def test_parses_full_specification(self) -> None:
        key, city = _parse_point("London:51.505:0.055:03776099999:London City")
        assert key == "london"
        assert city.name == "London"
        assert city.lat == pytest.approx(51.505)
        assert city.lon == pytest.approx(0.055)
        assert city.station.id == "03776099999"
        assert city.station.name == "London City"
        assert city.active is True

    def test_station_name_defaults_to_city_name(self) -> None:
        _, city = _parse_point("Paris:48.86:2.35:07156099999")
        assert city.station.name == "Paris"

    def test_too_few_fields_rejected(self) -> None:
        with pytest.raises(ValueError, match="NAME:LAT:LON:STATION_ID"):
            _parse_point("London:51.5")

    def test_non_numeric_coordinates_rejected(self) -> None:
        with pytest.raises(ValueError):
            _parse_point("London:north:0.055:03776099999")


class TestCombinedSigma:
    """Station error folds into the lead-time error in quadrature."""

    def test_station_truth_uses_lead_residual_directly(self) -> None:
        result = CityResult(
            city_key="london",
            display_name="London",
            station_name="London City",
            truth_source="station",
            station_offset=ResidualStats(n=50, bias=0.0, std=1.2, mae=0.0, rmse=0.0),
        )
        assert result.combined_sigma(_lead(2.0)) == pytest.approx(2.0)

    def test_analysis_truth_adds_station_offset_in_quadrature(self) -> None:
        result = CityResult(
            city_key="london",
            display_name="London",
            station_name="London City",
            truth_source="analysis",
            station_offset=ResidualStats(n=50, bias=0.0, std=3.0, mae=0.0, rmse=0.0),
        )
        # sqrt(4^2 + 3^2) == 5
        assert result.combined_sigma(_lead(4.0)) == pytest.approx(5.0)

    def test_analysis_truth_without_offset_falls_back_to_lead(self) -> None:
        result = CityResult(
            city_key="london",
            display_name="London",
            station_name="London City",
            truth_source="analysis",
        )
        assert result.combined_sigma(_lead(2.5)) == pytest.approx(2.5)


class TestOverconfidence:
    """The headline ratio flags a sigma that is too narrow."""

    def test_ratio_above_one_when_reality_is_wider(self) -> None:
        assert _lead(3.0, sigma_current=1.0).overconfidence == pytest.approx(3.0)

    def test_ratio_below_one_when_sigma_is_conservative(self) -> None:
        assert _lead(0.5, sigma_current=1.0).overconfidence == pytest.approx(0.5)

    def test_zero_sigma_does_not_divide_by_zero(self) -> None:
        assert _lead(3.0, sigma_current=0.0).overconfidence == 0.0


class TestScoreBuckets:
    """EXACT-bucket scoring pairs predicted probability with the outcome."""

    def test_exactly_one_bucket_per_day_is_a_hit(self) -> None:
        forecasts = {date(2026, 8, 1): 20.0, date(2026, 8, 2): 22.0}
        observations: dict[date, float | None] = {
            date(2026, 8, 1): 20.4,
            date(2026, 8, 2): 22.9,
        }
        predictions = _score_buckets(forecasts, observations, bias=0.0, sigma=2.0)
        assert sum(1 for _, hit in predictions if hit) == 2

    def test_probabilities_are_higher_near_the_forecast_mean(self) -> None:
        forecasts = {date(2026, 8, 1): 20.0}
        observations: dict[date, float | None] = {date(2026, 8, 1): 20.5}
        predictions = _score_buckets(forecasts, observations, bias=0.0, sigma=2.0)
        # The winning bucket sits on the mean, so it must be the most likely one.
        winner = next(p for p, hit in predictions if hit)
        assert winner == max(p for p, _ in predictions)

    def test_wider_sigma_flattens_the_peak(self) -> None:
        forecasts = {date(2026, 8, 1): 20.0}
        observations: dict[date, float | None] = {date(2026, 8, 1): 20.5}
        narrow = max(p for p, _ in _score_buckets(forecasts, observations, 0.0, 1.0))
        wide = max(p for p, _ in _score_buckets(forecasts, observations, 0.0, 3.0))
        assert narrow > wide

    def test_bias_shifts_the_distribution(self) -> None:
        forecasts = {date(2026, 8, 1): 20.0}
        observations: dict[date, float | None] = {date(2026, 8, 1): 23.5}
        uncorrected = next(p for p, hit in _score_buckets(forecasts, observations, 0.0, 1.5) if hit)
        corrected = next(p for p, hit in _score_buckets(forecasts, observations, 3.0, 1.5) if hit)
        assert corrected > uncorrected

    def test_days_missing_an_observation_are_skipped(self) -> None:
        forecasts = {date(2026, 8, 1): 20.0, date(2026, 8, 2): 21.0}
        observations: dict[date, float | None] = {
            date(2026, 8, 1): 20.5,
            date(2026, 8, 2): None,
        }
        predictions = _score_buckets(forecasts, observations, bias=0.0, sigma=2.0)
        assert sum(1 for _, hit in predictions if hit) == 1

    def test_non_positive_sigma_produces_nothing(self) -> None:
        forecasts = {date(2026, 8, 1): 20.0}
        observations: dict[date, float | None] = {date(2026, 8, 1): 20.5}
        assert _score_buckets(forecasts, observations, bias=0.0, sigma=0.0) == []
