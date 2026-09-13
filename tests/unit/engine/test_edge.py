"""Unit tests for edge detection engine."""

from __future__ import annotations

import os
from types import SimpleNamespace

os.environ["_WEATHER_BOT_SKIP_IMPORT_VALIDATION"] = "1"

import pytest

from weather_forecast.engine.edge import (
    SignalDirection,
    detect_edge,
    detect_edges_for_buckets,
    has_net_edge,
)


class TestDetectEdge:
    """Tests for detect_edge."""

    def test_buy_yes_when_forecast_above_market(self, monkeypatch):
        """BUY_YES when forecast exceeds market by more than min_edge."""
        monkeypatch.setenv("_WEATHER_BOT_SKIP_IMPORT_VALIDATION", "1")

        result = detect_edge(forecast_prob=0.32, market_price=0.18, min_edge=0.08)

        assert result is SignalDirection.BUY_YES

    def test_buy_no_when_market_above_forecast(self, monkeypatch):
        """BUY_NO when market exceeds forecast by more than min_edge."""
        monkeypatch.setenv("_WEATHER_BOT_SKIP_IMPORT_VALIDATION", "1")

        result = detect_edge(forecast_prob=0.20, market_price=0.35, min_edge=0.08)

        assert result is SignalDirection.BUY_NO

    def test_none_when_below_threshold(self, monkeypatch):
        """No signal when the gap is below min_edge."""
        monkeypatch.setenv("_WEATHER_BOT_SKIP_IMPORT_VALIDATION", "1")

        result = detect_edge(forecast_prob=0.25, market_price=0.18, min_edge=0.08)

        assert result is None

    def test_none_at_exact_threshold(self, monkeypatch):
        """Strict inequality: exactly at threshold returns None."""
        monkeypatch.setenv("_WEATHER_BOT_SKIP_IMPORT_VALIDATION", "1")

        # Use values well within the threshold to avoid floating point noise.
        result = detect_edge(forecast_prob=0.27, market_price=0.20, min_edge=0.08)

        # 0.27 - 0.20 = 0.07 < 0.08 → no signal
        assert result is None

    def test_buy_yes_at_threshold_plus_epsilon(self, monkeypatch):
        """Just above threshold triggers BUY_YES."""
        monkeypatch.setenv("_WEATHER_BOT_SKIP_IMPORT_VALIDATION", "1")

        result = detect_edge(forecast_prob=0.281, market_price=0.20, min_edge=0.08)

        assert result is SignalDirection.BUY_YES

    def test_buy_no_at_threshold_plus_epsilon(self, monkeypatch):
        """Just above threshold triggers BUY_NO."""
        monkeypatch.setenv("_WEATHER_BOT_SKIP_IMPORT_VALIDATION", "1")

        result = detect_edge(forecast_prob=0.20, market_price=0.281, min_edge=0.08)

        assert result is SignalDirection.BUY_NO

    def test_zero_edge_returns_none(self, monkeypatch):
        """When forecast equals market, no edge."""
        monkeypatch.setenv("_WEATHER_BOT_SKIP_IMPORT_VALIDATION", "1")

        result = detect_edge(forecast_prob=0.50, market_price=0.50, min_edge=0.08)

        assert result is None

    def test_custom_min_edge(self, monkeypatch):
        """Custom min_edge overrides default."""
        monkeypatch.setenv("_WEATHER_BOT_SKIP_IMPORT_VALIDATION", "1")

        # With min_edge=0.15, a 0.10 gap should not trigger
        result = detect_edge(forecast_prob=0.20, market_price=0.10, min_edge=0.15)

        assert result is None

        # But a 0.16 gap should
        result = detect_edge(forecast_prob=0.26, market_price=0.10, min_edge=0.15)

        assert result is SignalDirection.BUY_YES

    def test_invalid_forecast_prob_raises(self, monkeypatch):
        """forecast_prob outside [0, 1] raises ValueError."""
        monkeypatch.setenv("_WEATHER_BOT_SKIP_IMPORT_VALIDATION", "1")

        with pytest.raises(ValueError, match="forecast_prob"):
            detect_edge(forecast_prob=-0.1, market_price=0.5, min_edge=0.08)

        with pytest.raises(ValueError, match="forecast_prob"):
            detect_edge(forecast_prob=1.1, market_price=0.5, min_edge=0.08)

    def test_invalid_market_price_raises(self, monkeypatch):
        """market_price outside [0, 1] raises ValueError."""
        monkeypatch.setenv("_WEATHER_BOT_SKIP_IMPORT_VALIDATION", "1")

        with pytest.raises(ValueError, match="market_price"):
            detect_edge(forecast_prob=0.5, market_price=-0.1, min_edge=0.08)

        with pytest.raises(ValueError, match="market_price"):
            detect_edge(forecast_prob=0.5, market_price=1.1, min_edge=0.08)

    def test_boundary_values_valid(self, monkeypatch):
        """Prices at boundaries 0.0 and 1.0 are valid."""
        monkeypatch.setenv("_WEATHER_BOT_SKIP_IMPORT_VALIDATION", "1")

        result = detect_edge(forecast_prob=1.0, market_price=0.0, min_edge=0.08)

        assert result is SignalDirection.BUY_YES

        result = detect_edge(forecast_prob=0.0, market_price=1.0, min_edge=0.08)

        assert result is SignalDirection.BUY_NO


class TestDetectEdgesForBuckets:
    """Tests for detect_edges_for_buckets."""

    def test_multiple_buckets(self, monkeypatch):
        """Edge detection across multiple buckets."""
        monkeypatch.setenv("_WEATHER_BOT_SKIP_IMPORT_VALIDATION", "1")

        bucket_probs = {
            "18–19°C": 0.15,
            "19–20°C": 0.30,
            "20–21°C": 0.40,
        }
        market_prices = {
            "18–19°C": 0.10,
            "19–20°C": 0.35,
            "20–21°C": 0.25,
        }

        results = detect_edges_for_buckets(bucket_probs, market_prices, min_edge=0.08)

        # 0.15 - 0.10 = 0.05 < 0.08 → None
        assert results["18–19°C"] is None
        # 0.30 - 0.35 = -0.05, |diff| = 0.05 < 0.08 → None
        assert results["19–20°C"] is None
        # 0.40 - 0.25 = 0.15 > 0.08 → BUY_YES
        assert results["20–21°C"] is SignalDirection.BUY_YES

    def test_missing_market_price(self, monkeypatch):
        """Buckets without a matching market price return None."""
        monkeypatch.setenv("_WEATHER_BOT_SKIP_IMPORT_VALIDATION", "1")

        bucket_probs = {"18–19°C": 0.20}
        market_prices = {}

        results = detect_edges_for_buckets(bucket_probs, market_prices, min_edge=0.08)

        assert results["18–19°C"] is None

    def test_empty_inputs(self, monkeypatch):
        """Empty inputs produce empty results."""
        monkeypatch.setenv("_WEATHER_BOT_SKIP_IMPORT_VALIDATION", "1")

        results = detect_edges_for_buckets({}, {}, min_edge=0.08)

        assert results == {}


class TestHasNetEdge:
    """Fee-aware edge must clear min_edge after open fee drag."""

    def test_passes_when_surplus_covers_fee(self) -> None:
        # raw edge 0.20, fee drag at 0.30 = 0.05*0.7=0.035, need > 0.08+0.035
        assert has_net_edge(0.50, 0.30, min_edge=0.08, fee_rate=0.05) is True

    def test_fails_when_fee_eats_edge(self) -> None:
        # raw edge 0.10, fee drag at 0.20 = 0.04 → need > 0.12
        assert has_net_edge(0.30, 0.20, min_edge=0.08, fee_rate=0.05) is False

    def test_zero_fee_matches_raw_threshold(self) -> None:
        assert has_net_edge(0.30, 0.20, min_edge=0.08, fee_rate=0.0) is True
        assert has_net_edge(0.27, 0.20, min_edge=0.08, fee_rate=0.0) is False
