"""Unit tests for probability fitting and bucket mapping."""

from __future__ import annotations

import os

import pytest
from scipy import stats

from weather_forecast.engine.ensemble import EnsembleResult
from weather_forecast.engine.probabilities import (
    BucketProbabilities,
    fit_normal,
    lead_time_floor,
    map_to_buckets,
    probability_for_bucket,
)

os.environ["_WEATHER_BOT_SKIP_IMPORT_VALIDATION"] = "1"


class TestFitNormal:
    """Tests for fit_normal."""

    def test_known_mean_std(self):
        """Fitted distribution has the correct mean and std."""
        ensemble = EnsembleResult(
            mean=20.0,
            std=2.0,
            model_count=3,
            model_names=["a", "b", "c"],
            confidence="high",
        )
        dist = fit_normal(ensemble)

        assert dist.mean() == pytest.approx(20.0, abs=0.001)
        assert dist.std() == pytest.approx(2.0, abs=0.001)

    def test_zero_std_fallback(self):
        """Zero std falls back to sigma=1.0 to avoid degenerate distribution."""
        ensemble = EnsembleResult(
            mean=20.0,
            std=0.0,
            model_count=1,
            model_names=["a"],
            confidence="high",
        )
        dist = fit_normal(ensemble)

        assert dist.mean() == pytest.approx(20.0, abs=0.001)
        assert dist.std() == pytest.approx(1.0, abs=0.001)

    def test_residual_std_widens_sigma(self):
        """Historical residual std raises sigma above ensemble disagreement."""
        ensemble = EnsembleResult(
            mean=20.0,
            std=0.5,
            model_count=3,
            model_names=["a", "b", "c"],
            confidence="high",
        )
        dist = fit_normal(ensemble, min_std=1.0, residual_std=2.5)

        assert dist.std() == pytest.approx(2.5, abs=0.001)

    def test_residual_std_below_floor_uses_min_std(self):
        """Residual below min_std still respects the floor."""
        ensemble = EnsembleResult(
            mean=20.0,
            std=0.2,
            model_count=2,
            model_names=["a", "b"],
            confidence="high",
        )
        dist = fit_normal(ensemble, min_std=1.0, residual_std=0.4)

        assert dist.std() == pytest.approx(1.0, abs=0.001)

    def test_cdf_at_mean_is_half(self):
        """CDF at the mean of a normal distribution equals 0.5."""
        ensemble = EnsembleResult(
            mean=25.0,
            std=3.0,
            model_count=2,
            model_names=["a", "b"],
            confidence="high",
        )
        dist = fit_normal(ensemble)

        assert dist.cdf(25.0) == pytest.approx(0.5, abs=0.0001)


class TestLeadTimeFloor:
    """Sigma floor widens with forecast horizon."""

    def test_zero_lead_returns_base(self):
        assert lead_time_floor(1.5, 0, 0.45) == pytest.approx(1.5)

    def test_zero_growth_keeps_floor_flat(self):
        """growth_per_day=0.0 preserves the historical flat-floor behaviour."""
        assert lead_time_floor(1.5, 7, 0.0) == pytest.approx(1.5)

    def test_combines_in_quadrature(self):
        # sqrt(3^2 + (1.0 * 4)^2) == 5
        assert lead_time_floor(3.0, 4, 1.0) == pytest.approx(5.0)

    def test_grows_monotonically_with_lead(self):
        floors = [lead_time_floor(1.5, days, 0.45) for days in range(8)]
        assert floors == sorted(floors)
        assert floors[7] > floors[0]

    def test_matches_measured_seven_day_error(self):
        """The configured defaults reproduce the calibration report's 7d sigma."""
        assert lead_time_floor(1.5, 7, 0.45) == pytest.approx(3.45, abs=0.05)

    def test_negative_lead_treated_as_zero(self):
        assert lead_time_floor(1.5, -3, 0.45) == pytest.approx(1.5)


class TestFitNormalLeadTime:
    """fit_normal applies the lead-time floor."""

    @staticmethod
    def _ensemble(std: float = 0.2) -> EnsembleResult:
        return EnsembleResult(
            mean=20.0,
            std=std,
            model_count=3,
            model_names=["a", "b", "c"],
            confidence="high",
        )

    def test_distant_target_widens_sigma(self):
        near = fit_normal(self._ensemble(), min_std=1.5, lead_days=1, growth_per_day=0.45)
        far = fit_normal(self._ensemble(), min_std=1.5, lead_days=7, growth_per_day=0.45)
        assert far.std() > near.std()
        assert far.std() == pytest.approx(3.45, abs=0.05)

    def test_defaults_preserve_flat_floor(self):
        """Callers that pass neither argument keep the old behaviour."""
        dist = fit_normal(self._ensemble(), min_std=1.0)
        assert dist.std() == pytest.approx(1.0, abs=0.001)

    def test_wide_ensemble_disagreement_still_wins(self):
        """The floor is a lower bound, never a cap."""
        dist = fit_normal(self._ensemble(std=6.0), min_std=1.5, lead_days=7, growth_per_day=0.45)
        assert dist.std() == pytest.approx(6.0, abs=0.001)

    def test_wider_sigma_lowers_exact_bucket_probability(self):
        """The whole point: a 7-day bucket must not price like a 1-day bucket."""
        near = fit_normal(self._ensemble(), min_std=1.5, lead_days=1, growth_per_day=0.45)
        far = fit_normal(self._ensemble(), min_std=1.5, lead_days=7, growth_per_day=0.45)
        assert probability_for_bucket(far, 20.0) < probability_for_bucket(near, 20.0)


class TestProbabilityForBucket:
    """Tests for open-ended vs exact bucket probability mapping."""

    def test_exact_matches_one_degree_bin(self):
        """EXACT uses CDF(T+1) - CDF(T)."""
        from weather_forecast.models.market import BucketKind

        dist = stats.norm(loc=22.0, scale=2.0)
        expected = round(float(dist.cdf(23.0) - dist.cdf(22.0)), 4)
        assert probability_for_bucket(dist, 22.0, BucketKind.EXACT) == expected

    def test_at_most_is_left_tail_including_bin(self):
        """AT_MOST (22°C or below) is CDF(23), not a 1°C slice."""
        from weather_forecast.models.market import BucketKind

        dist = stats.norm(loc=25.0, scale=2.0)
        exact = probability_for_bucket(dist, 22.0, BucketKind.EXACT)
        at_most = probability_for_bucket(dist, 22.0, BucketKind.AT_MOST)
        assert at_most == round(float(dist.cdf(23.0)), 4)
        assert at_most > exact

    def test_at_least_is_right_tail_including_bin(self):
        """AT_LEAST (22°C or above) is 1 - CDF(22)."""
        from weather_forecast.models.market import BucketKind

        dist = stats.norm(loc=20.0, scale=2.0)
        at_least = probability_for_bucket(dist, 22.0, BucketKind.AT_LEAST)
        assert at_least == round(float(1.0 - dist.cdf(22.0)), 4)

    def test_below_excludes_named_bin(self):
        """BELOW (below 22) is CDF(22), smaller than AT_MOST."""
        from weather_forecast.models.market import BucketKind

        dist = stats.norm(loc=22.0, scale=2.0)
        below = probability_for_bucket(dist, 22.0, BucketKind.BELOW)
        at_most = probability_for_bucket(dist, 22.0, BucketKind.AT_MOST)
        assert below == round(float(dist.cdf(22.0)), 4)
        assert below < at_most

    def test_above_excludes_named_bin(self):
        """ABOVE (above 22) is 1 - CDF(23)."""
        from weather_forecast.models.market import BucketKind

        dist = stats.norm(loc=22.0, scale=2.0)
        above = probability_for_bucket(dist, 22.0, BucketKind.ABOVE)
        at_least = probability_for_bucket(dist, 22.0, BucketKind.AT_LEAST)
        assert above == round(float(1.0 - dist.cdf(23.0)), 4)
        assert above < at_least

    def test_open_ended_regression_not_confused_with_exact(self):
        """Regression: open-ended markets must not get exact-bin probability."""
        from weather_forecast.models.market import BucketKind

        # Mean far above threshold → exact bin near zero, at_most near 1? Wait —
        # mean=30, T=22 → left tail small for AT_MOST, right large for AT_LEAST.
        dist = stats.norm(loc=30.0, scale=1.5)
        exact = probability_for_bucket(dist, 22.0, BucketKind.EXACT)
        at_most = probability_for_bucket(dist, 22.0, BucketKind.AT_MOST)
        at_least = probability_for_bucket(dist, 22.0, BucketKind.AT_LEAST)
        assert exact < 0.01
        assert at_most < 0.01
        assert at_least > 0.99


class TestMapToBuckets:
    """Tests for map_to_buckets."""

    def test_known_distribution(self):
        """Bucket probabilities match hand-calculated values for known dist."""
        dist = stats.norm(loc=20.0, scale=2.0)
        buckets = [18.0, 19.0, 20.0, 21.0, 22.0]

        result = map_to_buckets(dist, buckets)

        # Bucket [20, 21) is centered around mean → highest probability
        assert result.probabilities["20.0–21.0°C"] > result.probabilities["18.0–19.0°C"]
        assert result.probabilities["20.0–21.0°C"] > result.probabilities["21.0–22.0°C"]
        assert len(result.probabilities) == 4
        assert result.bucket_boundaries == buckets

    def test_probabilities_sum_to_one(self):
        """Probabilities across all buckets sum to approximately 1.0."""
        dist = stats.norm(loc=20.0, scale=2.0)
        buckets = [15.0, 17.0, 19.0, 21.0, 23.0, 25.0]

        result = map_to_buckets(dist, buckets)

        total = sum(result.probabilities.values())
        # Tails outside [15, 25] leave ~1.25% mass unassigned
        assert total == pytest.approx(0.9875, abs=0.01)
        assert result.total_probability == pytest.approx(0.9875, abs=0.01)

    def test_single_bucket(self):
        """Two boundaries define a single bucket."""
        dist = stats.norm(loc=20.0, scale=2.0)
        buckets = [19.0, 21.0]

        result = map_to_buckets(dist, buckets)

        assert len(result.probabilities) == 1
        assert "19.0–21.0°C" in result.probabilities
        assert result.total_probability > 0.0
        assert result.total_probability <= 1.0

    def test_empty_buckets_raises(self):
        """Empty bucket list raises ValueError."""
        dist = stats.norm(loc=20.0, scale=2.0)

        with pytest.raises(ValueError, match="not be empty"):
            map_to_buckets(dist, [])

    def test_single_boundary_raises(self):
        """Single boundary value raises ValueError."""
        dist = stats.norm(loc=20.0, scale=2.0)

        with pytest.raises(ValueError, match="at least two"):
            map_to_buckets(dist, [20.0])

    def test_wide_buckets_capture_most_mass(self):
        """Wide buckets spanning many std devs capture nearly all probability."""
        dist = stats.norm(loc=20.0, scale=2.0)
        buckets = [10.0, 30.0]

        result = map_to_buckets(dist, buckets)

        assert result.total_probability == pytest.approx(1.0, abs=0.001)

    def test_bucket_probabilities_model(self):
        """BucketProbabilities stores data correctly and supports equality."""
        bp = BucketProbabilities(
            probabilities={"18–19°C": 0.5, "19–20°C": 0.5},
            bucket_boundaries=[18.0, 19.0, 20.0],
            total_probability=1.0,
        )

        assert bp.probabilities["18–19°C"] == 0.5
        assert bp.bucket_boundaries == [18.0, 19.0, 20.0]
        assert bp.total_probability == 1.0

        bp2 = BucketProbabilities(
            probabilities={"18–19°C": 0.5, "19–20°C": 0.5},
            bucket_boundaries=[18.0, 19.0, 20.0],
            total_probability=1.0,
        )
        assert bp == bp2

    def test_bucket_probabilities_inequality(self):
        """BucketProbabilities inequality works for different values."""
        bp1 = BucketProbabilities(
            probabilities={"a": 0.5},
            bucket_boundaries=[1.0, 2.0],
            total_probability=0.5,
        )
        bp2 = BucketProbabilities(
            probabilities={"a": 0.6},
            bucket_boundaries=[1.0, 2.0],
            total_probability=0.6,
        )
        assert bp1 != bp2
        assert bp1 != "not a BucketProbabilities"
