"""Unit tests for the WeatherStrategy.

Tests the Job interface (execute, run_cities) and the internal
per-market evaluation logic. External dependencies (HTTP, CLOB, Gamma,
DB) are mocked.
"""

from __future__ import annotations

import os
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

os.environ["_WEATHER_BOT_SKIP_IMPORT_VALIDATION"] = "1"

import pytest

from weather_forecast.city_registry import CityRecord, CityRegistry, StationRecord
from weather_forecast.fetcher.open_meteo import OpenMeteoClient
from weather_forecast.jobs.job import JobContext, JobScheduleConfig
from weather_forecast.models.market import TempMetric
from weather_forecast.strategies.weather_strategy import (
    CityResult,
    WeatherStrategy,
    WeatherStrategyConfig,
)
from weather_forecast.trader.clob import ClobClientConfig

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


def _london_record(**overrides: object) -> CityRecord:
    return CityRecord(
        name=str(overrides.get("name", "London")),
        lat=float(overrides.get("lat", 51.5074)),
        lon=float(overrides.get("lon", -0.1278)),
        station=StationRecord(icao="EGLL", name="London Heathrow", id="037720099999"),
        active=bool(overrides.get("active", True)),
    )


def _paris_record(**overrides: object) -> CityRecord:
    return CityRecord(
        name=str(overrides.get("name", "Paris")),
        lat=float(overrides.get("lat", 48.8566)),
        lon=float(overrides.get("lon", 2.3522)),
        station=StationRecord(icao="LFPG", name="CDG", id="07157099999"),
        active=bool(overrides.get("active", True)),
    )


def _london_only_registry(**overrides: object) -> CityRegistry:
    return CityRegistry({"london": _london_record(**overrides)})


def _two_city_registry() -> CityRegistry:
    return CityRegistry({"london": _london_record(), "paris": _paris_record()})


def _default_strategy_config() -> WeatherStrategyConfig:
    return WeatherStrategyConfig(
        min_edge=0.08,
        kelly_fraction=0.25,
        min_liquidity=500.0,
        model_weights={"ecmwf": 0.5, "gfs": 0.5},
        ensemble_min_std=1.0,
        ensemble_max_std=2.0,
        require_bias=False,
        clob=ClobClientConfig(dry_run=True),
    )


@pytest.fixture
def strategy_config() -> WeatherStrategyConfig:
    return _default_strategy_config()


@pytest.fixture
def open_meteo_client() -> OpenMeteoClient:
    """A fresh OpenMeteoClient per test (fresh in-memory cache)."""
    return OpenMeteoClient()


@pytest.fixture
def strategy(
    strategy_config: WeatherStrategyConfig, open_meteo_client: OpenMeteoClient
) -> WeatherStrategy:
    """Strategy instance with a default registry + config."""
    return WeatherStrategy(
        registry=_london_only_registry(),
        open_meteo=open_meteo_client,
        config=strategy_config,
    )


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
        expiration_date=datetime(2026, 6, 15, tzinfo=UTC),
    )


# ---------------------------------------------------------------------------
# WeatherStrategyConfig
# ---------------------------------------------------------------------------


class TestWeatherStrategyConfig:
    def test_defaults(self) -> None:
        cfg = WeatherStrategyConfig()
        assert cfg.min_edge == 0.08
        assert cfg.kelly_fraction == 0.25
        assert cfg.min_liquidity == 500.0
        assert cfg.model_weights == {}
        assert cfg.ensemble_min_std == 1.0
        assert cfg.min_side_price == 0.05
        assert cfg.taker_fee_rate == 0.05
        assert cfg.fixed_position_ratio == 1.0
        assert cfg.max_yes_price_for_no == 0.90
        assert cfg.exact_no_fade_top_k == 2
        assert cfg.forecast_days == 7
        assert cfg.allowed_sides == ["BUY_YES", "BUY_NO"]
        assert cfg.city_denylist == []
        assert cfg.ensemble_max_std == 2.0
        assert cfg.max_signals_per_run == 5
        assert cfg.require_bias is True
        assert cfg.clob.dry_run is True

    def test_allowed_sides_must_be_nonempty(self) -> None:
        from pydantic import ValidationError

        with pytest.raises(ValidationError):
            WeatherStrategyConfig(allowed_sides=[])

    def test_city_denylist_normalized(self) -> None:
        cfg = WeatherStrategyConfig(city_denylist=[" Munich ", "ANKARA", ""])
        assert cfg.city_denylist == ["munich", "ankara"]

    def test_clob_is_a_dedicated_config(self) -> None:
        cfg = WeatherStrategyConfig(clob=ClobClientConfig(dry_run=False))
        assert cfg.clob.dry_run is False

    def test_min_edge_bounds(self) -> None:
        with pytest.raises(Exception):
            WeatherStrategyConfig(min_edge=-0.1)
        with pytest.raises(Exception):
            WeatherStrategyConfig(min_edge=1.5)

    def test_kelly_fraction_bounds(self) -> None:
        with pytest.raises(Exception):
            WeatherStrategyConfig(kelly_fraction=-0.1)

    def test_min_liquidity_non_negative(self) -> None:
        with pytest.raises(Exception):
            WeatherStrategyConfig(min_liquidity=-1.0)

    def test_ensemble_min_std_positive(self) -> None:
        with pytest.raises(Exception):
            WeatherStrategyConfig(ensemble_min_std=0)

    def test_ensemble_max_std_positive(self) -> None:
        with pytest.raises(Exception):
            WeatherStrategyConfig(ensemble_max_std=0)


# ---------------------------------------------------------------------------
# Construction
# ---------------------------------------------------------------------------


class TestConstruction:
    def test_default_schedule(
        self,
        strategy_config: WeatherStrategyConfig,
        open_meteo_client: OpenMeteoClient,
    ) -> None:
        s = WeatherStrategy(
            registry=_london_only_registry(),
            open_meteo=open_meteo_client,
            config=strategy_config,
        )
        assert s.job_id == "weather_strategy"
        assert s.name == "Weather Strategy"
        expected = JobScheduleConfig(frequency_hours=1, delay_minutes=15).to_schedule()
        assert s.schedule.trigger_times == expected.trigger_times

    def test_custom_schedule(
        self,
        strategy_config: WeatherStrategyConfig,
        open_meteo_client: OpenMeteoClient,
    ) -> None:
        config = strategy_config.model_copy(
            update={
                "schedule": JobScheduleConfig(
                    frequency_hours=6,
                    delay_minutes=0,
                    start_hour=3,
                )
            }
        )
        s = WeatherStrategy(
            registry=_london_only_registry(),
            open_meteo=open_meteo_client,
            config=config,
        )
        assert s.schedule.trigger_times == [(3, 0), (9, 0), (15, 0), (21, 0)]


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
        self,
        strategy_config: WeatherStrategyConfig,
        open_meteo_client: OpenMeteoClient,
    ) -> None:
        reg = CityRegistry({"london": _london_record(active=False)})
        s = WeatherStrategy(registry=reg, open_meteo=open_meteo_client, config=strategy_config)
        result = await s.execute(JobContext())
        assert result.success is True
        assert result.data == {"cities": [], "total": 0, "signals": 0}

    @pytest.mark.asyncio
    async def test_cities_run(
        self,
        strategy: WeatherStrategy,
    ) -> None:
        async def fake_run_cities(city_keys: list[str] | None = None) -> list[CityResult]:
            return [CityResult(city="London", run_id="abc", signals_found=2)]

        with patch.object(strategy, "_run_cities", new=fake_run_cities):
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
# _run_cities (market-first)
# ---------------------------------------------------------------------------


class TestRunCities:
    @pytest.mark.asyncio
    async def test_no_active_cities(
        self,
        strategy_config: WeatherStrategyConfig,
        open_meteo_client: OpenMeteoClient,
    ) -> None:
        reg = CityRegistry({"london": _london_record(active=False)})
        s = WeatherStrategy(registry=reg, open_meteo=open_meteo_client, config=strategy_config)
        results = await s.run_cities()
        assert results == []

    @pytest.mark.asyncio
    async def test_market_failure_continues(
        self,
        strategy_config: WeatherStrategyConfig,
        open_meteo_client: OpenMeteoClient,
        mock_market: SimpleNamespace,
    ) -> None:
        from weather_forecast.models.market import Market, MarketList

        paris_market = Market(
            condition_id="cond-paris",
            question="Will Paris temperature be 25°C?",
            city="Paris",
            bucket_temp=25.0,
            token_ids={"Yes": "tk-yes-p", "No": "tk-no-p"},
            outcome_prices={"Yes": 0.20, "No": 0.80},
            liquidity=1000.0,
            expiration_date=mock_market.expiration_date,
        )
        markets = MarketList(markets=[mock_market, paris_market])

        s = WeatherStrategy(
            registry=_two_city_registry(),
            open_meteo=open_meteo_client,
            config=strategy_config,
        )

        async def boom_on_london(*args: object, **kwargs: object) -> None:
            market = args[0]
            if getattr(market, "city", None) == "London":
                raise RuntimeError("boom")

        with (
            patch.object(
                s,
                "_score_market",
                side_effect=boom_on_london,
            ),
            patch(
                "weather_forecast.strategies.weather_strategy.GammaClient.fetch_weather_markets_async",
                new=AsyncMock(return_value=markets),
            ),
        ):
            results = await s.run_cities()

        assert results == []


class TestMarketFirstPipeline:
    @pytest.mark.asyncio
    async def test_fetch_markets_once_and_set_known_cities(
        self,
        strategy_config: WeatherStrategyConfig,
        open_meteo_client: OpenMeteoClient,
        mock_market: SimpleNamespace,
    ) -> None:
        from weather_forecast.models.market import MarketList

        s = WeatherStrategy(
            registry=_london_only_registry(),
            open_meteo=open_meteo_client,
            config=strategy_config,
        )
        markets = MarketList(markets=[mock_market])
        fetch_mock = AsyncMock(return_value=markets)
        score_mock = AsyncMock(return_value=None)

        with (
            patch(
                "weather_forecast.strategies.weather_strategy.GammaClient.set_known_cities",
            ) as set_cities_mock,
            patch(
                "weather_forecast.strategies.weather_strategy.GammaClient.fetch_weather_markets_async",
                new=fetch_mock,
            ),
            patch.object(s, "_score_market", new=score_mock),
        ):
            await s.run_cities()

        fetch_mock.assert_awaited_once_with(limit=500)
        set_cities_mock.assert_called_once_with({"london"})
        score_mock.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_forecast_cache_hit(
        self,
        strategy_config: WeatherStrategyConfig,
        open_meteo_client: OpenMeteoClient,
        mock_ensemble: SimpleNamespace,
        mock_market: SimpleNamespace,
    ) -> None:
        from weather_forecast.models.market import Market, MarketList

        second_market = Market(
            condition_id="cond-456",
            question="Will London temperature be 22°C?",
            city="London",
            bucket_temp=22.0,
            token_ids={"Yes": "tk-yes-2", "No": "tk-no-2"},
            outcome_prices={"Yes": 0.30, "No": 0.70},
            liquidity=1000.0,
            expiration_date=mock_market.expiration_date,
        )
        s = WeatherStrategy(
            registry=_london_only_registry(),
            open_meteo=open_meteo_client,
            config=strategy_config,
        )
        fetch_forecast = AsyncMock(return_value=mock_ensemble)

        with (
            patch(
                "weather_forecast.strategies.weather_strategy.GammaClient.fetch_weather_markets_async",
                new=AsyncMock(return_value=MarketList(markets=[mock_market, second_market])),
            ),
            patch.object(s, "_fetch_and_correct", new=fetch_forecast),
            patch.object(s, "_evaluate_market", new=AsyncMock(return_value=False)),
        ):
            await s.run_cities()

        fetch_forecast.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_forecast_cache_keyed_by_metric(
        self,
        strategy_config: WeatherStrategyConfig,
        open_meteo_client: OpenMeteoClient,
        mock_ensemble: SimpleNamespace,
    ) -> None:
        """HIGH and LOW markets for the same city must not share a forecast cache entry."""
        from weather_forecast.models.market import Market, MarketList, TempMetric

        high_market = Market(
            condition_id="cond-high",
            question="Will the highest temperature in London be 22°C?",
            city="London",
            bucket_temp=22.0,
            metric=TempMetric.HIGH,
            token_ids={"Yes": "tk-yes", "No": "tk-no"},
            outcome_prices={"Yes": 0.30, "No": 0.70},
            liquidity=1000.0,
            expiration_date=datetime(2026, 6, 15, tzinfo=UTC),
        )
        low_market = Market(
            condition_id="cond-low",
            question="Will the lowest temperature in London be 12°C?",
            city="London",
            bucket_temp=12.0,
            metric=TempMetric.LOW,
            token_ids={"Yes": "tk-yes-2", "No": "tk-no-2"},
            outcome_prices={"Yes": 0.30, "No": 0.70},
            liquidity=1000.0,
            expiration_date=datetime(2026, 6, 15, tzinfo=UTC),
        )
        s = WeatherStrategy(
            registry=_london_only_registry(),
            open_meteo=open_meteo_client,
            config=strategy_config,
        )
        fetch_forecast = AsyncMock(return_value=mock_ensemble)

        with (
            patch(
                "weather_forecast.strategies.weather_strategy.GammaClient.fetch_weather_markets_async",
                new=AsyncMock(return_value=MarketList(markets=[high_market, low_market])),
            ),
            patch.object(s, "_fetch_and_correct", new=fetch_forecast),
            patch.object(s, "_build_scored_opportunity", new=AsyncMock(return_value=None)),
        ):
            await s.run_cities()

        assert fetch_forecast.await_count == 2
        metrics = {call.kwargs.get("metric") for call in fetch_forecast.await_args_list}
        assert metrics == {TempMetric.HIGH, TempMetric.LOW}

    @pytest.mark.asyncio
    async def test_unknown_city_skipped(
        self,
        strategy_config: WeatherStrategyConfig,
        open_meteo_client: OpenMeteoClient,
    ) -> None:
        from weather_forecast.models.market import Market, MarketList

        chicago_market = Market(
            condition_id="cond-chi",
            question="Will Chicago temperature be 30°C?",
            city="Chicago",
            bucket_temp=30.0,
            token_ids={"Yes": "tk-yes", "No": "tk-no"},
            outcome_prices={"Yes": 0.20, "No": 0.80},
            liquidity=1000.0,
            expiration_date=datetime(2026, 6, 15, tzinfo=UTC),
        )
        s = WeatherStrategy(
            registry=_london_only_registry(),
            open_meteo=open_meteo_client,
            config=strategy_config,
        )
        get_forecast_mock = AsyncMock()

        with (
            patch(
                "weather_forecast.strategies.weather_strategy.GammaClient.fetch_weather_markets_async",
                new=AsyncMock(return_value=MarketList(markets=[chicago_market])),
            ),
            patch.object(s, "_get_forecast", new=get_forecast_mock),
        ):
            results = await s.run_cities()

        get_forecast_mock.assert_not_awaited()
        assert results == []

    @pytest.mark.asyncio
    async def test_inactive_city_skipped(
        self,
        strategy_config: WeatherStrategyConfig,
        open_meteo_client: OpenMeteoClient,
        mock_market: SimpleNamespace,
    ) -> None:
        from weather_forecast.models.market import Market, MarketList

        paris_market = Market(
            condition_id="cond-paris",
            question="Will Paris temperature be 25°C?",
            city="Paris",
            bucket_temp=25.0,
            token_ids={"Yes": "tk-yes", "No": "tk-no"},
            outcome_prices={"Yes": 0.20, "No": 0.80},
            liquidity=1000.0,
            expiration_date=mock_market.expiration_date,
        )
        reg = CityRegistry(
            {
                "london": _london_record(),
                "paris": _paris_record(active=False),
            }
        )
        s = WeatherStrategy(registry=reg, open_meteo=open_meteo_client, config=strategy_config)
        get_forecast_mock = AsyncMock(return_value=MagicMock())

        with (
            patch(
                "weather_forecast.strategies.weather_strategy.GammaClient.fetch_weather_markets_async",
                new=AsyncMock(
                    return_value=MarketList(markets=[mock_market, paris_market]),
                ),
            ),
            patch.object(s, "_get_forecast", new=get_forecast_mock),
            patch.object(s, "_evaluate_market", new=AsyncMock(return_value=False)),
        ):
            results = await s.run_cities()

        get_forecast_mock.assert_awaited_once()
        assert len(results) == 1
        assert results[0].city == "London"

    @pytest.mark.asyncio
    async def test_process_market_unknown_city_logs_warning(
        self,
        strategy_config: WeatherStrategyConfig,
        open_meteo_client: OpenMeteoClient,
    ) -> None:
        from weather_forecast.models.market import Market

        market = Market(
            condition_id="cond-chi",
            question="Will Chicago temperature be 30°C?",
            city="Chicago",
            bucket_temp=30.0,
            token_ids={"Yes": "tk-yes", "No": "tk-no"},
            outcome_prices={"Yes": 0.20, "No": 0.80},
            liquidity=1000.0,
            expiration_date=datetime(2026, 6, 15, tzinfo=UTC),
        )
        s = WeatherStrategy(
            registry=_london_only_registry(),
            open_meteo=open_meteo_client,
            config=strategy_config,
        )

        with patch.object(
            s,
            "_get_forecast",
            new=AsyncMock(),
        ) as get_forecast_mock:
            result = await s._score_market(
                market,
                "run-1",
                AsyncMock(),
                MagicMock(),
                {"london"},
                {},
                {},
                set(),
            )

        get_forecast_mock.assert_not_awaited()
        assert result is None

    @pytest.mark.asyncio
    async def test_allowed_city_keys_respects_filter(
        self,
        strategy_config: WeatherStrategyConfig,
        open_meteo_client: OpenMeteoClient,
    ) -> None:
        reg = _two_city_registry()
        s = WeatherStrategy(registry=reg, open_meteo=open_meteo_client, config=strategy_config)
        assert s._allowed_city_keys(["london"]) == {"london"}
        assert s._allowed_city_keys(None) == {"london", "paris"}
        assert s._allowed_city_keys(["paris", "missing"]) == {"paris"}


class TestGlobalRanking:
    @pytest.mark.asyncio
    async def test_emits_only_top_ranked_when_capped(
        self,
        open_meteo_client: OpenMeteoClient,
        mock_market: SimpleNamespace,
    ) -> None:
        from weather_forecast.engine.edge import SignalDirection
        from weather_forecast.models.market import Market, MarketList
        from weather_forecast.strategies.opportunity_ranker import ScoredOpportunity

        second = Market(
            condition_id="cond-high",
            question="Will London temperature be 22°C?",
            city="London",
            bucket_temp=22.0,
            token_ids={"Yes": "tk-yes-2", "No": "tk-no-2"},
            outcome_prices={"Yes": 0.30, "No": 0.70},
            liquidity=1000.0,
            expiration_date=mock_market.expiration_date,
        )
        low = ScoredOpportunity(
            score=0.01,
            edge=0.10,
            kelly=0.10,
            liquidity=1000.0,
            city_key="london",
            city_name="London",
            market=mock_market,
            side="BUY_YES",
            token_id="tk-yes",
            target_price=0.21,
            side_prob=0.7,
            side_price=0.2,
            signal=SignalDirection.BUY_YES,
        )
        high = ScoredOpportunity(
            score=0.05,
            edge=0.20,
            kelly=0.25,
            liquidity=1000.0,
            city_key="london",
            city_name="London",
            market=second,
            side="BUY_YES",
            token_id="tk-yes-2",
            target_price=0.31,
            side_prob=0.8,
            side_price=0.3,
            signal=SignalDirection.BUY_YES,
        )

        config = WeatherStrategyConfig(
            max_signals_per_run=1,
            clob=ClobClientConfig(dry_run=True),
        )
        s = WeatherStrategy(
            registry=_london_only_registry(),
            open_meteo=open_meteo_client,
            config=config,
            portfolio_cap=5,
            count_open_positions=AsyncMock(return_value=0),
        )

        async def score_side_effect(market: Market, *args: object, **kwargs: object):
            return high if market.condition_id == "cond-high" else low

        bus = MagicMock()
        bus.publish = AsyncMock()

        with (
            patch(
                "weather_forecast.strategies.weather_strategy.GammaClient.fetch_weather_markets_async",
                new=AsyncMock(return_value=MarketList(markets=[mock_market, second])),
            ),
            patch.object(s, "_score_market", side_effect=score_side_effect),
            patch("weather_forecast.strategies.weather_strategy.get_bus", return_value=bus),
        ):
            results = await s.run_cities()

        bus.publish.assert_awaited_once()
        payload = bus.publish.call_args[0][1]
        assert payload["legs"][0]["condition_id"] == "cond-high"
        assert results[0].signals_found == 1

    @pytest.mark.asyncio
    async def test_no_emit_when_portfolio_full(
        self,
        open_meteo_client: OpenMeteoClient,
        mock_market: SimpleNamespace,
    ) -> None:
        from weather_forecast.engine.edge import SignalDirection
        from weather_forecast.models.market import MarketList
        from weather_forecast.strategies.opportunity_ranker import ScoredOpportunity

        opp = ScoredOpportunity(
            score=0.05,
            edge=0.20,
            kelly=0.25,
            liquidity=1000.0,
            city_key="london",
            city_name="London",
            market=mock_market,
            side="BUY_YES",
            token_id="tk-yes",
            target_price=0.21,
            side_prob=0.7,
            side_price=0.2,
            signal=SignalDirection.BUY_YES,
        )
        config = WeatherStrategyConfig(
            max_signals_per_run=5,
            clob=ClobClientConfig(dry_run=True),
        )
        s = WeatherStrategy(
            registry=_london_only_registry(),
            open_meteo=open_meteo_client,
            config=config,
            portfolio_cap=3,
            count_open_positions=AsyncMock(return_value=3),
        )
        bus = MagicMock()
        bus.publish = AsyncMock()

        with (
            patch(
                "weather_forecast.strategies.weather_strategy.GammaClient.fetch_weather_markets_async",
                new=AsyncMock(return_value=MarketList(markets=[mock_market])),
            ),
            patch.object(s, "_score_market", new=AsyncMock(return_value=opp)),
            patch("weather_forecast.strategies.weather_strategy.get_bus", return_value=bus),
        ):
            results = await s.run_cities()

        bus.publish.assert_not_awaited()
        assert sum(r.signals_found for r in results) == 0


# ---------------------------------------------------------------------------
# _evaluate_market (the signal computation)
# ---------------------------------------------------------------------------


class TestEvaluateMarket:
    @pytest.fixture
    def _shared_expiration(self) -> datetime:
        return datetime(2026, 6, 15, tzinfo=UTC)

    @pytest.mark.asyncio
    async def test_no_bucket_temp_returns_false(
        self, strategy: WeatherStrategy, mock_ensemble: SimpleNamespace
    ) -> None:
        market = SimpleNamespace(
            condition_id="c1",
            metric=TempMetric.HIGH,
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
        from weather_forecast.engine.ensemble import EnsembleResult
        from weather_forecast.models.market import BucketKind

        market = SimpleNamespace(
            condition_id="c1",
            metric=TempMetric.HIGH,
            bucket_temp=21.0,
            bucket_kind=BucketKind.EXACT,
            token_ids={},
            expiration_date=_shared_expiration,
        )
        clob = MagicMock()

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
                "weather_forecast.strategies.weather_strategy.probability_for_bucket",
                return_value=0.7,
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
                "weather_forecast.strategies.weather_strategy.probability_for_bucket",
                return_value=0.7,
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
        from weather_forecast.models.market import BucketKind

        market = SimpleNamespace(
            condition_id="c1",
            metric=TempMetric.HIGH,
            bucket_temp=21.0,
            bucket_kind=BucketKind.EXACT,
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
                "weather_forecast.strategies.weather_strategy.probability_for_bucket",
                return_value=0.50,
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
        bus.publish = AsyncMock()
        with (
            patch(
                "weather_forecast.strategies.weather_strategy.compute_ensemble",
                return_value=ensemble_result,
            ),
            patch("weather_forecast.strategies.weather_strategy.fit_normal"),
            patch(
                "weather_forecast.strategies.weather_strategy.probability_for_bucket",
                return_value=0.70,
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
        bus.publish.assert_awaited_once()
        args = bus.publish.call_args[0]
        assert args[0] == "position_open_request"
        payload = args[1]
        assert payload["run_id"] == "r1"
        legs = payload["legs"]
        assert len(legs) == 1
        leg = legs[0]
        assert leg["side"] == "BUY_YES"
        assert leg["ratio"] == 1.0  # fixed_position_ratio (flat sizing)
        assert leg["price"] == pytest.approx(0.20)  # ask / mid, no +0.01 cushion
        assert leg["forecast_prob"] == pytest.approx(0.70)
        assert leg["market_price"] == pytest.approx(0.20)
        assert payload["category"] == "weather"

    @pytest.mark.asyncio
    async def test_emits_buy_no_signal(
        self,
        strategy: WeatherStrategy,
        mock_ensemble: SimpleNamespace,
        mock_market: SimpleNamespace,
    ) -> None:
        clob = MagicMock()
        # YES ask/mid first, then NO (cheap) for the BUY_NO leg.
        clob.get_midpoint_price.side_effect = [0.80, 0.30]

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
        bus.publish = AsyncMock()
        with (
            patch(
                "weather_forecast.strategies.weather_strategy.compute_ensemble",
                return_value=ensemble_result,
            ),
            patch("weather_forecast.strategies.weather_strategy.fit_normal"),
            patch(
                "weather_forecast.strategies.weather_strategy.probability_for_bucket",
                return_value=0.20,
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
        payload = bus.publish.call_args[0][1]
        legs = payload["legs"]
        assert len(legs) == 1
        leg = legs[0]
        assert leg["side"] == "BUY_NO"
        assert leg["price"] == pytest.approx(0.30)
        assert leg["ratio"] == 1.0
        assert leg["market_price"] == pytest.approx(0.30)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("fill_price", [None, 0.32])
    async def test_buy_no_prices_from_fillable_asks(
        self,
        strategy: WeatherStrategy,
        mock_ensemble: SimpleNamespace,
        mock_market: SimpleNamespace,
        fill_price: float | None,
    ) -> None:
        """With ``min_fill_usdc`` set, BUY_NO uses the ask VWAP and never the midpoint.

        A bids-only NO book reports ``/midpoint = (bid + 1) / 2`` (e.g. 0.30 here);
        that must not become the entry price.
        """
        strategy._config = strategy._config.model_copy(update={"min_fill_usdc": 20.0})
        clob = MagicMock()
        clob.get_midpoint_price.side_effect = [0.80, 0.30]
        clob.get_buy_fill_price.return_value = fill_price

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
        bus.publish = AsyncMock()
        with (
            patch(
                "weather_forecast.strategies.weather_strategy.compute_ensemble",
                return_value=ensemble_result,
            ),
            patch("weather_forecast.strategies.weather_strategy.fit_normal"),
            patch(
                "weather_forecast.strategies.weather_strategy.probability_for_bucket",
                return_value=0.20,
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
        clob.get_buy_fill_price.assert_called_once_with(mock_market.token_ids["No"], 20.0)
        if fill_price is None:
            assert result is None or result is False
            bus.publish.assert_not_called()
        else:
            assert result is True
            assert bus.publish.call_args[0][1]["legs"][0]["price"] == pytest.approx(0.32)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("bought", [0.0, 6.0])
    async def test_buy_no_requires_recent_prints(
        self,
        strategy: WeatherStrategy,
        mock_ensemble: SimpleNamespace,
        mock_market: SimpleNamespace,
        bought: float,
    ) -> None:
        """A resting ask is not enough: someone must have bought NO near that price."""
        strategy._config = strategy._config.model_copy(update={"min_recent_trade_usdc": 5.0})
        clob = MagicMock()
        clob.get_midpoint_price.side_effect = [0.20, 0.56]
        clob.get_recent_buy_usdc.return_value = bought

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
        bus.publish = AsyncMock()
        with (
            patch(
                "weather_forecast.strategies.weather_strategy.compute_ensemble",
                return_value=ensemble_result,
            ),
            patch("weather_forecast.strategies.weather_strategy.fit_normal"),
            patch(
                "weather_forecast.strategies.weather_strategy.probability_for_bucket",
                return_value=0.20,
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
        clob.get_recent_buy_usdc.assert_called_once()
        if bought < 5.0:
            assert result is None or result is False
            bus.publish.assert_not_called()
        else:
            assert result is True

    @pytest.mark.asyncio
    async def test_buy_no_skipped_on_exact_peak_degree(
        self,
        strategy: WeatherStrategy,
        mock_ensemble: SimpleNamespace,
        mock_market: SimpleNamespace,
    ) -> None:
        """BUY_NO is blocked when the degree is the model's peak degree."""
        from scipy import stats

        from weather_forecast.engine.edge import SignalDirection
        from weather_forecast.engine.ensemble import EnsembleResult

        clob = MagicMock()
        clob.get_midpoint_price.return_value = 0.50
        ensemble_result = EnsembleResult(
            mean=22.0,
            std=0.5,
            model_count=2,
            model_names=["ecmwf", "gfs"],
            confidence="high",
        )
        distribution = stats.norm(loc=22.0, scale=1.0)

        bus = MagicMock()
        bus.publish = AsyncMock()
        with (
            patch(
                "weather_forecast.strategies.weather_strategy.compute_ensemble",
                return_value=ensemble_result,
            ),
            patch(
                "weather_forecast.strategies.weather_strategy.fit_normal",
                return_value=distribution,
            ),
            patch(
                "weather_forecast.strategies.weather_strategy.detect_edge",
                return_value=SignalDirection.BUY_NO,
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
        bus.publish.assert_not_called()

    @pytest.mark.asyncio
    async def test_buy_no_allowed_on_non_peak_degree(
        self,
        strategy: WeatherStrategy,
        mock_ensemble: SimpleNamespace,
    ) -> None:
        """BUY_NO still emits when the degree is not a model peak degree."""
        from scipy import stats

        from weather_forecast.engine.edge import SignalDirection
        from weather_forecast.engine.ensemble import EnsembleResult
        from weather_forecast.models.market import Market

        market = Market(
            condition_id="cond-124",
            question="Will London temperature be 25°C?",
            city="London",
            bucket_temp=25.0,
            token_ids={"Yes": "tk-yes", "No": "tk-no"},
            outcome_prices={"Yes": 0.80, "No": 0.20},
            liquidity=1000.0,
            expiration_date=datetime(2026, 6, 15, tzinfo=UTC),
        )
        clob = MagicMock()
        clob.get_midpoint_price.return_value = 0.80
        ensemble_result = EnsembleResult(
            mean=22.0,
            std=0.5,
            model_count=2,
            model_names=["ecmwf", "gfs"],
            confidence="high",
        )
        distribution = stats.norm(loc=22.0, scale=1.0)

        bus = MagicMock()
        bus.publish = AsyncMock()
        with (
            patch(
                "weather_forecast.strategies.weather_strategy.compute_ensemble",
                return_value=ensemble_result,
            ),
            patch(
                "weather_forecast.strategies.weather_strategy.fit_normal",
                return_value=distribution,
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
                market,
                mock_ensemble,
                SimpleNamespace(name="London"),
                "r1",
                clob,
            )
        assert result is True
        payload = bus.publish.call_args[0][1]
        legs = payload["legs"]
        assert len(legs) == 1
        assert legs[0]["side"] == "BUY_NO"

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
                "weather_forecast.strategies.weather_strategy.probability_for_bucket",
                return_value=0.50,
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

    @pytest.mark.asyncio
    async def test_skips_buy_no_on_near_certain_yes(
        self,
        strategy: WeatherStrategy,
        mock_ensemble: SimpleNamespace,
        mock_market: SimpleNamespace,
    ) -> None:
        """Regression: do not fade 99¢ YES favorites with penny NO."""
        clob = MagicMock()
        clob.get_midpoint_price.side_effect = [0.99, 0.01]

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
        bus.publish = AsyncMock()
        with (
            patch(
                "weather_forecast.strategies.weather_strategy.compute_ensemble",
                return_value=ensemble_result,
            ),
            patch("weather_forecast.strategies.weather_strategy.fit_normal"),
            patch(
                "weather_forecast.strategies.weather_strategy.probability_for_bucket",
                return_value=0.10,
            ),
            patch(
                "weather_forecast.strategies.weather_strategy.detect_edge",
                return_value=SignalDirection.BUY_NO,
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
        bus.publish.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_skips_penny_side_price(
        self,
        strategy: WeatherStrategy,
        mock_ensemble: SimpleNamespace,
        mock_market: SimpleNamespace,
    ) -> None:
        """Skip BUY_YES when the traded token mid is below min_side_price."""
        clob = MagicMock()
        clob.get_midpoint_price.return_value = 0.01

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
        bus.publish = AsyncMock()
        with (
            patch(
                "weather_forecast.strategies.weather_strategy.compute_ensemble",
                return_value=ensemble_result,
            ),
            patch("weather_forecast.strategies.weather_strategy.fit_normal"),
            patch(
                "weather_forecast.strategies.weather_strategy.probability_for_bucket",
                return_value=0.40,
            ),
            patch(
                "weather_forecast.strategies.weather_strategy.detect_edge",
                return_value=SignalDirection.BUY_YES,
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
        bus.publish.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_skips_disallowed_buy_yes(
        self,
        open_meteo_client: OpenMeteoClient,
        mock_ensemble: SimpleNamespace,
        mock_market: SimpleNamespace,
    ) -> None:
        """allowed_sides=[BUY_NO] blocks BUY_YES edges even with strong edge."""
        config = WeatherStrategyConfig(
            min_edge=0.08,
            kelly_fraction=0.25,
            min_liquidity=500.0,
            model_weights={"ecmwf": 0.5, "gfs": 0.5},
            require_bias=False,
            allowed_sides=["BUY_NO"],
            clob=ClobClientConfig(dry_run=True),
        )
        strategy = WeatherStrategy(
            registry=_london_only_registry(),
            open_meteo=open_meteo_client,
            config=config,
        )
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
        bus.publish = AsyncMock()
        with (
            patch(
                "weather_forecast.strategies.weather_strategy.compute_ensemble",
                return_value=ensemble_result,
            ),
            patch("weather_forecast.strategies.weather_strategy.fit_normal"),
            patch(
                "weather_forecast.strategies.weather_strategy.probability_for_bucket",
                return_value=0.70,
            ),
            patch(
                "weather_forecast.strategies.weather_strategy.detect_edge",
                return_value=SignalDirection.BUY_YES,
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
        bus.publish.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_skips_city_on_denylist(
        self,
        open_meteo_client: OpenMeteoClient,
        mock_ensemble: SimpleNamespace,
        mock_market: SimpleNamespace,
    ) -> None:
        """city_denylist blocks scoring even when the city is in the registry."""
        munich = CityRecord(
            name="Munich",
            lat=48.35,
            lon=11.79,
            station=StationRecord(icao="EDDM", name="Munich", id="10866099999"),
            active=True,
        )
        config = WeatherStrategyConfig(
            min_edge=0.08,
            kelly_fraction=0.25,
            min_liquidity=500.0,
            model_weights={"ecmwf": 0.5, "gfs": 0.5},
            require_bias=False,
            city_denylist=["munich"],
            clob=ClobClientConfig(dry_run=True),
        )
        strategy = WeatherStrategy(
            registry=CityRegistry({"munich": munich}),
            open_meteo=open_meteo_client,
            config=config,
        )
        market = mock_market.model_copy(update={"city": "Munich", "question": "Munich 30C?"})
        clob = MagicMock()
        clob.get_midpoint_price.return_value = 0.55

        from weather_forecast.engine.edge import SignalDirection
        from weather_forecast.engine.ensemble import EnsembleResult

        ensemble_result = EnsembleResult(
            mean=28.0,
            std=0.5,
            model_count=2,
            model_names=["ecmwf", "gfs"],
            confidence="high",
        )
        munich_ensemble = mock_ensemble.model_copy(update={"city": "Munich"})

        bus = MagicMock()
        bus.publish = AsyncMock()
        with (
            patch(
                "weather_forecast.strategies.weather_strategy.compute_ensemble",
                return_value=ensemble_result,
            ),
            patch("weather_forecast.strategies.weather_strategy.fit_normal"),
            patch(
                "weather_forecast.strategies.weather_strategy.probability_for_bucket",
                return_value=0.20,
            ),
            patch(
                "weather_forecast.strategies.weather_strategy.detect_edge",
                return_value=SignalDirection.BUY_NO,
            ),
            patch("weather_forecast.strategies.weather_strategy.get_bus", return_value=bus),
        ):
            result = await strategy._evaluate_market(
                market,
                munich_ensemble,
                munich,
                "r1",
                clob,
            )
        assert result is False
        bus.publish.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_denylist_matches_city_key_substring(
        self,
        open_meteo_client: OpenMeteoClient,
        mock_ensemble: SimpleNamespace,
    ) -> None:
        """``seoul`` on denylist blocks ``seoul_incheon`` registry key."""
        from weather_forecast.models.market import Market

        seoul = CityRecord(
            name="Seoul (Incheon)",
            lat=37.46,
            lon=126.44,
            station=StationRecord(icao="RKSI", name="Incheon", id="47108099999"),
            active=True,
        )
        config = WeatherStrategyConfig(
            min_edge=0.08,
            require_bias=False,
            city_denylist=["seoul"],
            clob=ClobClientConfig(dry_run=True),
        )
        strategy = WeatherStrategy(
            registry=CityRegistry({"seoul_incheon": seoul}),
            open_meteo=open_meteo_client,
            config=config,
        )
        market = Market(
            condition_id="cond-seoul",
            question="Will the highest temperature in Seoul (Incheon) be 28°C?",
            city="Seoul (Incheon)",
            bucket_temp=28.0,
            token_ids={"Yes": "tk-yes", "No": "tk-no"},
            outcome_prices={"Yes": 0.30, "No": 0.70},
            liquidity=1000.0,
            expiration_date=datetime(2026, 6, 15, tzinfo=UTC),
        )
        clob = MagicMock()
        result = await strategy._evaluate_market(market, mock_ensemble, seoul, "r1", clob)
        assert result is False

    @pytest.mark.asyncio
    async def test_skips_low_temp_when_high_only(
        self,
        open_meteo_client: OpenMeteoClient,
        mock_ensemble: SimpleNamespace,
    ) -> None:
        from weather_forecast.models.market import Market, TempMetric

        config = WeatherStrategyConfig(
            min_edge=0.08,
            require_bias=False,
            trade_high_temp_only=True,
            clob=ClobClientConfig(dry_run=True),
        )
        strategy = WeatherStrategy(
            registry=_london_only_registry(),
            open_meteo=open_meteo_client,
            config=config,
        )
        market = Market(
            condition_id="cond-low",
            question="Will the lowest temperature in London be 12°C?",
            city="London",
            bucket_temp=12.0,
            metric=TempMetric.LOW,
            token_ids={"Yes": "tk-yes", "No": "tk-no"},
            outcome_prices={"Yes": 0.30, "No": 0.70},
            liquidity=1000.0,
            expiration_date=datetime(2026, 6, 15, tzinfo=UTC),
        )
        clob = MagicMock()
        result = await strategy._evaluate_market(
            market, mock_ensemble, _london_record(), "r1", clob
        )
        assert result is False

    @pytest.mark.asyncio
    async def test_skips_fahrenheit_range_when_disabled(
        self,
        open_meteo_client: OpenMeteoClient,
        mock_ensemble: SimpleNamespace,
    ) -> None:
        from weather_forecast.models.market import Market

        config = WeatherStrategyConfig(
            min_edge=0.08,
            require_bias=False,
            skip_fahrenheit_range=True,
            clob=ClobClientConfig(dry_run=True),
        )
        strategy = WeatherStrategy(
            registry=CityRegistry(
                {
                    "dallas": CityRecord(
                        name="Dallas",
                        lat=32.838,
                        lon=-96.836,
                        station=StationRecord(icao="KDAL", name="Dallas", id="72258013960"),
                        active=True,
                    )
                }
            ),
            open_meteo=open_meteo_client,
            config=config,
        )
        market = Market(
            condition_id="cond-dal",
            question="Will the highest temperature in Dallas be between 104-105°F on August 20?",
            city="Dallas",
            bucket_temp=40.0,
            token_ids={"Yes": "tk-yes", "No": "tk-no"},
            outcome_prices={"Yes": 0.30, "No": 0.70},
            liquidity=1000.0,
            expiration_date=datetime(2026, 6, 15, tzinfo=UTC),
        )
        dallas = strategy._registry.get("dallas")
        assert dallas is not None
        clob = MagicMock()
        result = await strategy._evaluate_market(market, mock_ensemble, dallas, "r1", clob)
        assert result is False

    @pytest.mark.asyncio
    async def test_open_ended_bucket_uses_kind(
        self,
        strategy: WeatherStrategy,
        mock_ensemble: SimpleNamespace,
    ) -> None:
        """AT_MOST markets pass bucket_kind into probability_for_bucket."""
        from weather_forecast.engine.edge import SignalDirection
        from weather_forecast.engine.ensemble import EnsembleResult
        from weather_forecast.models.market import BucketKind, Market

        market = Market(
            condition_id="cond-or-below",
            question="Will the highest temperature in London be 22°C or below?",
            city="London",
            bucket_temp=22.0,
            bucket_kind=BucketKind.AT_MOST,
            token_ids={"Yes": "tk-yes", "No": "tk-no"},
            outcome_prices={"Yes": 0.15, "No": 0.85},
            liquidity=1000.0,
            expiration_date=datetime(2026, 6, 15, tzinfo=UTC),
        )
        clob = MagicMock()
        clob.get_midpoint_price.return_value = 0.15

        ensemble_result = EnsembleResult(
            mean=25.0,
            std=1.0,
            model_count=2,
            model_names=["ecmwf", "gfs"],
            confidence="high",
        )

        bus = MagicMock()
        bus.publish = AsyncMock()
        with (
            patch(
                "weather_forecast.strategies.weather_strategy.compute_ensemble",
                return_value=ensemble_result,
            ),
            patch(
                "weather_forecast.strategies.weather_strategy.probability_for_bucket",
                return_value=0.40,
            ) as prob_mock,
            patch(
                "weather_forecast.strategies.weather_strategy.detect_edge",
                return_value=SignalDirection.BUY_YES,
            ),
            patch(
                "weather_forecast.strategies.weather_strategy.compute_kelly_fraction",
                return_value=0.10,
            ),
            patch("weather_forecast.strategies.weather_strategy.get_bus", return_value=bus),
            patch(
                "weather_forecast.strategies.weather_strategy._residual_std_for_ensemble",
                return_value=2.0,
            ),
            patch(
                "weather_forecast.strategies.weather_strategy.fit_normal",
            ) as fit_mock,
        ):
            result = await strategy._evaluate_market(
                market,
                mock_ensemble,
                SimpleNamespace(name="London"),
                "r1",
                clob,
            )

        assert result is True
        fit_mock.assert_called_once()
        assert fit_mock.call_args.kwargs.get("residual_std") == 2.0
        assert prob_mock.call_args.args[1] == 22.0
        assert prob_mock.call_args.args[2] == BucketKind.AT_MOST


class TestTopDegrees:
    def test_returns_most_likely_degrees_first(self) -> None:
        from scipy import stats

        from weather_forecast.strategies.weather_strategy import _top_degrees

        distribution = stats.norm(loc=22.7, scale=1.0)
        assert _top_degrees(distribution, top_k=2) == [22, 23]

    def test_top_k_respected(self) -> None:
        from scipy import stats

        from weather_forecast.strategies.weather_strategy import _top_degrees

        distribution = stats.norm(loc=22.7, scale=1.0)
        assert _top_degrees(distribution, top_k=1) == [22]

    def test_zero_span_returns_single_degree(self) -> None:
        from scipy import stats

        from weather_forecast.strategies.weather_strategy import _top_degrees

        distribution = stats.norm(loc=22.7, scale=1.0)
        assert _top_degrees(distribution, top_k=1, span=0.0) == [22]
