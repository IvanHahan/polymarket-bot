"""Weather forecast trading strategy.

Owns the full opportunity-discovery pipeline:
  market discovery -> settlement gate -> fetch forecasts -> bias correction ->
  ensemble -> probabilities -> fee-aware edge (best ask) -> rank -> emit
  fixed-budget signals

Designed as a :class:`Job` subclass so it can be registered directly
with the :class:`GlobalScheduler` and run on a cron schedule.
"""

from __future__ import annotations

import asyncio
import math
import uuid
from dataclasses import asdict, dataclass
from typing import TYPE_CHECKING, Literal, Protocol

import httpx
from pydantic import BaseModel, Field, field_validator

from weather_forecast.engine.bias import apply_bias, load_bias_factors_for_city
from weather_forecast.engine.edge import detect_edge, has_net_edge
from weather_forecast.engine.ensemble import compute_ensemble
from weather_forecast.engine.fees import open_fee_drag
from weather_forecast.engine.probabilities import (
    FrozenDistribution,
    fit_normal,
    probability_for_bucket,
)
from weather_forecast.events import EventType, get_bus
from weather_forecast.fetcher.gamma import GammaClient
from weather_forecast.jobs.job import JobContext, JobResult, JobScheduleConfig
from weather_forecast.models.forecast import EnsembleForecast, Forecast
from weather_forecast.models.market import BucketKind, TempMetric, is_fahrenheit_range_market
from weather_forecast.strategies.base import Strategy
from weather_forecast.strategies.opportunity_ranker import (
    ScoredOpportunity,
    compute_emission_cap,
    compute_opportunity_score,
    sort_opportunities,
)
from weather_forecast.trader.clob import ClobClientConfig, ClobClientWrapper
from weather_forecast.trader.sizing import compute_kelly_fraction

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from weather_forecast.city_registry import CityRecord, CityRegistry
    from weather_forecast.fetcher.open_meteo import OpenMeteoClient
    from weather_forecast.models.market import Market

from loguru import logger


class MarketPricing(Protocol):
    """Read-only prices and trade activity required by market scoring."""

    def get_best_ask(self, token_id: str) -> float | None: ...

    def get_midpoint_price(self, token_id: str) -> float | None: ...

    def get_buy_fill_price(self, token_id: str, usdc: float) -> float | None: ...

    def get_recent_buy_usdc(
        self,
        condition_id: str,
        outcome: str,
        *,
        near_price: float,
        window_seconds: float,
        price_band: float,
    ) -> float: ...


def _residual_std_for_ensemble(
    city_name: str,
    model_names: list[str],
    metric: TempMetric = TempMetric.HIGH,
) -> float | None:
    """Return the max historical bias residual std for ensemble models.

    Uses stored bias-factor residual std as a lower bound on forecast
    uncertainty. Returns ``None`` when no usable factors exist so
    :func:`fit_normal` falls back to ensemble disagreement + floor.
    """
    bias_factors = load_bias_factors_for_city(city_name, metric=metric)
    if not bias_factors:
        return None
    residuals = [
        bias_factors[name].std
        for name in model_names
        if name in bias_factors and bias_factors[name].std > 0
    ]
    if not residuals:
        return None
    return max(residuals)


def _top_degrees(
    distribution: FrozenDistribution,
    top_k: int,
    span: float = 4.0,
    *,
    bucket_offset: float = 0.0,
) -> list[int]:
    """Rank integer degrees by exact-bucket probability.

    EXACT markets are point-mass buckets: ``P(degree)`` under the fitted
    distribution. Fading the degree the model believes is most likely is
    exactly where a small bias residual does the most damage, so the
    strategy must never do it. This returns the ``top_k`` integer degrees
    (descending by exact-bucket probability) within
    ``mean ± span * sigma`` of the distribution.

    Args:
        distribution: The fitted temperature distribution.
        top_k: Number of peak degrees to return.
        span: Distribution width (in sigma) over which degrees are
            considered. Defaults to 4.0.

    Returns:
        The ``top_k`` most likely integer degrees, most likely first.
    """
    lo = math.floor(distribution.mean() - span * distribution.std())
    hi = math.ceil(distribution.mean() + span * distribution.std())
    ranked = sorted(
        (
            (degree, probability_for_bucket(distribution, degree + bucket_offset, BucketKind.EXACT))
            for degree in range(lo, hi + 1)
        ),
        key=lambda item: item[1],
        reverse=True,
    )
    return [degree for degree, _ in ranked[:top_k]]


def _city_on_denylist(city_key: str, city_name: str, denylist: set[str]) -> bool:
    """Return ``True`` when *city_key* or *city_name* matches a denylist entry."""
    from weather_forecast.fetcher.settlement import fold_ascii

    key = city_key.lower()
    name = fold_ascii(city_name).lower()
    for entry in denylist:
        needle = entry.lower()
        if needle in key or needle in name:
            return True
    return False


def _market_blocked_by_config(
    market: Market,
    cfg: WeatherStrategyConfig,
    city_key: str,
    city_name: str,
) -> str | None:
    """Return a short skip reason when *market* fails config gates, else ``None``."""
    if _city_on_denylist(city_key, city_name, set(cfg.city_denylist)):
        return "city_denylist"
    if cfg.trade_high_temp_only and market.metric != TempMetric.HIGH:
        return "low_temp_disabled"
    if cfg.skip_fahrenheit_range and is_fahrenheit_range_market(market.question):
        return "fahrenheit_range_disabled"
    return None


class WeatherStrategyConfig(BaseModel):
    """Self-contained configuration for the weather strategy.

    Every knob the strategy reads at runtime lives here. The strategy
    never reaches for a global aggregator — the scheduler (or a test)
    builds a ``WeatherStrategyConfig`` instance and injects it via
    ``__init__``.

    The :class:`ClobClientConfig` field is the only nested config and
    it is the *third-class owner* of the CLOB knobs: the wrapper
    consumes it directly and the strategy just passes it through. No
    other service/job config duplicates any of these fields.

    Attributes:
        min_edge: Minimum forecast-vs-market edge required to trade.
        kelly_fraction: Kelly safety multiplier.
        min_liquidity: Minimum order-book liquidity (USDC) for a
            market to be considered.
        model_weights: Per-model weight for the ensemble. Missing
            models default to weight 1.0.
        ensemble_min_std: Minimum sigma floor applied when fitting the
            probability distribution (prevents a degenerate spike).
        ensemble_max_std: Standard-deviation threshold above which the
            ensemble is flagged ``low`` confidence.
        max_signals_per_run: Maximum signals emitted per strategy run.
        require_bias: When ``True``, skip markets whose city has no stored
            bias factors for that market's temperature metric (high/low).
            Defaults to ``True`` so uncorrected grid forecasts cannot
            trade against Wunderground settlement.
        min_side_price: Minimum tradeable buy price (best ask) of the
            token we would buy. Skips penny longshots.
        taker_fee_rate: Polymarket category fee rate used to require
            edge after open-leg fee drag (weather default ``0.05``).
        fixed_position_ratio: Fraction of ``position_budget`` spent per
            open. ``1.0`` = spend the full budget (flat sizing). Kelly
            is still computed for ranking only.
        min_fill_usdc: USDC the bought side's asks must be able to fill.
            When ``> 0`` the traded price is the VWAP of walking real
            asks for this amount (no midpoint fallback) and markets that
            cannot fill it are skipped. The scheduler sets it to
            ``trading.position_budget * fixed_position_ratio``; ``0``
            disables the check.
        min_recent_trade_usdc: USDC that must have actually traded on the
            bought side, near the ask, inside ``recent_trade_window_hours``.
            A resting ask with no prints does not count. ``0`` disables
            the check.
        recent_trade_window_hours: How far back those prints may be.
        recent_trade_price_band: Maximum absolute distance between a print
            and the ask for the print to count.
        max_yes_price_for_no: When considering ``BUY_NO``, skip if the
            YES midpoint is at or above this level — do not fade
            near-certain favorites.
        exact_no_fade_top_k: When considering ``BUY_NO`` on an EXACT
            market, skip if the market's degree ranks in the top ``k``
            by exact-bucket probability under the fitted distribution —
            never fade the model's peak degree(s). Set to ``0`` to
            disable.
        allowed_sides: Which edge directions may emit signals. Use
            ``["BUY_NO"]`` to disable cheap YES longshots.
        city_denylist: Registry keys or display names (case-insensitive)
            that are never traded (e.g. poorly calibrated cities).
            Substring match: ``seoul`` blocks ``seoul_incheon``.
        trade_high_temp_only: When ``True``, skip ``lowest temperature``
            markets (high-only until low-metric bias is validated).
        skip_fahrenheit_range: When ``True``, skip ``between X-Y°F`` US
            range buckets (poor calibration vs exact °C markets).
        gamma_fetch_limit: Max Gamma events fetched per strategy run.
        forecast_days: Open-Meteo forecast horizon in days. Must cover
            Gamma weather event dates or markets are skipped as
            ``no matching forecast date``.
        schedule: UTC cron parameters for the strategy job.
        clob: CLOB wrapper configuration (mode, credentials, order
            policy). Owned by :class:`ClobClientWrapper`.
    """

    min_edge: float = Field(default=0.08, ge=0.0, le=1.0)
    kelly_fraction: float = Field(default=0.25, ge=0.0, le=1.0)
    min_liquidity: float = Field(default=500.0, ge=0.0)
    model_weights: dict[str, float] = Field(default_factory=dict)
    ensemble_min_std: float = Field(default=1.0, gt=0.0)
    ensemble_max_std: float = Field(default=2.0, gt=0.0)
    max_signals_per_run: int = Field(default=5, gt=0)
    require_bias: bool = True
    min_side_price: float = Field(default=0.05, ge=0.0, le=1.0)
    taker_fee_rate: float = Field(default=0.05, ge=0.0, le=1.0)
    fixed_position_ratio: float = Field(default=1.0, gt=0.0, le=1.0)
    min_fill_usdc: float = Field(default=0.0, ge=0.0)
    min_recent_trade_usdc: float = Field(default=0.0, ge=0.0)
    recent_trade_window_hours: float = Field(default=6.0, gt=0.0, le=48.0)
    recent_trade_price_band: float = Field(default=0.10, ge=0.0, le=1.0)
    max_yes_price_for_no: float = Field(default=0.90, ge=0.0, le=1.0)
    exact_no_fade_top_k: int = Field(default=2, ge=0)
    allowed_sides: list[Literal["BUY_YES", "BUY_NO"]] = Field(
        default_factory=lambda: ["BUY_YES", "BUY_NO"]
    )
    city_denylist: list[str] = Field(default_factory=list)
    trade_high_temp_only: bool = False
    skip_fahrenheit_range: bool = False
    gamma_fetch_limit: int = Field(default=500, gt=0, le=1000)
    forecast_days: int = Field(default=7, ge=1, le=16)
    schedule: JobScheduleConfig = Field(
        default_factory=lambda: JobScheduleConfig(frequency_hours=1, delay_minutes=15)
    )
    clob: ClobClientConfig = Field(default_factory=ClobClientConfig)

    @field_validator("allowed_sides")
    @classmethod
    def _nonempty_allowed_sides(
        cls, value: list[Literal["BUY_YES", "BUY_NO"]]
    ) -> list[Literal["BUY_YES", "BUY_NO"]]:
        """Reject an empty side allow-list (would silently skip all trades)."""
        if not value:
            raise ValueError("allowed_sides must contain at least one side")
        # Preserve order, drop duplicates.
        return list(dict.fromkeys(value))

    @field_validator("city_denylist")
    @classmethod
    def _normalize_city_denylist(cls, value: list[str]) -> list[str]:
        """Lowercase / strip denylist entries for case-insensitive matching."""
        return [entry.strip().lower() for entry in value if entry.strip()]


async def default_count_open_positions() -> int:
    """Return the number of open positions (used by :class:`WeatherStrategy`)."""
    from weather_forecast.db.async_connection import get_async_connection
    from weather_forecast.db.position_crud import PositionCrud

    conn = await get_async_connection()
    try:
        crud = PositionCrud(conn)
        return await crud.count_open()
    finally:
        await conn.close()


@dataclass
class CityResult:
    """Result of a single strategy execution for one city.

    Attributes:
        city: Human-readable city name.
        run_id: UUID of the strategy run.
        success: Whether the city completed without fatal errors.
        error: Error message if success is False.
        signals_found: Number of signals emitted.
    """

    city: str
    run_id: str
    success: bool = True
    error: str = ""
    signals_found: int = 0


class WeatherStrategy(Strategy):
    """Weather forecast trading strategy.

    Schedulable :class:`Job` that runs the full opportunity-discovery
    pipeline market-first (ADR-014): fetch all Gamma weather markets,
    gate on the settlement registry, score each eligible market.
    Per-market failures do not abort the run.

    Usage (scheduled)::

        registry = get_city_registry()
        config = WeatherStrategyConfig(...)
        strategy = WeatherStrategy(registry=registry, config=config)
        await strategy.run(JobContext())   # via GlobalScheduler

    Usage (direct)::

        strategy = WeatherStrategy(registry=registry)
        results = await strategy.run_cities(city_keys=["london"])
    """

    def __init__(
        self,
        registry: CityRegistry,
        open_meteo: OpenMeteoClient,
        config: WeatherStrategyConfig | None = None,
        *,
        portfolio_cap: int = 5,
        count_open_positions: Callable[[], Awaitable[int]] | None = None,
    ) -> None:
        cfg = config or WeatherStrategyConfig()
        super().__init__(
            job_id="weather_strategy",
            name="Weather Strategy",
            schedule=cfg.schedule.to_schedule(),
        )
        self._registry = registry
        self._open_meteo = open_meteo
        self._config = cfg
        if portfolio_cap <= 0:
            msg = f"portfolio_cap must be positive, got {portfolio_cap}"
            raise ValueError(msg)
        self._portfolio_cap = portfolio_cap
        self._count_open_positions = count_open_positions or default_count_open_positions

    # ------------------------------------------------------------------
    # Job interface (used by GlobalScheduler)
    # ------------------------------------------------------------------

    async def execute(self, context: JobContext) -> JobResult:
        """Run the strategy for all eligible markets.

        Called by :meth:`Job.run` — the standard entry point for the
        :class:`GlobalScheduler`.  Returns a :class:`JobResult` with
        per-city detail in ``data["cities"]``.
        """
        results = await self._run_cities()
        all_success = all(r.success for r in results)
        return JobResult(
            success=all_success,
            data={
                "cities": [asdict(r) for r in results],
                "total": len(results),
                "signals": sum(r.signals_found for r in results),
            },
        )

    # ------------------------------------------------------------------
    # Public convenience entry point (used by scripts)
    # ------------------------------------------------------------------

    async def run_cities(
        self,
        city_keys: list[str] | None = None,
    ) -> list[CityResult]:
        """Run the strategy and return per-city aggregated results.

        Args:
            city_keys: Optional list of registry keys to restrict to.
                If ``None``, processes markets for all active cities.

        Returns:
            List of :class:`CityResult`, one per city that had at
            least one eligible market evaluated.
        """
        return await self._run_cities(city_keys)

    # ------------------------------------------------------------------
    # Internal: market-first orchestrator
    # ------------------------------------------------------------------

    async def _run_cities(
        self,
        city_keys: list[str] | None = None,
    ) -> list[CityResult]:
        cfg = self._config
        allowed_keys = self._allowed_city_keys(city_keys)
        if not allowed_keys:
            logger.warning("No active cities configured")
            return []

        run_id = str(uuid.uuid4())
        logger.info(
            "[{}] Starting market-first strategy run ({} active city key(s))",
            run_id,
            len(allowed_keys),
        )

        clob_wrapper = ClobClientWrapper(cfg.clob)
        gamma_client = GammaClient(min_liquidity=cfg.min_liquidity)
        known: set[str] = set()
        for key, record in self._registry.all().items():
            known.add(record.name.lower())
            known.add(key.replace("_", " "))
        gamma_client.set_known_cities(known)

        try:
            market_list = await gamma_client.fetch_weather_markets_async(
                limit=cfg.gamma_fetch_limit,
            )
        except Exception as exc:  # noqa: BLE001
            logger.error("[{}] Market discovery failed: {}", run_id, exc)
            return []

        markets = list(market_list.filter_by_liquidity(cfg.min_liquidity))
        logger.info("[{}] Evaluating {} weather market(s)", run_id, len(markets))

        city_results: dict[str, CityResult] = {}
        forecast_cache: dict[tuple[str, TempMetric], EnsembleForecast | None] = {}
        candidates: list[ScoredOpportunity] = []
        unknown_cities_alerted: set[str] = set()
        skipped_no_city = 0

        async with httpx.AsyncClient(timeout=30.0) as http_client:
            for market in markets:
                try:
                    if market.city is None:
                        skipped_no_city += 1
                    scored = await self._score_market(
                        market,
                        run_id,
                        http_client,
                        clob_wrapper,
                        allowed_keys,
                        city_results,
                        forecast_cache,
                        unknown_cities_alerted,
                    )
                    if scored is not None:
                        candidates.append(scored)
                except Exception as exc:  # noqa: BLE001
                    logger.exception(
                        "[{}] Unhandled error evaluating market {}: {}",
                        run_id,
                        market.condition_id[:8],
                        exc,
                    )

        if skipped_no_city:
            logger.info(
                "[{}] Skipped {} market(s) with no parsed city "
                "(non-temp or city not in discovery registry)",
                run_id,
                skipped_no_city,
            )

        open_count = await self._count_open_positions()
        emission_cap = compute_emission_cap(
            candidate_count=len(candidates),
            max_signals_per_run=cfg.max_signals_per_run,
            max_open_positions=self._portfolio_cap,
            open_position_count=open_count,
        )
        ranked = sort_opportunities(candidates)
        to_emit = ranked[:emission_cap]

        if candidates and emission_cap < len(candidates):
            logger.info(
                "[{}] Ranking {} candidate(s); emitting top {} (open={}/{}, cap={})",
                run_id,
                len(candidates),
                emission_cap,
                open_count,
                self._portfolio_cap,
                cfg.max_signals_per_run,
            )

        for opportunity in to_emit:
            await self._emit_opportunity(opportunity, run_id)
            if opportunity.city_key not in city_results:
                city_results[opportunity.city_key] = CityResult(
                    city=opportunity.city_name,
                    run_id=run_id,
                )
            city_results[opportunity.city_key].signals_found += 1

        results = list(city_results.values())
        total_signals = sum(r.signals_found for r in results)
        logger.info(
            "[{}] Strategy run complete: {} cities, {} signals",
            run_id,
            len(results),
            total_signals,
        )

        return results

    def _allowed_city_keys(self, city_keys: list[str] | None) -> set[str]:
        """Return registry keys eligible for trading this run."""
        active = self._registry.active()
        if city_keys is None:
            return set(active.keys())
        return {key for key in city_keys if key in active}

    async def _score_market(
        self,
        market: Market,
        run_id: str,
        http_client: httpx.AsyncClient,
        clob_wrapper: ClobClientWrapper,
        allowed_keys: set[str],
        city_results: dict[str, CityResult],
        forecast_cache: dict[tuple[str, TempMetric], EnsembleForecast | None],
        unknown_cities_alerted: set[str],
    ) -> ScoredOpportunity | None:
        """Score a single market when it passes registry gates."""
        if market.city is None:
            return None

        resolved = self._registry.lookup_by_name(market.city)
        if resolved is None:
            # Expected for liquid cities discovery could not settle (HK, NY)
            # or that lost the daily top-N. Do not Telegram-spam the operator.
            if market.city not in unknown_cities_alerted:
                unknown_cities_alerted.add(market.city)
                logger.info(
                    "[{}] Skipping city '{}': not in active discovery set",
                    run_id,
                    market.city,
                )
            return None

        city_key, city_cfg = resolved
        if city_key not in allowed_keys:
            logger.debug(
                "[{}] Skipping market {}: city '{}' (station {}) not in allowed set",
                run_id,
                market.condition_id[:8],
                city_cfg.name,
                city_cfg.station.icao,
            )
            return None

        blocked = _market_blocked_by_config(market, self._config, city_key, city_cfg.name)
        if blocked == "city_denylist":
            logger.info(
                "[{}] Skipping market {}: city '{}' is on city_denylist",
                run_id,
                market.condition_id[:8],
                city_cfg.name,
            )
            return None
        if blocked == "low_temp_disabled":
            logger.info(
                "[{}] Skipping market {}: lowest-temperature markets disabled",
                run_id,
                market.condition_id[:8],
            )
            return None
        if blocked == "fahrenheit_range_disabled":
            logger.info(
                "[{}] Skipping market {}: Fahrenheit range bucket disabled",
                run_id,
                market.condition_id[:8],
            )
            return None

        if city_key not in city_results:
            city_results[city_key] = CityResult(city=city_cfg.name, run_id=run_id)

        if self._config.require_bias and not load_bias_factors_for_city(
            city_cfg.name, metric=market.metric
        ):
            logger.info(
                "[{}] Skipping {}: no bias factors for metric={} (require_bias=True)",
                run_id,
                city_cfg.name,
                market.metric.value,
            )
            if not city_results[city_key].error:
                city_results[city_key].error = f"no bias factors ({market.metric.value})"
            return None

        ensemble = await self._get_forecast(
            city_key,
            city_cfg,
            run_id,
            http_client,
            forecast_cache,
            metric=market.metric,
        )
        if ensemble is None:
            city_results[city_key].success = False
            city_results[city_key].error = "Forecast fetch failed"
            return None

        return await self._build_scored_opportunity(
            market,
            ensemble,
            city_key,
            city_cfg,
            run_id,
            clob_wrapper,
        )

    async def _get_forecast(
        self,
        city_key: str,
        city_cfg: CityRecord,
        run_id: str,
        http_client: httpx.AsyncClient,
        forecast_cache: dict[tuple[str, TempMetric], EnsembleForecast | None],
        *,
        metric: TempMetric,
    ) -> EnsembleForecast | None:
        """Return a bias-corrected ensemble, fetching at most once per city+metric per run."""
        cache_key = (city_key, metric)
        if cache_key in forecast_cache:
            return forecast_cache[cache_key]

        ensemble = await self._fetch_and_correct(
            city_key, city_cfg, run_id, http_client, metric=metric
        )
        forecast_cache[cache_key] = ensemble
        return ensemble

    # ------------------------------------------------------------------
    # Internal: forecast fetch + bias correction
    # ------------------------------------------------------------------

    async def _fetch_and_correct(
        self,
        city_key: str,
        city_cfg: CityRecord,
        run_id: str,
        http_client: httpx.AsyncClient,
        *,
        metric: TempMetric,
    ) -> EnsembleForecast | None:
        logger.info(
            "[{}] Fetching {} forecasts for {}",
            run_id,
            metric.value,
            city_cfg.name,
        )

        cfg = self._config
        try:
            ensemble = await self._open_meteo.fetch_ensemble(
                client=http_client,
                city=city_cfg.name,
                lat=city_cfg.lat,
                lon=city_cfg.lon,
                models=list(cfg.model_weights.keys()) or ["best_match", "ecmwf", "gfs"],
                days=cfg.forecast_days,
                metric=metric,
            )
        except Exception as exc:  # noqa: BLE001
            logger.error("[{}] Forecast fetch failed for {}: {}", run_id, city_cfg.name, exc)
            return None

        bias_factors = load_bias_factors_for_city(city_cfg.name, metric=metric)
        if bias_factors:
            corrected: dict[str, Forecast] = {}
            for model_name, forecast in ensemble.model_forecasts.items():
                factor = bias_factors.get(model_name)
                if factor is not None:
                    corrected[model_name] = apply_bias(forecast, factor)
                    logger.debug(
                        "[{}] Applied bias correction for {}/{}/{}: {:.3f}°C",
                        run_id,
                        city_cfg.name,
                        model_name,
                        metric.value,
                        factor.bias,
                    )
                else:
                    corrected[model_name] = forecast
            ensemble = EnsembleForecast(
                city=ensemble.city,
                lat=ensemble.lat,
                lon=ensemble.lon,
                model_forecasts=corrected,
                metric=metric,
            )

        return ensemble

    # ------------------------------------------------------------------
    # Internal: score a single market (no emit)
    # ------------------------------------------------------------------

    async def _build_scored_opportunity(
        self,
        market: Market,
        ensemble: EnsembleForecast,
        city_key: str,
        city_cfg: CityRecord,
        run_id: str,
        clob_wrapper: MarketPricing,
        *,
        residual_std_loader: Callable[[str, list[str], TempMetric], float | None] | None = None,
        bucket_offset: float = 0.0,
    ) -> ScoredOpportunity | None:
        cfg = self._config

        blocked = _market_blocked_by_config(market, cfg, city_key, city_cfg.name)
        if blocked == "city_denylist":
            logger.info(
                "[{}] Skipping market {}: city '{}' is on city_denylist",
                run_id,
                market.condition_id[:8],
                city_cfg.name,
            )
            return None
        if blocked == "low_temp_disabled":
            logger.info(
                "[{}] Skipping market {}: lowest-temperature markets disabled",
                run_id,
                market.condition_id[:8],
            )
            return None
        if blocked == "fahrenheit_range_disabled":
            logger.info(
                "[{}] Skipping market {}: Fahrenheit range bucket disabled",
                run_id,
                market.condition_id[:8],
            )
            return None

        if market.bucket_temp is None:
            logger.debug(
                "[{}] Skipping market {}: no bucket temperature",
                run_id,
                market.condition_id[:8],
            )
            return None

        target_date = self._resolve_target_date(market, ensemble)
        if target_date is None:
            logger.debug(
                "[{}] Skipping market {}: no matching forecast date",
                run_id,
                market.condition_id[:8],
            )
            return None

        try:
            ensemble_result = compute_ensemble(
                ensemble,
                target_date=target_date,
                model_weights=cfg.model_weights,
                max_std=cfg.ensemble_max_std,
            )
        except ValueError as exc:
            logger.warning(
                "[{}] Ensemble computation failed for {}: {}",
                run_id,
                city_cfg.name,
                exc,
            )
            return None

        if ensemble_result.confidence == "low":
            logger.info(
                "[{}] Skipping {}: low confidence (std={:.2f})",
                run_id,
                city_cfg.name,
                ensemble_result.std,
            )
            return None

        residual_std = (residual_std_loader or _residual_std_for_ensemble)(
            city_cfg.name,
            ensemble_result.model_names,
            market.metric,
        )
        distribution = fit_normal(
            ensemble_result,
            min_std=cfg.ensemble_min_std,
            residual_std=residual_std,
        )
        forecast_prob = probability_for_bucket(
            distribution,
            market.bucket_temp + bucket_offset,
            market.bucket_kind,
        )

        yes_token_id = market.token_ids.get("Yes")
        if not yes_token_id:
            logger.debug("[{}] No YES token for market {}", run_id, market.condition_id[:8])
            return None
        no_token_id = market.token_ids.get("No")

        yes_price = await self._tradeable_buy_price(clob_wrapper, yes_token_id, run_id)
        if yes_price is None:
            return None

        signal = detect_edge(forecast_prob, yes_price, cfg.min_edge)
        if signal is None:
            logger.debug(
                "[{}] No edge for {}: forecast={:.4f} yes={:.4f} kind={} metric={}",
                run_id,
                market.condition_id[:8],
                forecast_prob,
                yes_price,
                market.bucket_kind,
                market.metric.value,
            )
            return None

        side = signal.value
        if side not in cfg.allowed_sides:
            logger.info(
                "[{}] Skipping {}: side {} not in allowed_sides {}",
                run_id,
                market.condition_id[:8],
                side,
                cfg.allowed_sides,
            )
            return None

        if side == "BUY_YES":
            if cfg.min_fill_usdc > 0:
                fill = await self._fillable_buy_price(clob_wrapper, yes_token_id, run_id)
                if fill is None:
                    return None
                yes_price = fill
            side_price = yes_price
            side_prob = forecast_prob
            target_price = min(yes_price, 0.99)
            token_id = yes_token_id
        else:
            if (
                cfg.exact_no_fade_top_k > 0
                and market.bucket_kind is BucketKind.EXACT
                and market.bucket_temp is not None
                and market.bucket_temp
                in _top_degrees(distribution, cfg.exact_no_fade_top_k, bucket_offset=bucket_offset)
            ):
                logger.info(
                    "[{}] Skipping {}: BUY_NO blocked — {}°C is a top-{} "
                    "exact peak degree (never fade the model's peak)",
                    run_id,
                    market.condition_id[:8],
                    market.bucket_temp,
                    cfg.exact_no_fade_top_k,
                )
                return None
            if yes_price >= cfg.max_yes_price_for_no:
                logger.info(
                    "[{}] Skipping {}: BUY_NO blocked — YES ask {:.4f} >= "
                    "max_yes_price_for_no {:.4f} (favorite fade)",
                    run_id,
                    market.condition_id[:8],
                    yes_price,
                    cfg.max_yes_price_for_no,
                )
                return None
            if not no_token_id:
                logger.debug("[{}] No NO token for market {}", run_id, market.condition_id[:8])
                return None
            if cfg.min_fill_usdc > 0:
                no_price = await self._fillable_buy_price(clob_wrapper, no_token_id, run_id)
            else:
                no_price = await self._tradeable_buy_price(clob_wrapper, no_token_id, run_id)
            if no_price is None:
                return None
            side_price = no_price
            side_prob = 1.0 - forecast_prob
            target_price = min(no_price, 0.99)
            token_id = no_token_id

        if side_price < cfg.min_side_price:
            logger.info(
                "[{}] Skipping {}: {} side price {:.4f} < min_side_price {:.4f}",
                run_id,
                market.condition_id[:8],
                side,
                side_price,
                cfg.min_side_price,
            )
            return None

        if not has_net_edge(side_prob, side_price, cfg.min_edge, cfg.taker_fee_rate):
            logger.info(
                "[{}] Skipping {}: net edge after fee drag too small "
                "(prob={:.4f} ask={:.4f} min_edge={:.4f} fee_drag={:.4f})",
                run_id,
                market.condition_id[:8],
                side_prob,
                side_price,
                cfg.min_edge,
                open_fee_drag(side_price, cfg.taker_fee_rate),
            )
            return None

        f_kelly = compute_kelly_fraction(
            side_prob,
            side_price,
            fraction=cfg.kelly_fraction,
        )
        if f_kelly <= 0:
            logger.debug(
                "[{}] Kelly <= 0 for {}: prob={:.4f} price={:.4f}",
                run_id,
                market.condition_id[:8],
                side_prob,
                side_price,
            )
            return None

        if cfg.min_recent_trade_usdc > 0:
            outcome = "YES" if side == "BUY_YES" else "NO"
            traded = await self._recent_buy_usdc(
                clob_wrapper,
                market.condition_id,
                outcome,
                side_price,
                run_id,
            )
            if traded is None or traded < cfg.min_recent_trade_usdc:
                return None

        edge = abs(forecast_prob - yes_price)
        score = compute_opportunity_score(
            edge,
            f_kelly,
            market.liquidity,
            cfg.min_liquidity,
        )

        return ScoredOpportunity(
            score=score,
            edge=edge,
            kelly=f_kelly,
            liquidity=market.liquidity,
            city_key=city_key,
            city_name=city_cfg.name,
            market=market,
            side=side,
            token_id=token_id,
            target_price=target_price,
            side_prob=side_prob,
            side_price=side_price,
            signal=signal,
        )

    async def _tradeable_buy_price(
        self,
        clob_wrapper: MarketPricing,
        token_id: str,
        run_id: str,
    ) -> float | None:
        """Best ask for a FOK BUY, falling back to midpoint if the book is empty."""
        try:
            ask = await asyncio.to_thread(clob_wrapper.get_best_ask, token_id)
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "[{}] Failed to get best ask for {}: {}",
                run_id,
                token_id[:8],
                exc,
            )
            ask = None
        if isinstance(ask, (int, float)) and not isinstance(ask, bool) and 0.0 < float(ask) < 1.0:
            return float(ask)

        try:
            mid = await asyncio.to_thread(clob_wrapper.get_midpoint_price, token_id)
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "[{}] Failed to get midpoint for {}: {}",
                run_id,
                token_id[:8],
                exc,
            )
            return None
        if not (
            isinstance(mid, (int, float)) and not isinstance(mid, bool) and 0.0 < float(mid) < 1.0
        ):
            logger.info(
                "[{}] Skipping {}: degenerate buy price {!r}",
                run_id,
                token_id[:8],
                mid,
            )
            return None
        return float(mid)

    async def _fillable_buy_price(
        self,
        clob_wrapper: MarketPricing,
        token_id: str,
        run_id: str,
    ) -> float | None:
        """VWAP for buying ``min_fill_usdc`` from real asks, or ``None`` if unfillable."""
        usdc = self._config.min_fill_usdc
        try:
            price = await asyncio.to_thread(clob_wrapper.get_buy_fill_price, token_id, usdc)
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "[{}] Failed to get fill price for {}: {}",
                run_id,
                token_id[:8],
                exc,
            )
            return None
        if not (isinstance(price, (int, float)) and not isinstance(price, bool)):
            price = None
        if price is None or not 0.0 < float(price) < 1.0:
            logger.info(
                "[{}] Skipping {}: asks cannot fill ${:.2f} (no real sellers)",
                run_id,
                token_id[:8],
                usdc,
            )
            return None
        return float(price)

    async def _recent_buy_usdc(
        self,
        clob_wrapper: MarketPricing,
        condition_id: str,
        outcome: str,
        near_price: float,
        run_id: str,
    ) -> float | None:
        """USDC bought recently near ``near_price``, or ``None`` if the tape cannot be read."""
        cfg = self._config
        try:
            bought = await asyncio.to_thread(
                clob_wrapper.get_recent_buy_usdc,
                condition_id,
                outcome,
                near_price=near_price,
                window_seconds=cfg.recent_trade_window_hours * 3600,
                price_band=cfg.recent_trade_price_band,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "[{}] Failed to read recent trades for {}: {}",
                run_id,
                condition_id[:8],
                exc,
            )
            return None
        if not isinstance(bought, (int, float)) or isinstance(bought, bool):
            bought = 0.0
        if float(bought) < cfg.min_recent_trade_usdc:
            logger.info(
                "[{}] Skipping {}: only ${:.2f} of {} bought near {:.3f} in the last {:.0f}h "
                "(need ${:.2f})",
                run_id,
                condition_id[:8],
                float(bought),
                outcome,
                near_price,
                cfg.recent_trade_window_hours,
                cfg.min_recent_trade_usdc,
            )
            return float(bought)
        return float(bought)

    async def _emit_opportunity(self, opportunity: ScoredOpportunity, run_id: str) -> None:
        """Publish a ranked trade signal to the event bus."""
        await get_bus().publish(
            EventType.POSITION_OPEN_REQUEST,
            {
                "run_id": run_id,
                "legs": [
                    {
                        "condition_id": opportunity.market.condition_id,
                        "token_id": opportunity.token_id,
                        "side": opportunity.side,
                        "price": opportunity.target_price,
                        # Flat sizing: spend fixed_position_ratio of position_budget.
                        # Kelly remains on the opportunity for ranking only.
                        "ratio": self._config.fixed_position_ratio,
                        "forecast_prob": opportunity.side_prob,
                        "market_price": opportunity.side_price,
                        "market_question": opportunity.market.question,
                    }
                ],
                "category": "weather",
            },
        )
        logger.info(
            "[{}] Signal emitted for {}: {} score={:.4f} "
            "prob={:.4f} ask={:.4f} kelly={:.4f} ratio={:.4f}",
            run_id,
            opportunity.market.condition_id[:8],
            opportunity.signal,
            opportunity.score,
            opportunity.side_prob,
            opportunity.side_price,
            opportunity.kelly,
            self._config.fixed_position_ratio,
        )

    async def _evaluate_market(
        self,
        market: Market,
        ensemble: EnsembleForecast,
        city_cfg: CityRecord,
        run_id: str,
        clob_wrapper: ClobClientWrapper,
    ) -> bool:
        """Score and immediately emit (used by unit tests and scripts)."""
        resolved = self._registry.lookup_by_name(city_cfg.name)
        if resolved is None:
            return False
        city_key, _ = resolved
        opportunity = await self._build_scored_opportunity(
            market,
            ensemble,
            city_key,
            city_cfg,
            run_id,
            clob_wrapper,
        )
        if opportunity is None:
            return False
        await self._emit_opportunity(opportunity, run_id)
        return True

    @staticmethod
    def _resolve_target_date(market: Market, ensemble: EnsembleForecast) -> str | None:
        """Resolve the forecast target date from a market's expiration date.

        The Gamma API ``expirationDate`` is the weather event date, not
        the resolution date, so the target date is simply the ISO date
        of ``expiration_date``. Returns ``None`` when the resolved date
        is not present in any model forecast — skipping the market
        rather than silently evaluating the wrong day.
        """
        market_event_date = market.expiration_date.date().isoformat()
        for fc in ensemble.model_forecasts.values():
            if market_event_date in fc.dates:
                return market_event_date
        return None
