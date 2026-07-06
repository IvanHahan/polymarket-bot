"""Unit tests for the WeatherStrategy.

Tests the Job interface (execute, run_cities) and the internal
per-market evaluation logic. External dependencies (HTTP, CLOB, Gamma,
DB) are mocked.
"""

from __future__ import annotations

import os
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

os.environ["_WEATHER_BOT_SKIP_IMPORT_VALIDATION"] = "1"

import pytest

from weather_forecast.jobs.job import JobContext
from weather_forecast.strategies.weather_strategy import (
    DEFAULT_TRIGGER_TIMES,
    CityResult,
    WeatherStrategy,
)

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def mock_settings(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """Mock settings with trading config."""
    settings = SimpleNamespace(
        trading=SimpleNamespace(
            min_edge=0.08,
            kelly_fraction=0.25,
            min_liquidity=500.0,
        ),
        models=SimpleNamespace(weights={"ecmwf": 0.5, "gfs": 0.5}),
        schedule=SimpleNamespace(frequency_hours=6, pipeline_delay_minutes=15),
        ensemble=SimpleNamespace(max_std=2.0, min_std=1.0),
        dry_run=True,
        polymarket_private_key="0x" + "ab" * 32,
        polygon_rpc_url="https://polygon-rpc.com",
        orders=SimpleNamespace(default_type="FOK", types_allowed=["FOK", "FAK"]),
        database_url="sqlite:///:memory:",
    )
    monkeypatch.setattr(
        "weather_forecast.strategies.weather_strategy.get_settings",
        lambda: settings,
    )
    return settings


@pytest.fixture
def mock_ensemble() -> SimpleNamespace:
    """Minimal EnsembleForecast."""
    from weather_forecast.models.forecast import EnsembleForecast, Forecast

    return EnsembleForecast(
        city="London",
        lat=51.5074,
        lon=-0.1278,
        model_forecasts={
            "ecmwf": Forecast(
                city="London",
                lat=51.5074,
                lon=-0.1278,
                model_name="ecmwf",
                temperatures=[21.0],
                dates=["2026-06-15"],
            ),
            "gfs": Forecast(
                city="London",
                lat=51.5074,
                lon=-0.1278,
                model_name="gfs",
                temperatures=[22.0],
                dates=["2026-06-15"],
            ),
        },
    )


@pytest.fixture
def mock_market() -> SimpleNamespace:
    """Mock Market."""
    from weather_forecast.models.market import Market

    return Market(
        condition_id="cond-123",
        question="Will London temperature be 21°C?",
        city="London",
        bucket_temp=21.0,
        token_ids={"Yes": "tk-yes", "No": "tk-no"},
        outcome_prices={"Yes": 0.20, "No": 0.80},
        liquidity=1000.0,
        expiration_date=datetime(2026, 6, 16, tzinfo=UTC),
    )


@pytest.fixture
def strategy(mock_settings: SimpleNamespace) -> WeatherStrategy:
    """Strategy instance with mocked settings."""
    return WeatherStrategy(settings=mock_settings)


# ---------------------------------------------------------------------------
# Construction
# ---------------------------------------------------------------------------


class TestConstruction:
    def test_default_schedule(self, mock_settings: SimpleNamespace) -> None:
        s = WeatherStrategy(settings=mock_settings)
        assert s.job_id == "weather_strategy"
        assert s.name == "Weather Strategy"
        assert s.schedule.trigger_times == DEFAULT_TRIGGER_TIMES

    def test_custom_schedule(self, mock_settings: SimpleNamespace) -> None:
        from weather_forecast.jobs.job import Schedule

        sched = Schedule(trigger_times=[(3, 0), (9, 0)])
        s = WeatherStrategy(schedule=sched, settings=mock_settings)
        assert s.schedule.trigger_times == [(3, 0), (9, 0)]


# ---------------------------------------------------------------------------
# CityResult
# ---------------------------------------------------------------------------


class TestCityResult:
    def test_defaults(self) -> None:
        r = CityResult(city="London", run_id="r1")
        assert r.success is True
        assert r.error == ""
        assert r.signals_found == 0


# ---------------------------------------------------------------------------
# execute (Job entry point)
# ---------------------------------------------------------------------------


class TestExecute:
    @pytest.mark.asyncio
    async def test_no_cities_returns_empty(
        self, monkeypatch: pytest.MonkeyPatch, mock_settings: SimpleNamespace
    ) -> None:
        monkeypatch.setattr(
            "weather_forecast.strategies.weather_strategy.get_cities",
            lambda: {},
        )
        s = WeatherStrategy(settings=mock_settings)
        result = await s.execute(JobContext())
        assert result.success is True
        assert result.data == {"cities": [], "total": 0, "signals": 0}

    @pytest.mark.asyncio
    async def test_cities_run(
        self,
        strategy: WeatherStrategy,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        async def fake_run_city(*args, **kwargs):
            return CityResult(city="London", run_id="abc", signals_found=2)

        monkeypatch.setattr(strategy, "_run_city", fake_run_city)
        monkeypatch.setattr(
            "weather_forecast.strategies.weather_strategy.get_cities",
            lambda: {"london": SimpleNamespace(name="London", active=True)},
        )

        result = await strategy.execute(JobContext())
        assert result.success is True
        assert result.data == {
            "cities": [
                {
                    "city": "London",
                    "run_id": "abc",
                    "success": True,
                    "error": "",
                    "signals_found": 2,
                }
            ],
            "total": 1,
            "signals": 2,
        }


# ---------------------------------------------------------------------------
# _run_cities
# ---------------------------------------------------------------------------


class TestRunCities:
    @pytest.mark.asyncio
    async def test_no_active_cities(
        self, strategy: WeatherStrategy, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(
            "weather_forecast.strategies.weather_strategy.get_cities",
            lambda: {"london": SimpleNamespace(name="London", active=False)},
        )
        results = await strategy.run_cities()
        assert results == []

    @pytest.mark.asyncio
    async def test_city_failure_continues(
        self, strategy: WeatherStrategy, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async def fake_run_city(*args, **kwargs):
            raise RuntimeError("boom")

        monkeypatch.setattr(strategy, "_run_city", fake_run_city)
        monkeypatch.setattr(
            "weather_forecast.strategies.weather_strategy.get_cities",
            lambda: {
                "london": SimpleNamespace(name="London", active=True),
                "paris": SimpleNamespace(name="Paris", active=True),
            },
        )

        results = await strategy.run_cities()
        assert len(results) == 2
        assert all(not r.success for r in results)
        assert {r.city for r in results} == {"London", "Paris"}


# ---------------------------------------------------------------------------
# _evaluate_market (the signal computation)
# ---------------------------------------------------------------------------


class TestEvaluateMarket:
    @pytest.fixture
    def _shared_expiration(self) -> datetime:
        return datetime(2026, 6, 16, tzinfo=UTC)

    @pytest.mark.asyncio
    async def test_no_bucket_temp_returns_false(
        self, strategy: WeatherStrategy, mock_ensemble: SimpleNamespace
    ) -> None:
        market = SimpleNamespace(
            condition_id="c1",
            bucket_temp=None,
            token_ids={"Yes": "tk-yes"},
        )
        clob = MagicMock()
        result = await strategy._evaluate_market(
            market,
            mock_ensemble,
            SimpleNamespace(name="London"),
            "r1",
            clob,
        )
        assert result is False

    @pytest.mark.asyncio
    async def test_no_yes_token_returns_false(
        self,
        strategy: WeatherStrategy,
        mock_ensemble: SimpleNamespace,
        _shared_expiration: datetime,
    ) -> None:
        market = SimpleNamespace(
            condition_id="c1",
            bucket_temp=21.0,
            token_ids={},
            expiration_date=_shared_expiration,
        )
        clob = MagicMock()

        from weather_forecast.engine.ensemble import EnsembleResult

        ensemble_result = EnsembleResult(
            mean=21.0,
            std=0.5,
            model_count=2,
            model_names=["ecmwf", "gfs"],
            confidence="high",
        )

        with (
            patch(
                "weather_forecast.strategies.weather_strategy.compute_ensemble",
                return_value=ensemble_result,
            ),
            patch("weather_forecast.strategies.weather_strategy.fit_normal"),
            patch(
                "weather_forecast.strategies.weather_strategy.map_to_buckets",
                return_value=SimpleNamespace(probabilities={"21.0–22.0°C": 0.7}),
            ),
        ):
            result = await strategy._evaluate_market(
                market,
                mock_ensemble,
                SimpleNamespace(name="London"),
                "r1",
                clob,
            )
        assert result is False

    @pytest.mark.asyncio
    async def test_clob_failure_returns_false(
        self,
        strategy: WeatherStrategy,
        mock_ensemble: SimpleNamespace,
        mock_market: SimpleNamespace,
    ) -> None:
        clob = MagicMock()
        clob.get_midpoint_price.side_effect = RuntimeError("CLOB down")

        from weather_forecast.engine.ensemble import EnsembleResult

        ensemble_result = EnsembleResult(
            mean=21.0,
            std=0.5,
            model_count=2,
            model_names=["ecmwf", "gfs"],
            confidence="high",
        )

        with (
            patch(
                "weather_forecast.strategies.weather_strategy.compute_ensemble",
                return_value=ensemble_result,
            ),
            patch("weather_forecast.strategies.weather_strategy.fit_normal"),
            patch(
                "weather_forecast.strategies.weather_strategy.map_to_buckets",
                return_value=SimpleNamespace(probabilities={"21.0–22.0°C": 0.7}),
            ),
        ):
            result = await strategy._evaluate_market(
                mock_market,
                mock_ensemble,
                SimpleNamespace(name="London"),
                "r1",
                clob,
            )
        assert result is False

    @pytest.mark.asyncio
    async def test_no_edge_returns_false(
        self,
        strategy: WeatherStrategy,
        mock_ensemble: SimpleNamespace,
        _shared_expiration: datetime,
    ) -> None:
        market = SimpleNamespace(
            condition_id="c1",
            bucket_temp=21.0,
            token_ids={"Yes": "tk-yes"},
            question="?",
            expiration_date=_shared_expiration,
        )
        clob = MagicMock()
        clob.get_midpoint_price.return_value = 0.50

        from weather_forecast.engine.ensemble import EnsembleResult

        ensemble_result = EnsembleResult(
            mean=21.0,
            std=0.5,
            model_count=2,
            model_names=["ecmwf", "gfs"],
            confidence="high",
        )

        with (
            patch(
                "weather_forecast.strategies.weather_strategy.compute_ensemble",
                return_value=ensemble_result,
            ),
            patch("weather_forecast.strategies.weather_strategy.fit_normal"),
            patch(
                "weather_forecast.strategies.weather_strategy.map_to_buckets",
                return_value=SimpleNamespace(probabilities={"21.0–22.0°C": 0.50}),
            ),
            patch("weather_forecast.strategies.weather_strategy.detect_edge", return_value=None),
        ):
            result = await strategy._evaluate_market(
                market,
                mock_ensemble,
                SimpleNamespace(name="London"),
                "r1",
                clob,
            )
        assert result is False

    @pytest.mark.asyncio
    async def test_low_confidence_skipped(
        self,
        strategy: WeatherStrategy,
        mock_ensemble: SimpleNamespace,
        mock_market: SimpleNamespace,
    ) -> None:
        clob = MagicMock()

        from weather_forecast.engine.ensemble import EnsembleResult

        ensemble_result = EnsembleResult(
            mean=21.0,
            std=3.0,
            model_count=2,
            model_names=["ecmwf", "gfs"],
            confidence="low",
        )

        with patch(
            "weather_forecast.strategies.weather_strategy.compute_ensemble",
            return_value=ensemble_result,
        ):
            result = await strategy._evaluate_market(
                mock_market,
                mock_ensemble,
                SimpleNamespace(name="London"),
                "r1",
                clob,
            )
        assert result is False

    @pytest.mark.asyncio
    async def test_emits_signal_with_kelly_fraction(
        self,
        strategy: WeatherStrategy,
        mock_ensemble: SimpleNamespace,
        mock_market: SimpleNamespace,
    ) -> None:
        clob = MagicMock()
        clob.get_midpoint_price.return_value = 0.20

        from weather_forecast.engine.edge import SignalDirection
        from weather_forecast.engine.ensemble import EnsembleResult

        ensemble_result = EnsembleResult(
            mean=21.0,
            std=0.5,
            model_count=2,
            model_names=["ecmwf", "gfs"],
            confidence="high",
        )

        bus = MagicMock()
        with (
            patch(
                "weather_forecast.strategies.weather_strategy.compute_ensemble",
                return_value=ensemble_result,
            ),
            patch("weather_forecast.strategies.weather_strategy.fit_normal"),
            patch(
                "weather_forecast.strategies.weather_strategy.map_to_buckets",
                return_value=SimpleNamespace(probabilities={"21.0–22.0°C": 0.70}),
            ),
            patch(
                "weather_forecast.strategies.weather_strategy.detect_edge",
                return_value=SignalDirection.BUY_YES,
            ),
            patch(
                "weather_forecast.strategies.weather_strategy.compute_kelly_fraction",
                return_value=0.10,
            ),
            patch("weather_forecast.strategies.weather_strategy.get_bus", return_value=bus),
        ):
            result = await strategy._evaluate_market(
                mock_market,
                mock_ensemble,
                SimpleNamespace(name="London"),
                "r1",
                clob,
            )
        assert result is True
        bus.emit.assert_called_once()
        args = bus.emit.call_args[0]
        assert args[0] == "position_open_request"
        payload = args[1]
        assert payload["run_id"] == "r1"
        legs = payload["legs"]
        assert len(legs) == 1
        leg = legs[0]
        assert leg["side"] == "BUY_YES"
        assert leg["ratio"] == 0.10
        assert leg["price"] == pytest.approx(0.21)
        assert leg["forecast_prob"] == pytest.approx(0.70)
        assert leg["market_price"] == pytest.approx(0.20)

    @pytest.mark.asyncio
    async def test_emits_buy_no_signal(
        self,
        strategy: WeatherStrategy,
        mock_ensemble: SimpleNamespace,
        mock_market: SimpleNamespace,
    ) -> None:
        clob = MagicMock()
        clob.get_midpoint_price.return_value = 0.80

        from weather_forecast.engine.edge import SignalDirection
        from weather_forecast.engine.ensemble import EnsembleResult

        ensemble_result = EnsembleResult(
            mean=21.0,
            std=0.5,
            model_count=2,
            model_names=["ecmwf", "gfs"],
            confidence="high",
        )

        bus = MagicMock()
        with (
            patch(
                "weather_forecast.strategies.weather_strategy.compute_ensemble",
                return_value=ensemble_result,
            ),
            patch("weather_forecast.strategies.weather_strategy.fit_normal"),
            patch(
                "weather_forecast.strategies.weather_strategy.map_to_buckets",
                return_value=SimpleNamespace(probabilities={"21.0–22.0°C": 0.20}),
            ),
            patch(
                "weather_forecast.strategies.weather_strategy.detect_edge",
                return_value=SignalDirection.BUY_NO,
            ),
            patch(
                "weather_forecast.strategies.weather_strategy.compute_kelly_fraction",
                return_value=0.15,
            ),
            patch("weather_forecast.strategies.weather_strategy.get_bus", return_value=bus),
        ):
            result = await strategy._evaluate_market(
                mock_market,
                mock_ensemble,
                SimpleNamespace(name="London"),
                "r1",
                clob,
            )
        assert result is True
        payload = bus.emit.call_args[0][1]
        legs = payload["legs"]
        assert len(legs) == 1
        leg = legs[0]
        assert leg["side"] == "BUY_NO"
        # BUY_NO trades the NO token; target price = NO mid + 0.01.
        assert leg["price"] == pytest.approx(0.81)
        assert leg["ratio"] == 0.15

    @pytest.mark.asyncio
    async def test_zero_kelly_does_not_emit(
        self,
        strategy: WeatherStrategy,
        mock_ensemble: SimpleNamespace,
        mock_market: SimpleNamespace,
    ) -> None:
        clob = MagicMock()
        clob.get_midpoint_price.return_value = 0.50

        from weather_forecast.engine.edge import SignalDirection
        from weather_forecast.engine.ensemble import EnsembleResult

        ensemble_result = EnsembleResult(
            mean=21.0,
            std=0.5,
            model_count=2,
            model_names=["ecmwf", "gfs"],
            confidence="high",
        )

        bus = MagicMock()
        with (
            patch(
                "weather_forecast.strategies.weather_strategy.compute_ensemble",
                return_value=ensemble_result,
            ),
            patch("weather_forecast.strategies.weather_strategy.fit_normal"),
            patch(
                "weather_forecast.strategies.weather_strategy.map_to_buckets",
                return_value=SimpleNamespace(probabilities={"21.0–22.0°C": 0.50}),
            ),
            patch(
                "weather_forecast.strategies.weather_strategy.detect_edge",
                return_value=SignalDirection.BUY_YES,
            ),
            patch(
                "weather_forecast.strategies.weather_strategy.compute_kelly_fraction",
                return_value=0.0,
            ),
            patch("weather_forecast.strategies.weather_strategy.get_bus", return_value=bus),
        ):
            result = await strategy._evaluate_market(
                mock_market,
                mock_ensemble,
                SimpleNamespace(name="London"),
                "r1",
                clob,
            )
        assert result is False
        bus.emit.assert_not_called()
