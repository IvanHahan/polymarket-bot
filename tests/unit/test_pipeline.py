"""Unit tests for the pipeline orchestrator."""

from __future__ import annotations

import os
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

os.environ["_WEATHER_BOT_SKIP_IMPORT_VALIDATION"] = "1"

import pytest

from weather_forecast.pipeline import (
    PipelineContext,
    PipelineResult,
    run_city_pipeline,
    run_pipeline,
)

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def mock_settings(monkeypatch):
    """Return mock settings and patch get_settings."""
    settings = SimpleNamespace(
        trading=SimpleNamespace(
            min_edge=0.08,
            kelly_fraction=0.25,
            max_position_size=5.0,
            max_daily_exposure=50.0,
            min_liquidity=500.0,
        ),
        models=SimpleNamespace(weights={}),
        schedule=SimpleNamespace(model_update_hours=[0, 6, 12, 18], pipeline_delay_minutes=15),
        dry_run=True,
        polymarket_private_key="0x" + "ab" * 32,
        polygon_rpc_url="https://polygon-rpc.com",
        orders=SimpleNamespace(default_type="GTC", types_allowed=["GTC", "GTD", "FOK", "IOC"]),
        database_url="sqlite:///:memory:",
    )
    monkeypatch.setenv("_WEATHER_BOT_SKIP_IMPORT_VALIDATION", "1")
    monkeypatch.setattr(
        "weather_forecast.pipeline.get_settings",
        lambda: settings,
    )
    monkeypatch.setattr(
        "weather_forecast.config.get_settings",
        lambda: settings,
    )
    return settings


@pytest.fixture
def mock_city_config():
    """Return a mock city configuration."""
    return SimpleNamespace(
        name="London",
        lat=51.5074,
        lon=-0.1278,
        active=True,
        station=SimpleNamespace(icao="EGLL", name="Heathrow", id="037720099999"),
    )


@pytest.fixture
def mock_ensemble():
    """Return a minimal EnsembleForecast."""
    from weather_forecast.models.forecast import EnsembleForecast, Forecast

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
        },
    )


@pytest.fixture
def mock_market():
    """Return a mock Market."""
    from datetime import UTC, datetime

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


# ---------------------------------------------------------------------------
# PipelineResult
# ---------------------------------------------------------------------------


class TestPipelineResult:
    """Tests for PipelineResult dataclass."""

    def test_defaults(self):
        """Default values are sensible."""
        result = PipelineResult(city="London", run_id="run-1")

        assert result.success is True
        assert result.error == ""
        assert result.trades_placed == 0
        assert result.signals_found == 0


# ---------------------------------------------------------------------------
# run_city_pipeline
# ---------------------------------------------------------------------------


class TestRunCityPipeline:
    """Tests for run_city_pipeline."""

    @pytest.mark.asyncio
    async def test_pipeline_success_path(
        self, mock_settings, mock_city_config, mock_ensemble, mock_market, monkeypatch
    ):
        """Full city pipeline with mocked fetchers and trader."""
        monkeypatch.setenv("_WEATHER_BOT_SKIP_IMPORT_VALIDATION", "1")

        # Mock forecast fetch
        monkeypatch.setattr(
            "weather_forecast.pipeline.fetch_ensemble",
            AsyncMock(return_value=mock_ensemble),
        )
        # Mock no bias factors
        monkeypatch.setattr(
            "weather_forecast.pipeline.load_bias_factors_for_city",
            lambda city: {},
        )
        # Mock DB queries
        monkeypatch.setattr(
            "weather_forecast.pipeline.queries.insert_forecast",
            lambda f: None,
        )
        monkeypatch.setattr(
            "weather_forecast.pipeline.queries.insert_trade",
            lambda t: None,
        )

        clob_mock = MagicMock()
        clob_mock.get_midpoint_price = lambda token_id: 0.20
        clob_mock.place_limit_order = lambda **kwargs: SimpleNamespace(
            status="dry_run",
            order_id="",
            filled_amount=0.0,
            price=kwargs.get("price", 0),
            size=kwargs.get("size", 0),
        )

        gamma_mock = MagicMock()
        gamma_mock.fetch_weather_markets.return_value = SimpleNamespace(
            filter_by_city=lambda c: SimpleNamespace(
                filter_by_liquidity=lambda m: SimpleNamespace(
                    __iter__=lambda s: iter([mock_market]),
                    __len__=lambda s: 1,
                ),
            ),
        )

        from weather_forecast.trader.sizing import DailyExposureTracker

        ctx = PipelineContext(
            run_id="run-test",
            settings=mock_settings,
            http_client=MagicMock(),
            clob_wrapper=clob_mock,
            gamma_client=gamma_mock,
            exposure_tracker=DailyExposureTracker(max_daily_exposure=50.0),
        )

        result = await run_city_pipeline("london", mock_city_config, ctx)

        assert result.city == "London"
        assert result.success is True

    @pytest.mark.asyncio
    async def test_pipeline_fetch_failure(self, mock_settings, mock_city_config, monkeypatch):
        """Forecast fetch failure returns error result."""
        monkeypatch.setenv("_WEATHER_BOT_SKIP_IMPORT_VALIDATION", "1")
        monkeypatch.setattr(
            "weather_forecast.pipeline.fetch_ensemble",
            AsyncMock(side_effect=Exception("API down")),
        )

        from weather_forecast.trader.sizing import DailyExposureTracker

        ctx = PipelineContext(
            run_id="run-test",
            settings=mock_settings,
            http_client=MagicMock(),
            clob_wrapper=MagicMock(),
            gamma_client=MagicMock(),
            exposure_tracker=DailyExposureTracker(max_daily_exposure=50.0),
        )

        result = await run_city_pipeline("london", mock_city_config, ctx)

        assert result.success is False
        assert "Forecast" in result.error

    @pytest.mark.asyncio
    async def test_pipeline_no_markets(
        self, mock_settings, mock_city_config, mock_ensemble, monkeypatch
    ):
        """No markets found → success with zero trades."""
        monkeypatch.setenv("_WEATHER_BOT_SKIP_IMPORT_VALIDATION", "1")
        monkeypatch.setattr(
            "weather_forecast.pipeline.fetch_ensemble",
            AsyncMock(return_value=mock_ensemble),
        )
        monkeypatch.setattr(
            "weather_forecast.pipeline.load_bias_factors_for_city",
            lambda city: {},
        )
        monkeypatch.setattr(
            "weather_forecast.pipeline.queries.insert_forecast",
            lambda f: None,
        )

        gamma_mock = MagicMock()
        gamma_mock.fetch_weather_markets.return_value = SimpleNamespace(
            filter_by_city=lambda c: SimpleNamespace(
                filter_by_liquidity=lambda m: SimpleNamespace(
                    __iter__=lambda s: iter([]),
                    __len__=lambda s: 0,
                ),
            ),
        )

        from weather_forecast.trader.sizing import DailyExposureTracker

        ctx = PipelineContext(
            run_id="run-test",
            settings=mock_settings,
            http_client=MagicMock(),
            clob_wrapper=MagicMock(),
            gamma_client=gamma_mock,
            exposure_tracker=DailyExposureTracker(max_daily_exposure=50.0),
        )

        result = await run_city_pipeline("london", mock_city_config, ctx)

        assert result.success is True
        assert result.trades_placed == 0
        assert result.signals_found == 0


# ---------------------------------------------------------------------------
# Regression: pipeline must call GammaClient's REAL method (T-038)
# ---------------------------------------------------------------------------


class TestGammaMethodContract:
    """Pin the contract between pipeline.py and GammaClient.

    T-038 root cause: pipeline.py called ``get_weather_markets()`` (non-existent)
    while ``GammaClient`` implements ``fetch_weather_markets()``. The unit tests
    missed it because ``MagicMock`` auto-creates any attribute, so the wrong call
    returned an auto-mock instead of raising. These checks guard the name
    directly so the drift cannot recur silently.
    """

    def test_gamma_client_exposes_fetch_not_get(self) -> None:
        import inspect

        import weather_forecast.pipeline as pipeline_mod
        from weather_forecast.fetcher.gamma import GammaClient

        assert hasattr(GammaClient, "fetch_weather_markets")
        assert not hasattr(GammaClient, "get_weather_markets")

        src = inspect.getsource(pipeline_mod)
        assert "fetch_weather_markets" in src
        assert "get_weather_markets" not in src


# ---------------------------------------------------------------------------
# run_pipeline
# ---------------------------------------------------------------------------


class TestRunPipeline:
    """Tests for run_pipeline."""

    @pytest.mark.asyncio
    async def test_run_pipeline_no_cities(self, monkeypatch):
        """No active cities returns empty results."""
        monkeypatch.setenv("_WEATHER_BOT_SKIP_IMPORT_VALIDATION", "1")
        settings = SimpleNamespace(
            trading=SimpleNamespace(
                min_edge=0.08,
                kelly_fraction=0.25,
                max_position_size=5.0,
                max_daily_exposure=50.0,
                min_liquidity=500.0,
            ),
            models=SimpleNamespace(weights={}),
            schedule=SimpleNamespace(model_update_hours=[0, 6, 12, 18], pipeline_delay_minutes=15),
            dry_run=True,
            polymarket_private_key="0x" + "ab" * 32,
            polygon_rpc_url="https://polygon-rpc.com",
            orders=SimpleNamespace(default_type="GTC", types_allowed=["GTC", "GTD", "FOK", "IOC"]),
            database_url="sqlite:///:memory:",
        )
        monkeypatch.setattr(
            "weather_forecast.pipeline.get_settings",
            lambda: settings,
        )
        monkeypatch.setattr(
            "weather_forecast.config.get_settings",
            lambda: settings,
        )
        monkeypatch.setattr(
            "weather_forecast.config.get_cities",
            lambda: {},
        )
        monkeypatch.setattr(
            "weather_forecast.pipeline.queries.insert_run",
            lambda r: None,
        )
        monkeypatch.setattr(
            "weather_forecast.pipeline.queries.update_run_status",
            lambda run_id, status, error=None: None,
        )

        results = await run_pipeline()
        assert results == []

    @pytest.mark.asyncio
    async def test_run_pipeline_with_cities(self, monkeypatch):
        """Pipeline processes all active cities."""
        monkeypatch.setenv("_WEATHER_BOT_SKIP_IMPORT_VALIDATION", "1")

        settings = SimpleNamespace(
            trading=SimpleNamespace(
                min_edge=0.08,
                kelly_fraction=0.25,
                max_position_size=5.0,
                max_daily_exposure=50.0,
                min_liquidity=500.0,
            ),
            models=SimpleNamespace(weights={}),
            schedule=SimpleNamespace(model_update_hours=[0, 6, 12, 18], pipeline_delay_minutes=15),
            dry_run=True,
            polymarket_private_key="0x" + "ab" * 32,
            polygon_rpc_url="https://polygon-rpc.com",
            orders=SimpleNamespace(default_type="GTC", types_allowed=["GTC", "GTD", "FOK", "IOC"]),
            database_url="sqlite:///:memory:",
        )
        monkeypatch.setattr(
            "weather_forecast.pipeline.get_settings",
            lambda: settings,
        )
        monkeypatch.setattr(
            "weather_forecast.config.get_settings",
            lambda: settings,
        )

        cities = {
            "london": SimpleNamespace(
                name="London",
                lat=51.5,
                lon=-0.1,
                active=True,
                station=SimpleNamespace(icao="EGLL", name="Heathrow", id="TEST"),
            ),
            "paris": SimpleNamespace(
                name="Paris",
                lat=48.8,
                lon=2.3,
                active=True,
                station=SimpleNamespace(icao="LFPG", name="CDG", id="TEST2"),
            ),
        }
        monkeypatch.setattr(
            "weather_forecast.config.get_cities",
            lambda: cities,
        )
        monkeypatch.setattr(
            "weather_forecast.pipeline.queries.insert_run",
            lambda r: None,
        )
        monkeypatch.setattr(
            "weather_forecast.pipeline.queries.update_run_status",
            lambda run_id, status, error=None: None,
        )

        # Mock the city pipeline to avoid real API calls
        async def mock_city_pipeline(city_key, city_cfg, ctx):
            return PipelineResult(city=city_cfg.name, run_id=ctx.run_id)

        monkeypatch.setattr(
            "weather_forecast.pipeline.run_city_pipeline",
            mock_city_pipeline,
        )

        results = await run_pipeline()

        assert len(results) == 2
        city_names = {r.city for r in results}
        assert city_names == {"London", "Paris"}
        assert all(r.success for r in results)

    @pytest.mark.asyncio
    async def test_run_pipeline_partial_failure(self, monkeypatch):
        """One city failing does not abort others."""
        monkeypatch.setenv("_WEATHER_BOT_SKIP_IMPORT_VALIDATION", "1")

        settings = SimpleNamespace(
            trading=SimpleNamespace(
                min_edge=0.08,
                kelly_fraction=0.25,
                max_position_size=5.0,
                max_daily_exposure=50.0,
                min_liquidity=500.0,
            ),
            models=SimpleNamespace(weights={}),
            schedule=SimpleNamespace(model_update_hours=[0, 6, 12, 18], pipeline_delay_minutes=15),
            dry_run=True,
            polymarket_private_key="0x" + "ab" * 32,
            polygon_rpc_url="https://polygon-rpc.com",
            orders=SimpleNamespace(default_type="GTC", types_allowed=["GTC", "GTD", "FOK", "IOC"]),
            database_url="sqlite:///:memory:",
        )
        monkeypatch.setattr(
            "weather_forecast.pipeline.get_settings",
            lambda: settings,
        )
        monkeypatch.setattr(
            "weather_forecast.config.get_settings",
            lambda: settings,
        )

        cities = {
            "london": SimpleNamespace(
                name="London",
                lat=51.5,
                lon=-0.1,
                active=True,
                station=SimpleNamespace(icao="EGLL", name="Heathrow", id="TEST"),
            ),
            "paris": SimpleNamespace(
                name="Paris",
                lat=48.8,
                lon=2.3,
                active=True,
                station=SimpleNamespace(icao="LFPG", name="CDG", id="TEST2"),
            ),
        }
        monkeypatch.setattr(
            "weather_forecast.config.get_cities",
            lambda: cities,
        )
        monkeypatch.setattr(
            "weather_forecast.pipeline.queries.insert_run",
            lambda r: None,
        )
        monkeypatch.setattr(
            "weather_forecast.pipeline.queries.update_run_status",
            lambda run_id, status, error=None: None,
        )

        async def mock_city_pipeline(city_key, city_cfg, ctx):
            if city_cfg.name == "London":
                raise RuntimeError("London failed")
            return PipelineResult(city=city_cfg.name, run_id=ctx.run_id)

        monkeypatch.setattr(
            "weather_forecast.pipeline.run_city_pipeline",
            mock_city_pipeline,
        )

        results = await run_pipeline()

        assert len(results) == 2
        london = next(r for r in results if r.city == "London")
        paris = next(r for r in results if r.city == "Paris")
        assert london.success is False
        assert paris.success is True

    @pytest.mark.asyncio
    async def test_run_pipeline_run_id_propagation(self, monkeypatch):
        """run_id is generated and propagated to all results."""
        monkeypatch.setenv("_WEATHER_BOT_SKIP_IMPORT_VALIDATION", "1")

        settings = SimpleNamespace(
            trading=SimpleNamespace(
                min_edge=0.08,
                kelly_fraction=0.25,
                max_position_size=5.0,
                max_daily_exposure=50.0,
                min_liquidity=500.0,
            ),
            models=SimpleNamespace(weights={}),
            schedule=SimpleNamespace(model_update_hours=[0, 6, 12, 18], pipeline_delay_minutes=15),
            dry_run=True,
            polymarket_private_key="0x" + "ab" * 32,
            polygon_rpc_url="https://polygon-rpc.com",
            orders=SimpleNamespace(default_type="GTC", types_allowed=["GTC", "GTD", "FOK", "IOC"]),
            database_url="sqlite:///:memory:",
        )
        monkeypatch.setattr(
            "weather_forecast.pipeline.get_settings",
            lambda: settings,
        )
        monkeypatch.setattr(
            "weather_forecast.config.get_settings",
            lambda: settings,
        )

        cities = {
            "london": SimpleNamespace(
                name="London",
                lat=51.5,
                lon=-0.1,
                active=True,
                station=SimpleNamespace(icao="EGLL", name="Heathrow", id="TEST"),
            ),
        }
        monkeypatch.setattr(
            "weather_forecast.config.get_cities",
            lambda: cities,
        )
        monkeypatch.setattr(
            "weather_forecast.pipeline.queries.insert_run",
            lambda r: None,
        )
        monkeypatch.setattr(
            "weather_forecast.pipeline.queries.update_run_status",
            lambda run_id, status, error=None: None,
        )
        monkeypatch.setattr(
            "weather_forecast.pipeline.run_city_pipeline",
            lambda ck, cc, ctx: PipelineResult(city=cc.name, run_id=ctx.run_id),
        )

        results = await run_pipeline()

        assert len(results) == 1
        assert len(results[0].run_id) == 36  # UUID v4 length
