"""Pipeline orchestrator for the weather forecast trading bot.

Runs the full cycle for each configured city independently:
  fetch forecasts → bias correction → ensemble → probabilities →
  market discovery → edge detection → position sizing → order placement

A single city failure does not abort the pipeline for other cities.
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

import httpx

from weather_forecast.config import get_settings
from weather_forecast.db import queries
from weather_forecast.engine.bias import apply_bias, load_bias_factors_for_city
from weather_forecast.engine.edge import detect_edge
from weather_forecast.engine.ensemble import compute_ensemble
from weather_forecast.engine.probabilities import fit_normal, map_to_buckets
from weather_forecast.fetcher.gamma import GammaClient
from weather_forecast.fetcher.open_meteo import fetch_ensemble
from weather_forecast.models.forecast import EnsembleForecast
from weather_forecast.models.market import Market
from weather_forecast.trader.clob import ClobClientWrapper
from weather_forecast.trader.sizing import DailyExposureTracker, size_position_with_exposure

if TYPE_CHECKING:
    from weather_forecast.config import CityConfig, Settings

logger = logging.getLogger(__name__)


@dataclass
class PipelineResult:
    """Result of a single city pipeline run.

    Attributes:
        city: City name.
        run_id: Pipeline run UUID.
        success: Whether the pipeline completed without fatal errors.
        error: Error message if success is False.
        trades_placed: Number of trades placed (or logged in dry-run).
        signals_found: Number of edge signals detected.
    """

    city: str
    run_id: str
    success: bool = True
    error: str = ""
    trades_placed: int = 0
    signals_found: int = 0


@dataclass
class PipelineContext:
    """Shared context for a single pipeline execution.

    Carries the run_id, settings, HTTP clients, and daily exposure tracker
    across all city pipelines.
    """

    run_id: str
    settings: Settings
    http_client: httpx.AsyncClient
    clob_wrapper: ClobClientWrapper
    gamma_client: GammaClient
    exposure_tracker: DailyExposureTracker = field(default_factory=DailyExposureTracker)


async def _fetch_and_correct_forecasts(
    city_key: str,
    city_cfg: CityConfig,
    ctx: PipelineContext,
) -> EnsembleForecast | None:
    """Fetch forecasts and apply bias correction for a city.

    Args:
        city_key: Internal city identifier.
        city_cfg: City configuration.
        ctx: Pipeline context.

    Returns:
        Bias-corrected ensemble forecast, or None on failure.
    """
    logger.info(
        "[%s] Fetching forecasts for %s",
        ctx.run_id,
        city_cfg.name,
    )

    try:
        ensemble = await fetch_ensemble(
            client=ctx.http_client,
            city=city_cfg.name,
            lat=city_cfg.lat,
            lon=city_cfg.lon,
            models=list(ctx.settings.models.weights.keys()) or ["best_match", "ecmwf", "gfs"],
            days=2,
        )
    except Exception as exc:  # noqa: BLE001
        logger.error("[%s] Forecast fetch failed for %s: %s", ctx.run_id, city_cfg.name, exc)
        return None

    # Apply bias correction if available
    bias_factors = load_bias_factors_for_city(city_cfg.name)
    if bias_factors:
        corrected = {}
        for model_name, forecast in ensemble.model_forecasts.items():
            factor = bias_factors.get(model_name)
            if factor is not None:
                corrected[model_name] = apply_bias(forecast, factor)
                logger.debug(
                    "[%s] Applied bias correction for %s/%s: %.3f°C",
                    ctx.run_id,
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


def _find_relevant_markets(
    city_cfg: CityConfig,
    ctx: PipelineContext,
) -> list[Market]:
    """Find Polymarket weather markets matching this city.

    Args:
        city_cfg: City configuration.
        ctx: Pipeline context.

    Returns:
        List of matching markets with sufficient liquidity.
    """
    try:
        markets = ctx.gamma_client.fetch_weather_markets()
        city_markets = markets.filter_by_city(city_cfg.name)
        for market in city_markets:
            if market.bucket_temp is None:
                continue
            try:
                queries.insert_market(market)
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "[%s] Failed to persist market %s: %s",
                    ctx.run_id,
                    market.condition_id[:8],
                    exc,
                )
        filtered = city_markets.filter_by_liquidity(ctx.settings.trading.min_liquidity)
        return list(filtered)
    except Exception as exc:  # noqa: BLE001
        logger.error(
            "[%s] Market discovery failed for %s: %s",
            ctx.run_id,
            city_cfg.name,
            exc,
        )
        return []


def _process_market(
    market: Market,
    ensemble: EnsembleForecast,
    city_cfg: CityConfig,
    ctx: PipelineContext,
) -> bool:
    """Run edge detection and place an order for a single market.

    Args:
        market: The Polymarket weather market.
        ensemble: Bias-corrected ensemble forecast.
        city_cfg: City configuration.
        ctx: Pipeline context.

    Returns:
        True if a trade signal was acted upon.
    """
    if market.bucket_temp is None:
        logger.debug(
            "[%s] Skipping market %s: no bucket temperature parsed",
            ctx.run_id,
            market.condition_id[:8],
        )
        return False

    target_date = ensemble.model_forecasts[next(iter(ensemble.model_forecasts))].dates[0]

    try:
        ensemble_result = compute_ensemble(ensemble, target_date=target_date)
    except ValueError as exc:
        logger.warning(
            "[%s] Ensemble computation failed for %s: %s",
            ctx.run_id,
            city_cfg.name,
            exc,
        )
        return False

    # Skip high-disagreement ensembles
    if ensemble_result.confidence == "low":
        logger.info(
            "[%s] Skipping %s: low confidence (std=%.2f)",
            ctx.run_id,
            city_cfg.name,
            ensemble_result.std,
        )
        return False

    distribution = fit_normal(ensemble_result)

    # Build bucket boundaries around the market's bucket temperature
    bucket_low = market.bucket_temp - 1.0
    bucket_high = market.bucket_temp + 1.0
    buckets = [bucket_low, market.bucket_temp, bucket_high]

    try:
        bucket_probs = map_to_buckets(distribution, buckets)
    except ValueError as exc:
        logger.warning(
            "[%s] Bucket mapping failed for %s: %s",
            ctx.run_id,
            city_cfg.name,
            exc,
        )
        return False

    # Get the probability for the bucket containing the market temperature
    prob_key = f"{market.bucket_temp}–{bucket_high}°C"
    if market.bucket_temp == int(market.bucket_temp):
        prob_key = f"{int(market.bucket_temp)}–{int(bucket_high)}°C"
    else:
        prob_key = f"{market.bucket_temp}–{bucket_high}°C"

    # Check all buckets for a match
    forecast_prob = None
    for key, prob in bucket_probs.probabilities.items():
        if str(market.bucket_temp) in key:
            forecast_prob = prob
            break

    if forecast_prob is None:
        logger.debug(
            "[%s] No matching bucket for market temp %.1f",
            ctx.run_id,
            market.bucket_temp,
        )
        return False

    # Get market price for YES token
    yes_token_id = market.token_ids.get("Yes")
    if not yes_token_id:
        logger.debug("[%s] No YES token for market %s", ctx.run_id, market.condition_id[:8])
        return False

    try:
        market_price = ctx.clob_wrapper.get_midpoint_price(yes_token_id)
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "[%s] Failed to get market price for %s: %s",
            ctx.run_id,
            market.condition_id[:8],
            exc,
        )
        return False

    # Edge detection
    signal = detect_edge(forecast_prob, market_price, ctx.settings.trading.min_edge)
    if signal is None:
        logger.debug(
            "[%s] No edge for %s: forecast=%.4f market=%.4f",
            ctx.run_id,
            market.condition_id[:8],
            forecast_prob,
            market_price,
        )
        return False

    logger.info(
        "[%s] Edge detected for %s: %s (forecast=%.4f market=%.4f)",
        ctx.run_id,
        market.condition_id[:8],
        signal,
        forecast_prob,
        market_price,
    )

    # Position sizing
    bankroll = ctx.settings.trading.max_daily_exposure  # Use daily limit as proxy bankroll
    pos = size_position_with_exposure(
        forecast_prob,
        market_price,
        bankroll,
        ctx.exposure_tracker,
        settings=ctx.settings,
    )

    if pos.size <= 0:
        logger.info(
            "[%s] Position sized to zero for %s: %s",
            ctx.run_id,
            market.condition_id[:8],
            pos.reason,
        )
        return True  # Signal found but no position

    # Determine side and target price
    side = signal.value
    # For BUY_YES, target slightly above market for fill; for BUY_NO, target slightly below
    if side == "BUY_YES":
        target_price = min(market_price + 0.01, 0.99)
    else:
        target_price = max(market_price - 0.01, 0.01)

    # Place order
    try:
        result = ctx.clob_wrapper.place_limit_order(
            token_id=yes_token_id,
            price=target_price,
            size=pos.size,
            side=side,
        )
        logger.info(
            "[%s] Order result for %s: status=%s size=%.2f",
            ctx.run_id,
            market.condition_id[:8],
            result.status,
            pos.size,
        )

        # Record trade in DB
        trade_id = str(uuid.uuid4())
        queries.insert_trade(
            {
                "id": trade_id,
                "run_id": ctx.run_id,
                "condition_id": market.condition_id,
                "token_id": yes_token_id,
                "side": "BUY" if side == "BUY_YES" else "SELL",
                "price": target_price,
                "size": pos.size,
                "status": result.status,
                "order_id": result.order_id,
            }
        )
        return True
    except Exception as exc:  # noqa: BLE001
        logger.error(
            "[%s] Order placement failed for %s: %s",
            ctx.run_id,
            market.condition_id[:8],
            exc,
        )
        return True  # Signal was found even if order failed


async def run_city_pipeline(
    city_key: str,
    city_cfg: CityConfig,
    ctx: PipelineContext,
) -> PipelineResult:
    """Run the full trading pipeline for a single city.

    Args:
        city_key: Internal city identifier.
        city_cfg: City configuration.
        ctx: Shared pipeline context.

    Returns:
        PipelineResult summarising the outcome.
    """
    result = PipelineResult(city=city_cfg.name, run_id=ctx.run_id)
    logger.info("[%s] Starting pipeline for %s", ctx.run_id, city_cfg.name)

    # Fetch and correct forecasts
    ensemble = await _fetch_and_correct_forecasts(city_key, city_cfg, ctx)
    if ensemble is None:
        result.success = False
        result.error = "Forecast fetch failed"
        return result

    # Record forecasts in DB
    for model_name, forecast in ensemble.model_forecasts.items():
        for date, temp in zip(forecast.dates, forecast.temperatures, strict=False):
            queries.insert_forecast(
                {
                    "run_id": ctx.run_id,
                    "city": city_cfg.name,
                    "model": model_name,
                    "forecast_date": date,
                    "temperature": temp,
                }
            )

    # Find matching markets
    markets = _find_relevant_markets(city_cfg, ctx)
    if not markets:
        logger.info("[%s] No markets found for %s", ctx.run_id, city_cfg.name)
        return result

    logger.info(
        "[%s] Found %d market(s) for %s",
        ctx.run_id,
        len(markets),
        city_cfg.name,
    )

    # Process each market
    for market in markets:
        signal_found = _process_market(market, ensemble, city_cfg, ctx)
        if signal_found:
            result.signals_found += 1
            result.trades_placed += 1

    logger.info(
        "[%s] Completed pipeline for %s: signals=%d trades=%d",
        ctx.run_id,
        city_cfg.name,
        result.signals_found,
        result.trades_placed,
    )
    return result


async def run_pipeline(
    settings: Settings | None = None,
    city_keys: list[str] | None = None,
) -> list[PipelineResult]:
    """Run the full trading pipeline for all (or selected) cities.

    Each city is processed independently; a failure in one city does not
    affect the others.

    Args:
        settings: Optional Settings override. If None, loads from config.
        city_keys: Optional list of city keys to process. If None, processes
            all active cities from configuration.

    Returns:
        List of PipelineResult, one per city attempted.
    """
    if settings is None:
        settings = get_settings()

    from weather_forecast.config import get_cities

    all_cities = get_cities()
    if city_keys is not None:
        cities = {k: v for k, v in all_cities.items() if k in city_keys and v.active}
    else:
        cities = {k: v for k, v in all_cities.items() if v.active}

    if not cities:
        logger.warning("No active cities configured")
        return []

    run_id = str(uuid.uuid4())
    logger.info("[%s] Starting pipeline run for %d city(s)", run_id, len(cities))

    # Record the run
    queries.insert_run({"id": run_id, "status": "running"})

    # Build shared context
    clob_wrapper = ClobClientWrapper(settings)
    gamma_client = GammaClient(min_liquidity=settings.trading.min_liquidity)
    exposure_tracker = DailyExposureTracker(settings.trading.max_daily_exposure)

    async with httpx.AsyncClient(timeout=30.0) as http_client:
        ctx = PipelineContext(
            run_id=run_id,
            settings=settings,
            http_client=http_client,
            clob_wrapper=clob_wrapper,
            gamma_client=gamma_client,
            exposure_tracker=exposure_tracker,
        )

        results: list[PipelineResult] = []
        for city_key, city_cfg in cities.items():
            try:
                result = await run_city_pipeline(city_key, city_cfg, ctx)
                results.append(result)
            except Exception as exc:  # noqa: BLE001
                logger.exception("[%s] Unhandled error in %s pipeline", run_id, city_cfg.name)
                results.append(
                    PipelineResult(
                        city=city_cfg.name,
                        run_id=run_id,
                        success=False,
                        error=str(exc),
                    )
                )

    # Update run status
    all_success = all(r.success for r in results)
    queries.update_run_status(
        run_id,
        "completed" if all_success else "failed",
        error=None
        if all_success
        else "; ".join(f"{r.city}: {r.error}" for r in results if not r.success),
    )

    total_signals = sum(r.signals_found for r in results)
    total_trades = sum(r.trades_placed for r in results)
    logger.info(
        "[%s] Pipeline run complete: %d cities, %d signals, %d trades",
        run_id,
        len(results),
        total_signals,
        total_trades,
    )

    return results
