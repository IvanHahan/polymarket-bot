"""Unit tests for Kelly criterion position sizing."""

from __future__ import annotations

import os
from types import SimpleNamespace

os.environ["_WEATHER_BOT_SKIP_IMPORT_VALIDATION"] = "1"

import pytest

from weather_forecast.trader.sizing import (
    DailyExposureTracker,
    PositionSize,
    compute_kelly_fraction,
    size_position,
    size_position_with_exposure,
)


def _mock_settings(kelly_fraction: float = 0.25, max_position: float = 5.0, max_daily: float = 50.0):
    """Return a minimal mock settings object."""
    return SimpleNamespace(
        trading=SimpleNamespace(
            kelly_fraction=kelly_fraction,
            max_position_size=max_position,
            max_daily_exposure=max_daily,
        ),
    )


# ---------------------------------------------------------------------------
# compute_kelly_fraction
# ---------------------------------------------------------------------------


class TestComputeKellyFraction:
    """Tests for compute_kelly_fraction."""

    def test_plan_example(self, monkeypatch):
        """PLAN.md §4.2 example: market 0.18, model 0.32 → 4.2% bankroll."""
        monkeypatch.setenv("_WEATHER_BOT_SKIP_IMPORT_VALIDATION", "1")
        monkeypatch.setattr(
            "weather_forecast.trader.sizing.get_settings",
            lambda: _mock_settings(kelly_fraction=0.25),
        )

        # Market price $0.18, model says 32% probability
        # odds = (1 - 0.18) / 0.18 = 4.555...
        # kelly = (4.555 * 0.32 - 0.68) / 4.555 = 0.1705...
        # f_kelly = 0.1705 * 0.25 = 0.0426 → ~4.2%
        result = compute_kelly_fraction(forecast_prob=0.32, market_price=0.18)

        assert result == pytest.approx(0.0426, abs=0.001)

    def test_negative_kelly_returns_zero_or_negative(self, monkeypatch):
        """When market price >= forecast probability, Kelly is <= 0."""
        monkeypatch.setenv("_WEATHER_BOT_SKIP_IMPORT_VALIDATION", "1")
        monkeypatch.setattr(
            "weather_forecast.trader.sizing.get_settings",
            lambda: _mock_settings(kelly_fraction=0.25),
        )

        # Model says 20%, market prices at 30% → no edge
        result = compute_kelly_fraction(forecast_prob=0.20, market_price=0.30)

        assert result <= 0

    def test_zero_edge_exact(self, monkeypatch):
        """When forecast equals market price, Kelly is exactly 0."""
        monkeypatch.setenv("_WEATHER_BOT_SKIP_IMPORT_VALIDATION", "1")
        monkeypatch.setattr(
            "weather_forecast.trader.sizing.get_settings",
            lambda: _mock_settings(kelly_fraction=0.25),
        )

        result = compute_kelly_fraction(forecast_prob=0.50, market_price=0.50)

        assert result == pytest.approx(0.0, abs=0.0001)

    def test_custom_fraction(self, monkeypatch):
        """Custom Kelly fraction scales the result."""
        monkeypatch.setenv("_WEATHER_BOT_SKIP_IMPORT_VALIDATION", "1")
        monkeypatch.setattr(
            "weather_forecast.trader.sizing.get_settings",
            lambda: _mock_settings(kelly_fraction=0.25),
        )

        half = compute_kelly_fraction(
            forecast_prob=0.60, market_price=0.40, fraction=0.50
        )
        quarter = compute_kelly_fraction(
            forecast_prob=0.60, market_price=0.40, fraction=0.25
        )

        assert half == pytest.approx(quarter * 2, abs=0.001)

    def test_full_kelly(self, monkeypatch):
        """Fraction=1.0 returns full Kelly (aggressive)."""
        monkeypatch.setenv("_WEATHER_BOT_SKIP_IMPORT_VALIDATION", "1")
        monkeypatch.setattr(
            "weather_forecast.trader.sizing.get_settings",
            lambda: _mock_settings(kelly_fraction=0.25),
        )

        result = compute_kelly_fraction(
            forecast_prob=0.60, market_price=0.40, fraction=1.0
        )

        assert result > 0

    def test_invalid_prob_raises(self, monkeypatch):
        """Probabilities outside [0, 1] raise ValueError."""
        monkeypatch.setenv("_WEATHER_BOT_SKIP_IMPORT_VALIDATION", "1")

        with pytest.raises(ValueError, match="forecast_prob"):
            compute_kelly_fraction(forecast_prob=-0.1, market_price=0.5)

        with pytest.raises(ValueError, match="forecast_prob"):
            compute_kelly_fraction(forecast_prob=1.1, market_price=0.5)

    def test_invalid_price_raises(self, monkeypatch):
        """Market prices outside (0, 1) raise ValueError."""
        monkeypatch.setenv("_WEATHER_BOT_SKIP_IMPORT_VALIDATION", "1")

        with pytest.raises(ValueError, match="market_price"):
            compute_kelly_fraction(forecast_prob=0.5, market_price=0.0)

        with pytest.raises(ValueError, match="market_price"):
            compute_kelly_fraction(forecast_prob=0.5, market_price=1.0)


# ---------------------------------------------------------------------------
# size_position
# ---------------------------------------------------------------------------


class TestSizePosition:
    """Tests for size_position."""

    def test_known_size(self, monkeypatch):
        """Kelly fraction applied to bankroll gives correct position size."""
        monkeypatch.setenv("_WEATHER_BOT_SKIP_IMPORT_VALIDATION", "1")
        monkeypatch.setattr(
            "weather_forecast.trader.sizing.get_settings",
            lambda: _mock_settings(kelly_fraction=0.25, max_position=100.0),
        )

        # From PLAN.md example: market $0.18, model 32%
        # odds = (1 - 0.18) / 0.18 = 4.555...
        # kelly = (4.555 * 0.32 - 0.68) / 4.555 = 0.1705...
        # f_kelly = 0.1705 * 0.25 = 0.0426
        # size = 0.0426 * 1000 = 42.6
        pos = size_position(forecast_prob=0.32, market_price=0.18, bankroll=1000)

        assert pos.size == pytest.approx(42.6, abs=0.5)
        assert pos.kelly_fraction == pytest.approx(0.0426, abs=0.001)
        assert not pos.capped

    def test_negative_kelly_returns_zero(self, monkeypatch):
        """Negative Kelly returns size 0 with explanation."""
        monkeypatch.setenv("_WEATHER_BOT_SKIP_IMPORT_VALIDATION", "1")
        monkeypatch.setattr(
            "weather_forecast.trader.sizing.get_settings",
            lambda: _mock_settings(),
        )

        pos = size_position(forecast_prob=0.20, market_price=0.40, bankroll=1000)

        assert pos.size == 0.0
        assert "Kelly" in pos.reason

    def test_position_capped_at_max(self, monkeypatch):
        """Position size is capped at max_position_size."""
        monkeypatch.setenv("_WEATHER_BOT_SKIP_IMPORT_VALIDATION", "1")
        monkeypatch.setattr(
            "weather_forecast.trader.sizing.get_settings",
            lambda: _mock_settings(kelly_fraction=0.25, max_position=5.0),
        )

        # Very high edge → large Kelly fraction
        pos = size_position(forecast_prob=0.90, market_price=0.10, bankroll=10000)

        assert pos.size == pytest.approx(5.0, abs=0.001)
        assert pos.capped
        assert "max_position" in pos.reason


# ---------------------------------------------------------------------------
# DailyExposureTracker
# ---------------------------------------------------------------------------


class TestDailyExposureTracker:
    """Tests for DailyExposureTracker."""

    def test_initial_state(self):
        """Fresh tracker has full budget remaining."""
        tracker = DailyExposureTracker(max_daily_exposure=100.0)

        assert tracker.remaining == 100.0
        assert tracker.used == 0.0
        assert tracker.can_allocate(50.0)
        assert tracker.can_allocate(100.0)
        assert not tracker.can_allocate(100.1)

    def test_allocate_reduces_budget(self):
        """Allocation reduces remaining budget."""
        tracker = DailyExposureTracker(max_daily_exposure=100.0)

        tracker.allocate(30.0)
        assert tracker.used == 30.0
        assert tracker.remaining == 70.0

        tracker.allocate(40.0)
        assert tracker.used == 70.0
        assert tracker.remaining == 30.0

    def test_allocate_capped(self):
        """Allocation beyond budget is capped."""
        tracker = DailyExposureTracker(max_daily_exposure=100.0)

        approved = tracker.allocate(150.0)
        assert approved == 100.0
        assert tracker.used == 100.0
        assert tracker.remaining == 0.0

    def test_can_allocate_after_exhaustion(self):
        """Cannot allocate after budget is exhausted."""
        tracker = DailyExposureTracker(max_daily_exposure=50.0)

        tracker.allocate(50.0)
        assert not tracker.can_allocate(1.0)

    def test_reset(self):
        """Reset restores full budget."""
        tracker = DailyExposureTracker(max_daily_exposure=100.0)

        tracker.allocate(80.0)
        assert tracker.remaining == 20.0

        tracker.reset()
        assert tracker.remaining == 100.0
        assert tracker.used == 0.0


# ---------------------------------------------------------------------------
# size_position_with_exposure
# ---------------------------------------------------------------------------


class TestSizePositionWithExposure:
    """Tests for size_position_with_exposure."""

    def test_allows_within_budget(self, monkeypatch):
        """Position within daily budget is approved."""
        monkeypatch.setenv("_WEATHER_BOT_SKIP_IMPORT_VALIDATION", "1")
        monkeypatch.setattr(
            "weather_forecast.trader.sizing.get_settings",
            lambda: _mock_settings(max_position=100.0, max_daily=50.0),
        )

        tracker = DailyExposureTracker(max_daily_exposure=50.0)
        pos = size_position_with_exposure(
            forecast_prob=0.60,
            market_price=0.40,
            bankroll=100.0,
            tracker=tracker,
        )

        assert pos.size > 0
        assert tracker.used > 0

    def test_blocks_when_budget_exhausted(self, monkeypatch):
        """Position rejected when daily budget is exhausted."""
        monkeypatch.setenv("_WEATHER_BOT_SKIP_IMPORT_VALIDATION", "1")
        monkeypatch.setattr(
            "weather_forecast.trader.sizing.get_settings",
            lambda: _mock_settings(max_position=100.0, max_daily=10.0),
        )

        tracker = DailyExposureTracker(max_daily_exposure=10.0)
        tracker.allocate(10.0)  # Exhaust budget

        pos = size_position_with_exposure(
            forecast_prob=0.60,
            market_price=0.40,
            bankroll=100.0,
            tracker=tracker,
        )

        assert pos.size == 0.0
        assert "exposure" in pos.reason.lower()

    def test_partial_approval(self, monkeypatch):
        """Partial approval when position exceeds remaining budget."""
        monkeypatch.setenv("_WEATHER_BOT_SKIP_IMPORT_VALIDATION", "1")
        monkeypatch.setattr(
            "weather_forecast.trader.sizing.get_settings",
            lambda: _mock_settings(max_position=100.0, max_daily=10.0),
        )

        tracker = DailyExposureTracker(max_daily_exposure=10.0)
        tracker.allocate(8.0)  # $2 remaining

        # Position would cost more than $2
        pos = size_position_with_exposure(
            forecast_prob=0.80,
            market_price=0.20,
            bankroll=100.0,
            tracker=tracker,
        )

        # Should be capped to remaining budget
        assert pos.size * 0.20 <= 2.0
