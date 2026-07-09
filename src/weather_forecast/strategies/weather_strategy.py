"""Weather forecast trading strategy.

Owns the full opportunity-discovery pipeline:
  market discovery -> settlement gate -> fetch forecasts -> bias correction ->
  ensemble -> probabilities -> edge detection -> Kelly sizing -> emit signals

Designed as a :class:`Job` subclass so it can be registered directly
with the :class:`GlobalScheduler` and run on a cron schedule.
"""

from __future__ import annotations

import asyncio
import uuid
from dataclasses import asdict, dataclass
from typing import TYPE_CHECKING

import httpx
from pydantic import BaseModel, Field

from weather_forecast.city_registry import CityRegistry
from weather_forecast.engine.bias import apply_bias, load_bias_factors_for_city
from weather_forecast.engine.edge import detect_edge
from weather_forecast.engine.ensemble import compute_ensemble
from weather_forecast.engine.probabilities import fit_normal, map_to_buckets
from weather_forecast.events import EventType, get_bus
from weather_forecast.fetcher.gamma import GammaClient
from weather_forecast.fetcher.open_meteo import OpenMeteoClient
from weather_forecast.jobs.job import JobContext, JobResult, Schedule
from weather_forecast.models.forecast import EnsembleForecast, Forecast
from weather_forecast.strategies.base import Strategy
from weather_forecast.trader.clob import ClobClientConfig, ClobClientWrapper
from weather_forecast.trader.sizing import compute_kelly_fraction

if TYPE_CHECKING:
    from weather_forecast.city_registry import CityRecord
    from weather_forecast.models.market import Market

from loguru import logger

DEFAULT_TRIGGER_TIMES: list[tuple[int, int]] = [
    (0, 15),
    (6, 15),
    (12, 15),
    (18, 15),
]

_DEFAULT_SCHEDULE = Schedule(trigger_times=DEFAULT_TRIGGER_TIMES)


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
        clob: CLOB wrapper configuration (mode, credentials, order
            policy). Owned by :class:`ClobClientWrapper`.
    """

    min_edge: float = Field(default=0.08, ge=0.0, le=1.0)
    kelly_fraction: float = Field(default=0.25, ge=0.0, le=1.0)
    min_liquidity: float = Field(default=500.0, ge=0.0)
    model_weights: dict[str, float] = Field(default_factory=dict)
    ensemble_min_std: float = Field(default=1.0, gt=0.0)
    ensemble_max_std: float = Field(default=2.0, gt=0.0)
    clob: ClobClientConfig = Field(default_factory=ClobClientConfig)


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
        schedule: Schedule | None = None,
        config: WeatherStrategyConfig | None = None,
    ) -> None:
        super().__init__(
            job_id="weather_strategy",
            name="Weather Strategy",
            schedule=schedule or _DEFAULT_SCHEDULE,
        )
        self._registry = registry
        self._open_meteo = open_meteo
        self._config = config or WeatherStrategyConfig()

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
        gamma_client.set_known_cities(
            {record.name.lower() for record in self._registry.all().values()}
        )

        try:
            market_list = await gamma_client.fetch_weather_markets_async()
        except Exception as exc:  # noqa: BLE001
            logger.error("[{}] Market discovery failed: {}", run_id, exc)
            return []

        markets = list(market_list.filter_by_liquidity(cfg.min_liquidity))
        logger.info("[{}] Evaluating {} weather market(s)", run_id, len(markets))

        city_results: dict[str, CityResult] = {}
        forecast_cache: dict[str, EnsembleForecast | None] = {}

        async with httpx.AsyncClient(timeout=30.0) as http_client:
            for market in markets:
                try:
                    await self._process_market(
                        market,
                        run_id,
                        http_client,
                        clob_wrapper,
                        allowed_keys,
                        city_results,
                        forecast_cache,
                    )
                except Exception as exc:  # noqa: BLE001
                    logger.exception(
                        "[{}] Unhandled error evaluating market {}: {}",
                        run_id,
                        market.condition_id[:8],
                        exc,
                    )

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

    async def _process_market(
        self,
        market: Market,
        run_id: str,
        http_client: httpx.AsyncClient,
        clob_wrapper: ClobClientWrapper,
        allowed_keys: set[str],
        city_results: dict[str, CityResult],
        forecast_cache: dict[str, EnsembleForecast | None],
    ) -> None:
        """Evaluate a single market when it passes registry gates."""
        if market.city is None:
            logger.debug(
                "[{}] Skipping market {}: no parsed city",
                run_id,
                market.condition_id[:8],
            )
            return

        resolved = self._registry.lookup_by_name(market.city)
        if resolved is None:
            logger.warning(
                "[{}] Skipping market {}: unknown city '{}'",
                run_id,
                market.condition_id[:8],
                market.city,
            )
            return

        city_key, city_cfg = resolved
        if city_key not in allowed_keys:
            logger.debug(
                "[{}] Skipping market {}: city '{}' not in allowed set",
                run_id,
                market.condition_id[:8],
                city_cfg.name,
            )
            return

        if city_key not in city_results:
            city_results[city_key] = CityResult(city=city_cfg.name, run_id=run_id)

        ensemble = await self._get_forecast(
            city_key,
            city_cfg,
            run_id,
            http_client,
            forecast_cache,
        )
        if ensemble is None:
            city_results[city_key].success = False
            city_results[city_key].error = "Forecast fetch failed"
            return

        if await self._evaluate_market(market, ensemble, city_cfg, run_id, clob_wrapper):
            city_results[city_key].signals_found += 1

    async def _get_forecast(
        self,
        city_key: str,
        city_cfg: CityRecord,
        run_id: str,
        http_client: httpx.AsyncClient,
        forecast_cache: dict[str, EnsembleForecast | None],
    ) -> EnsembleForecast | None:
        """Return a bias-corrected ensemble, fetching at most once per city per run."""
        if city_key in forecast_cache:
            return forecast_cache[city_key]

        ensemble = await self._fetch_and_correct(city_key, city_cfg, run_id, http_client)
        forecast_cache[city_key] = ensemble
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
    ) -> EnsembleForecast | None:
        logger.info("[{}] Fetching forecasts for {}", run_id, city_cfg.name)

        cfg = self._config
        try:
            ensemble = await self._open_meteo.fetch_ensemble(
                client=http_client,
                city=city_cfg.name,
                lat=city_cfg.lat,
                lon=city_cfg.lon,
                models=list(cfg.model_weights.keys()) or ["best_match", "ecmwf", "gfs"],
                days=2,
            )
        except Exception as exc:  # noqa: BLE001
            logger.error("[{}] Forecast fetch failed for {}: {}", run_id, city_cfg.name, exc)
            return None

        bias_factors = load_bias_factors_for_city(city_cfg.name)
        if bias_factors:
            corrected: dict[str, Forecast] = {}
            for model_name, forecast in ensemble.model_forecasts.items():
                factor = bias_factors.get(model_name)
                if factor is not None:
                    corrected[model_name] = apply_bias(forecast, factor)
                    logger.debug(
                        "[{}] Applied bias correction for {}/{}: {:.3f}°C",
                        run_id,
                        city_cfg.name,
                        model_name,
                        factor.bias,
                    )
                else:
                    corrected[model_name] = forecast
            ensemble = EnsembleForecast(
                city=ensemble.city,
                lat=ensemble.lat,
                lon=ensemble.lon,
                model_forecasts=corrected,
            )

        return ensemble

    # ------------------------------------------------------------------
    # Internal: evaluate a single market (edge + Kelly + emit)
    # ------------------------------------------------------------------

    async def _evaluate_market(
        self,
        market: Market,
        ensemble: EnsembleForecast,
        city_cfg: CityRecord,
        run_id: str,
        clob_wrapper: ClobClientWrapper,
    ) -> bool:
        cfg = self._config

        if market.bucket_temp is None:
            logger.debug(
                "[{}] Skipping market {}: no bucket temperature",
                run_id,
                market.condition_id[:8],
            )
            return False

        # ---- Resolve target forecast date from market expiration ----
        target_date = self._resolve_target_date(market, ensemble)
        if target_date is None:
            logger.debug(
                "[{}] Skipping market {}: no matching forecast date",
                run_id,
                market.condition_id[:8],
            )
            return False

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
            return False

        if ensemble_result.confidence == "low":
            logger.info(
                "[%s] Skipping %s: low confidence (std=%.2f)",
                run_id,
                city_cfg.name,
                ensemble_result.std,
            )
            return False

        distribution = fit_normal(ensemble_result, min_std=cfg.ensemble_min_std)

        bucket_low = market.bucket_temp - 1.0
        bucket_high = market.bucket_temp + 1.0
        buckets = [bucket_low, market.bucket_temp, bucket_high]

        try:
            bucket_probs = map_to_buckets(distribution, buckets)
        except ValueError as exc:
            logger.warning(
                "[{}] Bucket mapping failed for {}: {}",
                run_id,
                city_cfg.name,
                exc,
            )
            return False

        # ---- Exact key match: find the bucket where bucket_temp is the lower bound ----
        target_key = f"{market.bucket_temp}–{market.bucket_temp + 1.0}°C"
        forecast_prob = bucket_probs.probabilities.get(target_key)

        if forecast_prob is None:
            logger.debug(
                "[{}] No matching bucket for market temp {:.1f}",
                run_id,
                market.bucket_temp,
            )
            return False

        yes_token_id = market.token_ids.get("Yes")
        if not yes_token_id:
            logger.debug("[{}] No YES token for market {}", run_id, market.condition_id[:8])
            return False
        no_token_id = market.token_ids.get("No")

        # ---- Fetch the YES midpoint (the reference price for edge detection) ----
        try:
            yes_price = await asyncio.to_thread(clob_wrapper.get_midpoint_price, yes_token_id)
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "[{}] Failed to get YES price for {}: {}",
                run_id,
                market.condition_id[:8],
                exc,
            )
            return False

        # A degenerate midpoint (0.0 or >=1.0) means the book is one-sided or
        # empty — there is no tradeable price. Treat it as "no price" rather
        # than a 100%-edge opportunity.
        if not (0.0 < yes_price < 1.0):
            logger.info(
                "[{}] Skipping {}: degenerate YES midpoint {:.4f}",
                run_id,
                market.condition_id[:8],
                yes_price,
            )
            return False

        # ---- Edge detection (forecast vs the YES price) ----
        signal = detect_edge(forecast_prob, yes_price, cfg.min_edge)
        if signal is None:
            logger.debug(
                "[{}] No edge for {}: forecast={:.4f} yes={:.4f}",
                run_id,
                market.condition_id[:8],
                forecast_prob,
                yes_price,
            )
            return False

        # ---- Resolve the side-relevant price, probability, and target token ----
        # BUY_YES trades the YES token; BUY_NO trades the NO token. The order
        # price, the recorded entry price, and Kelly must all be computed
        # against the *side being traded*, not the YES price.
        side = signal.value
        if side == "BUY_YES":
            side_price = yes_price
            side_prob = forecast_prob
            target_price = min(yes_price + 0.01, 0.99)
            token_id = yes_token_id
        else:  # BUY_NO
            if not no_token_id:
                logger.debug("[{}] No NO token for market {}", run_id, market.condition_id[:8])
                return False
            try:
                no_price = await asyncio.to_thread(clob_wrapper.get_midpoint_price, no_token_id)
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "[{}] Failed to get NO price for {}: {}",
                    run_id,
                    market.condition_id[:8],
                    exc,
                )
                return False
            if not (0.0 < no_price < 1.0):
                logger.info(
                    "[{}] Skipping {}: degenerate NO midpoint {:.4f}",
                    run_id,
                    market.condition_id[:8],
                    no_price,
                )
                return False
            side_price = no_price
            side_prob = 1.0 - forecast_prob
            # Buy NO eagerly: pay a cent above the NO midpoint.
            target_price = min(no_price + 0.01, 0.99)
            token_id = no_token_id

        # ---- Kelly computation (side-aware: side_prob vs side_price) ----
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
            return False

        # ---- Emit signal ----
        # Awaited (publish(), not emit()'s fire-and-forget): this job
        # runs inside a fresh asyncio.run() per APScheduler trigger
        # (see jobs/scheduler.py), so a fire-and-forget task scheduled
        # near the end of the coroutine risks being cancelled by
        # asyncio.run()'s cleanup before its XADD ever executes. This
        # is the actual trading signal — worth the extra await.
        await get_bus().publish(
            EventType.POSITION_OPEN_REQUEST,
            {
                "run_id": run_id,
                "legs": [
                    {
                        "condition_id": market.condition_id,
                        "token_id": token_id,
                        "side": side,
                        "price": target_price,
                        "ratio": f_kelly,
                        "forecast_prob": side_prob,
                        "market_price": side_price,
                        "market_question": market.question,
                    }
                ],
                "category": None,
            },
        )
        logger.info(
            "[{}] Signal emitted for {}: {} prob={:.4f} price={:.4f} kelly={:.4f}",
            run_id,
            market.condition_id[:8],
            signal,
            side_prob,
            side_price,
            f_kelly,
        )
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
