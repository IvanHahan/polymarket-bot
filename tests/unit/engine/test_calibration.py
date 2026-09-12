"""Unit tests for the forecast calibration diagnostics."""

from __future__ import annotations

from datetime import date

import pytest

from weather_forecast.engine.calibration import (
    brier_score,
    daily_extremes,
    reliability_bins,
    residual_stats,
)
from weather_forecast.models.market import TempMetric


def _hours(day: str, temps: list[float]) -> tuple[list[str], list[float | None]]:
    """Build an hourly series for one day from a list of temperatures."""
    times = [f"{day}T{hour:02d}:00" for hour in range(len(temps))]
    return times, list(temps)


class TestDailyExtremes:
    """Hourly series reduce to one extreme per local calendar day."""

    def test_takes_daily_max_for_high(self) -> None:
        times, temps = _hours("2026-08-12", [10.0 + i for i in range(24)])
        result = daily_extremes(times, temps, TempMetric.HIGH)
        assert result == {date(2026, 8, 12): 33.0}

    def test_takes_daily_min_for_low(self) -> None:
        times, temps = _hours("2026-08-12", [10.0 + i for i in range(24)])
        result = daily_extremes(times, temps, TempMetric.LOW)
        assert result == {date(2026, 8, 12): 10.0}

    def test_groups_multiple_days_separately(self) -> None:
        t1, v1 = _hours("2026-08-12", [15.0] * 24)
        t2, v2 = _hours("2026-08-13", [25.0] * 24)
        result = daily_extremes(t1 + t2, v1 + v2, TempMetric.HIGH)
        assert result == {date(2026, 8, 12): 15.0, date(2026, 8, 13): 25.0}

    def test_drops_partial_days_below_min_hours(self) -> None:
        """A day with only a few overnight readings must not become a 'high'."""
        full_t, full_v = _hours("2026-08-12", [20.0] * 24)
        partial_t, partial_v = _hours("2026-08-13", [5.0] * 6)
        result = daily_extremes(full_t + partial_t, full_v + partial_v, TempMetric.HIGH)
        assert date(2026, 8, 13) not in result
        assert result[date(2026, 8, 12)] == 20.0

    def test_skips_null_temperatures(self) -> None:
        times = [f"2026-08-12T{h:02d}:00" for h in range(24)]
        temps: list[float | None] = [20.0] * 23 + [None]
        result = daily_extremes(times, temps, TempMetric.HIGH, min_hours=23)
        assert result == {date(2026, 8, 12): 20.0}

    def test_handles_offset_suffixed_timestamps(self) -> None:
        times = [f"2026-08-12T{h:02d}:00+01:00" for h in range(24)]
        result = daily_extremes(times, [18.0] * 24, TempMetric.HIGH)
        assert result == {date(2026, 8, 12): 18.0}

    def test_mismatched_lengths_raise(self) -> None:
        with pytest.raises(ValueError, match="must align"):
            daily_extremes(["2026-08-12T00:00"], [1.0, 2.0], TempMetric.HIGH)


class TestResidualStats:
    """Residuals are observed minus forecast over overlapping days."""

    def test_computes_bias_and_spread(self) -> None:
        forecasts = {date(2026, 8, d): 20.0 for d in range(1, 6)}
        observations: dict[date, float | None] = {
            date(2026, 8, 1): 21.0,
            date(2026, 8, 2): 22.0,
            date(2026, 8, 3): 20.0,
            date(2026, 8, 4): 19.0,
            date(2026, 8, 5): 18.0,
        }
        stats = residual_stats(forecasts, observations)
        assert stats.n == 5
        assert stats.bias == pytest.approx(0.0)
        # Residuals are [1, 2, 0, -1, -2]; sample std (ddof=1) of that set.
        assert stats.std == pytest.approx(1.5811, abs=1e-3)
        assert stats.mae == pytest.approx(1.2)
        assert stats.rmse == pytest.approx(1.4142, abs=1e-3)

    def test_positive_bias_means_forecast_runs_cold(self) -> None:
        forecasts = {date(2026, 8, 1): 20.0, date(2026, 8, 2): 20.0}
        observations: dict[date, float | None] = {
            date(2026, 8, 1): 22.0,
            date(2026, 8, 2): 24.0,
        }
        assert residual_stats(forecasts, observations).bias == pytest.approx(3.0)

    def test_skips_days_missing_from_either_series(self) -> None:
        forecasts = {date(2026, 8, 1): 20.0}
        observations: dict[date, float | None] = {
            date(2026, 8, 1): 21.0,
            date(2026, 8, 2): 30.0,
        }
        assert residual_stats(forecasts, observations).n == 1

    def test_skips_null_observations(self) -> None:
        forecasts = {date(2026, 8, 1): 20.0, date(2026, 8, 2): 20.0}
        observations: dict[date, float | None] = {
            date(2026, 8, 1): 21.0,
            date(2026, 8, 2): None,
        }
        assert residual_stats(forecasts, observations).n == 1

    def test_empty_overlap_returns_zeros(self) -> None:
        stats = residual_stats({}, {})
        assert stats.n == 0
        assert stats.std == 0.0

    def test_single_day_has_no_spread(self) -> None:
        stats = residual_stats({date(2026, 8, 1): 20.0}, {date(2026, 8, 1): 21.0})
        assert stats.n == 1
        assert stats.std == 0.0
        assert stats.bias == pytest.approx(1.0)


class TestReliabilityBins:
    """Predictions bin into a calibration table."""

    def test_perfectly_calibrated_predictions(self) -> None:
        # Ten predictions at 50%, half of which happen.
        predictions = [(0.5, i % 2 == 0) for i in range(10)]
        bins = reliability_bins(predictions, n_bins=10)
        assert len(bins) == 1
        assert bins[0].mean_predicted == pytest.approx(0.5)
        assert bins[0].observed_frequency == pytest.approx(0.5)
        assert bins[0].count == 10

    def test_overconfident_predictions_show_gap(self) -> None:
        """Predicting 90% when it happens 10% of the time is visible."""
        predictions = [(0.9, i == 0) for i in range(10)]
        bins = reliability_bins(predictions, n_bins=10)
        assert bins[0].mean_predicted == pytest.approx(0.9)
        assert bins[0].observed_frequency == pytest.approx(0.1)

    def test_empty_bins_are_omitted(self) -> None:
        bins = reliability_bins([(0.05, True), (0.95, False)], n_bins=10)
        assert len(bins) == 2

    def test_probability_of_one_lands_in_final_bin(self) -> None:
        bins = reliability_bins([(1.0, True)], n_bins=10)
        assert len(bins) == 1
        assert bins[0].upper == pytest.approx(1.0)

    def test_empty_input_returns_empty_table(self) -> None:
        assert reliability_bins([]) == []

    def test_non_positive_bins_rejected(self) -> None:
        with pytest.raises(ValueError, match="n_bins must be positive"):
            reliability_bins([(0.5, True)], n_bins=0)


class TestBrierScore:
    """Brier score rewards accurate probabilities."""

    def test_perfect_prediction_scores_zero(self) -> None:
        assert brier_score([(1.0, True), (0.0, False)]) == pytest.approx(0.0)

    def test_worst_prediction_scores_one(self) -> None:
        assert brier_score([(0.0, True), (1.0, False)]) == pytest.approx(1.0)

    def test_coin_flip_scores_quarter(self) -> None:
        assert brier_score([(0.5, True), (0.5, False)]) == pytest.approx(0.25)

    def test_confident_and_wrong_scores_worse_than_uncertain(self) -> None:
        overconfident = brier_score([(0.9, False)])
        humble = brier_score([(0.5, False)])
        assert overconfident > humble

    def test_empty_input_returns_zero(self) -> None:
        assert brier_score([]) == 0.0
