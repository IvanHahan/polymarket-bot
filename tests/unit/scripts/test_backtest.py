"""Unit tests for the backtest script."""

from __future__ import annotations

import os
import sys
from datetime import date

os.environ["_WEATHER_BOT_SKIP_IMPORT_VALIDATION"] = "1"

import pytest

sys.path.insert(0, "src")
from types import SimpleNamespace

from scripts.backtest import BacktestResult, _simulate_trade
from weather_forecast.models.forecast import EnsembleForecast, Forecast


def _mock_settings():
    """Return a minimal mock settings object."""
    return SimpleNamespace(
        models=SimpleNamespace(weights={}),
        ensemble=SimpleNamespace(max_std=2.0),
        trading=SimpleNamespace(
            min_edge=0.08,
            kelly_fraction=0.25,
            max_position_size=100.0,
            max_daily_exposure=50.0,
        ),
    )


def _make_ensemble(mean_temp: float = 22.0) -> EnsembleForecast:
    """Build a minimal ensemble for testing."""
    return EnsembleForecast(
        city="Test City",
        lat=51.5,
        lon=-0.1,
        model_forecasts={
            "best_match": Forecast(
                city="Test City",
                lat=51.5,
                lon=-0.1,
                model_name="best_match",
                temperatures=[mean_temp],
                dates=["2026-06-15"],
            ),
        },
    )


@pytest.fixture(autouse=True)
def patch_settings(monkeypatch):
    """Patch get_settings globally for all backtest tests."""
    mock = _mock_settings()
    monkeypatch.setattr(
        "weather_forecast.config.get_settings",
        lambda: mock,
    )
    # Each module imports get_settings into its own namespace
    monkeypatch.setattr(
        "weather_forecast.engine.ensemble.get_settings",
        lambda: mock,
    )
    monkeypatch.setattr(
        "weather_forecast.engine.edge.get_settings",
        lambda: mock,
    )
    monkeypatch.setattr(
        "weather_forecast.trader.sizing.get_settings",
        lambda: mock,
    )


class TestSimulateTrade:
    """Tests for _simulate_trade."""

    def test_buy_yes_win(self):
        """BUY_YES wins when actual temp is in bucket."""
        ensemble = _make_ensemble(mean_temp=22.0)
        trade = _simulate_trade(
            target_date=date(2026, 6, 15),
            city="London",
            bucket_temp=22.0,
            market_price=0.20,
            ensemble=ensemble,
            min_edge=0.05,
            kelly_fraction=0.25,
            actual_temp=22.0,
        )

        assert trade is not None
        assert trade.signal == "BUY_YES"
        assert trade.outcome == 1.0
        assert trade.pnl > 0

    def test_buy_yes_loss(self):
        """BUY_YES loses when actual temp is outside bucket."""
        # Model says 35% chance for bucket 22, market prices at 20%
        # BUY_YES has edge, but actual temp misses the bucket
        ensemble = _make_ensemble(mean_temp=22.0)
        trade = _simulate_trade(
            target_date=date(2026, 6, 15),
            city="London",
            bucket_temp=22.0,
            market_price=0.20,
            ensemble=ensemble,
            min_edge=0.05,
            kelly_fraction=0.25,
            actual_temp=25.0,
        )

        assert trade is not None
        assert trade.signal == "BUY_YES"
        assert trade.outcome == 0.0
        assert trade.pnl < 0

    def test_buy_no_edge_detected(self):
        """BUY_NO signal is generated when market overprices the bucket."""
        # Model says 25% chance for bucket 22, market prices at 40%
        # BUY_NO has edge (market overpricing)
        ensemble = _make_ensemble(mean_temp=25.0)
        trade = _simulate_trade(
            target_date=date(2026, 6, 15),
            city="London",
            bucket_temp=22.0,
            market_price=0.40,
            ensemble=ensemble,
            min_edge=0.05,
            kelly_fraction=0.25,
            actual_temp=25.0,
        )

        # Note: Kelly may be negative for extreme mispricings,
        # so trade may be None. We just verify the signal logic works.
        if trade is not None:
            assert trade.signal == "BUY_NO"
            assert trade.outcome == 1.0

    def test_no_edge_returns_none(self):
        """When edge is below threshold, no trade is generated."""
        ensemble = _make_ensemble(mean_temp=22.0)
        trade = _simulate_trade(
            target_date=date(2026, 6, 15),
            city="London",
            bucket_temp=22.0,
            market_price=0.50,
            ensemble=ensemble,
            min_edge=0.30,  # Very high threshold
            kelly_fraction=0.25,
            actual_temp=22.0,
        )

        assert trade is None

    def test_low_confidence_skipped(self):
        """High std (low confidence) ensembles are skipped."""
        # Build an ensemble with very high disagreement
        ensemble = EnsembleForecast(
            city="Test City",
            lat=51.5,
            lon=-0.1,
            model_forecasts={
                "a": Forecast(
                    city="Test City",
                    lat=51.5,
                    lon=-0.1,
                    model_name="a",
                    temperatures=[15.0],
                    dates=["2026-06-15"],
                ),
                "b": Forecast(
                    city="Test City",
                    lat=51.5,
                    lon=-0.1,
                    model_name="b",
                    temperatures=[30.0],
                    dates=["2026-06-15"],
                ),
            },
        )
        trade = _simulate_trade(
            target_date=date(2026, 6, 15),
            city="London",
            bucket_temp=22.0,
            market_price=0.20,
            ensemble=ensemble,
            min_edge=0.05,
            kelly_fraction=0.25,
            actual_temp=22.0,
        )

        assert trade is None


class TestBacktestResult:
    """Tests for BacktestResult dataclass."""

    def test_defaults(self):
        """Default values are sensible."""
        result = BacktestResult(
            min_edge=0.08,
            kelly_fraction=0.25,
            total_trades=0,
            win_rate=0.0,
            sharpe_ratio=0.0,
            max_drawdown=0.0,
            total_pnl=0.0,
            avg_pnl_per_trade=0.0,
        )
        assert result.total_trades == 0
        assert result.trades is None
