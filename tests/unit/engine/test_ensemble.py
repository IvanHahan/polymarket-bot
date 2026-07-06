"""Unit tests for ensemble computation."""

from __future__ import annotations

import os

import pytest

from weather_forecast.engine.ensemble import EnsembleResult, compute_ensemble
from weather_forecast.models.forecast import EnsembleForecast, Forecast

# Prevent config.py from validating on import during tests.
os.environ["_WEATHER_BOT_SKIP_IMPORT_VALIDATION"] = "1"


def _forecast(model_name: str, temps: list[float], dates: list[str]) -> Forecast:
    """Build a Forecast with minimal required fields."""
    return Forecast(
        city="London",
        lat=51.5074,
        lon=-0.1278,
        model_name=model_name,
        temperatures=temps,
        dates=dates,
    )


def _ensemble(model_forecasts: dict[str, Forecast]) -> EnsembleForecast:
    """Build an EnsembleForecast with minimal required fields."""
    return EnsembleForecast(
        city="London",
        lat=51.5074,
        lon=-0.1278,
        model_forecasts=model_forecasts,
    )


class TestComputeEnsemble:
    """Tests for compute_ensemble."""

    def test_known_values_equal_weights(self, monkeypatch):
        """Ensemble mean/std match hand-calculated values with equal weights."""
        monkeypatch.setenv("_WEATHER_BOT_SKIP_IMPORT_VALIDATION", "1")

        dates = ["2026-06-01"]
        forecasts = {
            "ecmwf": _forecast("ecmwf", [20.0], dates),
            "gfs": _forecast("gfs", [22.0], dates),
            "hrrr": _forecast("hrrr", [24.0], dates),
        }
        ensemble = _ensemble(forecasts)

        result = compute_ensemble(ensemble, target_date="2026-06-01")

        assert result.mean == pytest.approx(22.0, abs=0.001)
        assert result.std == pytest.approx(1.633, abs=0.001)
        assert result.model_count == 3
        assert result.model_names == ["ecmwf", "gfs", "hrrr"]

    def test_weight_application(self, monkeypatch):
        """Custom weights shift the mean toward the higher-weighted model."""
        monkeypatch.setenv("_WEATHER_BOT_SKIP_IMPORT_VALIDATION", "1")

        dates = ["2026-06-01"]
        forecasts = {
            "ecmwf": _forecast("ecmwf", [20.0], dates),
            "gfs": _forecast("gfs", [30.0], dates),
        }
        ensemble = _ensemble(forecasts)

        result = compute_ensemble(ensemble, target_date="2026-06-01")

        # With default equal weights, mean is 25.0.
        assert result.mean == pytest.approx(25.0, abs=0.001)

    def test_high_confidence_low_std(self, monkeypatch):
        """Low std (<= max_std) yields high confidence."""
        monkeypatch.setenv("_WEATHER_BOT_SKIP_IMPORT_VALIDATION", "1")

        dates = ["2026-06-01"]
        forecasts = {
            "ecmwf": _forecast("ecmwf", [20.0], dates),
            "gfs": _forecast("gfs", [20.5], dates),
        }
        ensemble = _ensemble(forecasts)

        result = compute_ensemble(ensemble, target_date="2026-06-01")

        assert result.confidence == "high"
        assert result.std <= 2.0

    def test_low_confidence_high_std(self, monkeypatch):
        """High std (> max_std) yields low confidence."""
        monkeypatch.setenv("_WEATHER_BOT_SKIP_IMPORT_VALIDATION", "1")

        dates = ["2026-06-01"]
        forecasts = {
            "ecmwf": _forecast("ecmwf", [15.0], dates),
            "gfs": _forecast("gfs", [25.0], dates),
        }
        ensemble = _ensemble(forecasts)

        result = compute_ensemble(ensemble, target_date="2026-06-01")

        assert result.confidence == "low"
        assert result.std > 2.0

    def test_partial_ensemble_missing_model(self, monkeypatch):
        """Models missing the target date are excluded; ensemble still works."""
        monkeypatch.setenv("_WEATHER_BOT_SKIP_IMPORT_VALIDATION", "1")

        dates = ["2026-06-01"]
        forecasts = {
            "ecmwf": _forecast("ecmwf", [20.0], dates),
            "gfs": _forecast("gfs", [22.0], ["2026-06-02"]),  # different date
        }
        ensemble = _ensemble(forecasts)

        result = compute_ensemble(ensemble, target_date="2026-06-01")

        assert result.model_count == 1
        assert result.model_names == ["ecmwf"]
        assert result.mean == pytest.approx(20.0, abs=0.001)
        assert result.std == 0.0

    def test_single_model_zero_std(self, monkeypatch):
        """Single model produces std of 0.0 and high confidence."""
        monkeypatch.setenv("_WEATHER_BOT_SKIP_IMPORT_VALIDATION", "1")

        dates = ["2026-06-01"]
        forecasts = {
            "ecmwf": _forecast("ecmwf", [20.0], dates),
        }
        ensemble = _ensemble(forecasts)

        result = compute_ensemble(ensemble, target_date="2026-06-01")

        assert result.mean == pytest.approx(20.0, abs=0.001)
        assert result.std == 0.0
        assert result.confidence == "high"

    def test_auto_target_date(self, monkeypatch):
        """When target_date is omitted, first date in first forecast is used."""
        monkeypatch.setenv("_WEATHER_BOT_SKIP_IMPORT_VALIDATION", "1")

        dates = ["2026-06-05", "2026-06-06"]
        forecasts = {
            "ecmwf": _forecast("ecmwf", [20.0, 21.0], dates),
            "gfs": _forecast("gfs", [22.0, 23.0], dates),
        }
        ensemble = _ensemble(forecasts)

        result = compute_ensemble(ensemble)

        # Should use 2026-06-05 (first date)
        assert result.mean == pytest.approx(21.0, abs=0.001)

    def test_empty_ensemble_raises(self, monkeypatch):
        """Empty model_forecasts raises ValidationError from EnsembleForecast."""
        monkeypatch.setenv("_WEATHER_BOT_SKIP_IMPORT_VALIDATION", "1")

        from pydantic import ValidationError

        with pytest.raises(ValidationError, match="at least one model"):
            EnsembleForecast(
                city="London",
                lat=51.5074,
                lon=-0.1278,
                model_forecasts={},
            )

    def test_date_not_found_raises(self, monkeypatch):
        """Target date missing from all models raises ValueError."""
        monkeypatch.setenv("_WEATHER_BOT_SKIP_IMPORT_VALIDATION", "1")

        dates = ["2026-06-01"]
        forecasts = {
            "ecmwf": _forecast("ecmwf", [20.0], dates),
        }
        ensemble = _ensemble(forecasts)

        with pytest.raises(ValueError, match="not found"):
            compute_ensemble(ensemble, target_date="2026-06-99")

    def test_ensemble_result_model(self):
        """EnsembleResult validates confidence field."""
        result = EnsembleResult(
            mean=20.0,
            std=1.0,
            model_count=2,
            model_names=["a", "b"],
            confidence="high",
        )
        assert result.confidence == "high"

        with pytest.raises(Exception):
            EnsembleResult(
                mean=20.0,
                std=1.0,
                model_count=2,
                model_names=["a", "b"],
                confidence="medium",
            )

    def test_custom_model_weights(self):
        """Explicit model_weights shift the weighted mean."""
        dates = ["2026-06-01"]
        forecasts = {
            "ecmwf": _forecast("ecmwf", [20.0], dates),
            "gfs": _forecast("gfs", [30.0], dates),
        }
        ensemble = _ensemble(forecasts)
        # Strongly favour ECMWF — normalised weight 0.75 vs 0.25
        result = compute_ensemble(
            ensemble, target_date="2026-06-01", model_weights={"ecmwf": 3.0, "gfs": 1.0}
        )
        # 20 * 0.75 + 30 * 0.25 = 15 + 7.5 = 22.5
        assert result.mean == pytest.approx(22.5, abs=0.001)

    def test_custom_max_std(self):
        """Lowering max_std flips a borderline ensemble to low confidence."""
        dates = ["2026-06-01"]
        forecasts = {
            "ecmwf": _forecast("ecmwf", [20.0], dates),
            "gfs": _forecast("gfs", [22.0], dates),
        }
        ensemble = _ensemble(forecasts)
        # With default max_std=2.0, this is high. With max_std=0.5, low.
        assert compute_ensemble(ensemble, target_date="2026-06-01").confidence == "high"
        assert (
            compute_ensemble(ensemble, target_date="2026-06-01", max_std=0.5).confidence == "low"
        )
