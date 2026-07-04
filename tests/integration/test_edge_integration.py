"""Integration tests for edge detection through the full probability pipeline.

Verifies that forecast probabilities computed from ensemble distributions
map correctly to market buckets and produce expected edge signals.
"""

from __future__ import annotations

import os
from types import SimpleNamespace

os.environ["_WEATHER_BOT_SKIP_IMPORT_VALIDATION"] = "1"

import pytest
from scipy import stats

from weather_forecast.engine.edge import (
    SignalDirection,
    detect_edge,
    detect_edges_for_buckets,
)
from weather_forecast.engine.ensemble import compute_ensemble
from weather_forecast.engine.probabilities import fit_normal, map_to_buckets
from weather_forecast.models.forecast import EnsembleForecast, Forecast


def _mock_settings(weights: dict[str, float] | None = None, max_std: float = 2.0):
    """Return a minimal mock settings object for testing."""
    return SimpleNamespace(
        models=SimpleNamespace(weights=weights or {}),
        ensemble=SimpleNamespace(max_std=max_std),
    )


@pytest.fixture
def london_ensemble() -> EnsembleForecast:
    """Return an ensemble forecast for London with three models."""
    dates = ["2026-06-15"]
    return EnsembleForecast(
        city="London",
        lat=51.5074,
        lon=-0.1278,
        model_forecasts={
            "best_match": Forecast(
                city="London",
                lat=51.5074,
                lon=-0.1278,
                model_name="best_match",
                temperatures=[21.0],
                dates=dates,
            ),
            "ecmwf": Forecast(
                city="London",
                lat=51.5074,
                lon=-0.1278,
                model_name="ecmwf",
                temperatures=[22.0],
                dates=dates,
            ),
            "gfs": Forecast(
                city="London",
                lat=51.5074,
                lon=-0.1278,
                model_name="gfs",
                temperatures=[20.0],
                dates=dates,
            ),
        },
    )


# ---------------------------------------------------------------------------
# Full pipeline: ensemble → probabilities → edge detection
# ---------------------------------------------------------------------------


@pytest.mark.integration
def test_full_pipeline_buy_yes_edge(london_ensemble: EnsembleForecast) -> None:
    """Ensemble → probabilities → edge detection yields BUY_YES when market underprices."""
    # Step 1: Compute ensemble
    ensemble_result = compute_ensemble(
        london_ensemble, target_date="2026-06-15", settings=_mock_settings()
    )
    assert ensemble_result.mean == pytest.approx(21.0, abs=0.1)

    # Step 2: Fit normal distribution
    distribution = fit_normal(ensemble_result)

    # Step 3: Map to temperature buckets (e.g. 20–21°C, 21–22°C, 22–23°C)
    buckets = [19.0, 20.0, 21.0, 22.0, 23.0]
    bucket_probs = map_to_buckets(distribution, buckets)

    # The bucket around the mean (21–22°C) should have high probability
    # (With mean exactly 21.0, the 20-21 and 21-22 buckets are symmetric)
    assert bucket_probs.probabilities["21.0–22.0°C"] >= bucket_probs.probabilities["19.0–20.0°C"]

    # Step 4: Market prices the 21–22°C bucket at 0.12, model says ~0.35
    market_price = 0.12
    model_prob = bucket_probs.probabilities["21.0–22.0°C"]
    assert model_prob > 0.20  # Sanity: should be a significant probability

    signal = detect_edge(model_prob, market_price, min_edge=0.08)
    assert signal is SignalDirection.BUY_YES


@pytest.mark.integration
def test_full_pipeline_buy_no_edge(london_ensemble: EnsembleForecast) -> None:
    """Ensemble → probabilities → edge detection yields BUY_NO when market overprices."""
    ensemble_result = compute_ensemble(
        london_ensemble, target_date="2026-06-15", settings=_mock_settings()
    )
    distribution = fit_normal(ensemble_result)
    buckets = [19.0, 20.0, 21.0, 22.0, 23.0]
    bucket_probs = map_to_buckets(distribution, buckets)

    # Market overprices the 20–21°C bucket
    model_prob = bucket_probs.probabilities["20.0–21.0°C"]
    market_price = 0.55  # Market thinks it's much more likely than model

    signal = detect_edge(model_prob, market_price, min_edge=0.08)
    assert signal is SignalDirection.BUY_NO


@pytest.mark.integration
def test_full_pipeline_no_edge_when_agreement(london_ensemble: EnsembleForecast) -> None:
    """When market price is close to model probability, no edge is detected."""
    ensemble_result = compute_ensemble(
        london_ensemble, target_date="2026-06-15", settings=_mock_settings()
    )
    distribution = fit_normal(ensemble_result)
    buckets = [19.0, 20.0, 21.0, 22.0, 23.0]
    bucket_probs = map_to_buckets(distribution, buckets)

    # Set market price very close to model probability
    model_prob = bucket_probs.probabilities["21.0–22.0°C"]
    signal = detect_edge(model_prob, model_prob, min_edge=0.08)
    assert signal is None


@pytest.mark.integration
def test_edge_detection_with_multiple_buckets() -> None:
    """detect_edges_for_buckets handles multiple market buckets in one call."""
    # Create a simple distribution centred at 25°C
    distribution = stats.norm(loc=25.0, scale=2.0)
    buckets = [22.0, 23.0, 24.0, 25.0, 26.0, 27.0]
    bucket_probs = map_to_buckets(distribution, buckets)

    # Market prices: underprices 24–25, overprices 25–26, neutral on others
    market_prices = {
        "22.0–23.0°C": 0.08,
        "23.0–24.0°C": 0.10,
        "24.0–25.0°C": 0.05,
        "25.0–26.0°C": 0.40,
        "26.0–27.0°C": 0.08,
    }

    signals = detect_edges_for_buckets(bucket_probs.probabilities, market_prices, min_edge=0.08)

    # 24–25: model prob ~0.19, market 0.05 → edge ~0.14 → BUY_YES
    assert signals["24.0–25.0°C"] is SignalDirection.BUY_YES
    # 25–26: model prob ~0.19, market 0.40 → edge ~0.21 → BUY_NO
    assert signals["25.0–26.0°C"] is SignalDirection.BUY_NO
    # 22–23: model prob ~0.06, market 0.08 → edge ~0.02 → None
    assert signals["22.0–23.0°C"] is None


@pytest.mark.integration
def test_pipeline_with_high_disagreement_skipped() -> None:
    """When models disagree heavily, the high std leads to lower peak probabilities
    and edge detection respects the confidence threshold."""
    dates = ["2026-06-15"]
    # Models disagree wildly: 15°C, 25°C, 35°C
    ensemble = EnsembleForecast(
        city="Disagree City",
        lat=0.0,
        lon=0.0,
        model_forecasts={
            "a": Forecast(
                city="Disagree City",
                lat=0.0,
                lon=0.0,
                model_name="a",
                temperatures=[15.0],
                dates=dates,
            ),
            "b": Forecast(
                city="Disagree City",
                lat=0.0,
                lon=0.0,
                model_name="b",
                temperatures=[25.0],
                dates=dates,
            ),
            "c": Forecast(
                city="Disagree City",
                lat=0.0,
                lon=0.0,
                model_name="c",
                temperatures=[35.0],
                dates=dates,
            ),
        },
    )

    result = compute_ensemble(ensemble, target_date="2026-06-15", settings=_mock_settings())
    assert result.std > 5.0  # Very high disagreement
    assert result.confidence == "low"

    distribution = fit_normal(result)
    buckets = [20.0, 21.0, 22.0, 23.0, 24.0, 25.0, 26.0]
    bucket_probs = map_to_buckets(distribution, buckets)

    # With such high std, probabilities are spread thin across buckets
    total = bucket_probs.total_probability
    assert total < 0.5  # Most mass is outside these narrow buckets

    # The 24–25 bucket is near the mean but probability is low due to wide spread
    model_prob = bucket_probs.probabilities.get("24.0–25.0°C", 0.0)
    # Wide disagreement means we have low confidence; check the pipeline handles it
    # either by returning a signal or None, but without crashing
    signal = detect_edge(model_prob, 0.15, min_edge=0.08)
    # With wide spread the model prob is low (~0.04), market at 0.15
    # gives BUY_NO since market overprices relative to model
    assert signal in (SignalDirection.BUY_NO, None)
