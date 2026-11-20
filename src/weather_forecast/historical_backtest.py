"""Historical weather-market replay invoked by scripts/backtest.py."""

from __future__ import annotations

import argparse
import asyncio
from collections import Counter
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import httpx
from loguru import logger
from pydantic import BaseModel

from weather_forecast.city_registry import CityRecord, CityRegistry, StationRecord
from weather_forecast.config import get_settings
from weather_forecast.engine.edge import has_net_edge
from weather_forecast.engine.ensemble import compute_ensemble
from weather_forecast.engine.fees import compute_taker_fee
from weather_forecast.engine.probabilities import (
    FrozenDistribution,
    fit_normal,
    probability_for_bucket,
)
from weather_forecast.fetcher.historical_markets import (
    HistoricalMarket,
    TradePrint,
    get_archived_temperatures,
    get_event,
    get_recent_trades,
    iter_trade_history,
)
from weather_forecast.fetcher.open_meteo import OpenMeteoClient
from weather_forecast.models.forecast import EnsembleForecast, Forecast
from weather_forecast.models.market import BucketKind, Market, TempMetric, parse_question
from weather_forecast.strategies.opportunity_ranker import (
    ScoredOpportunity,
    compute_emission_cap,
    sort_opportunities,
)
from weather_forecast.strategies.weather_strategy import WeatherStrategy, WeatherStrategyConfig

_ARCHIVE_MODELS = {"ecmwf": "ecmwf_ifs", "gfs": "gfs_seamless", "best_match": "best_match"}


class SimulatedTrade(BaseModel):
    """Settlement result for one share acquired at a modeled entry price."""

    condition_id: str
    forecast_run: datetime
    decision_time: datetime
    token_id: str
    trade_time: datetime
    side: str
    probability: float
    trade_price: float
    entry_price: float
    fee: float
    won: bool
    pnl: float


class ReplayReport(BaseModel):
    """Coverage and per-share settlement P&L for historical simulations."""

    city: str
    start: date
    end: date
    latitude: float
    longitude: float
    metric: TempMetric
    min_std: float
    decision_local: time
    timezone: str
    forecast_model: str
    publication_lag_hours: float
    fee_rate: float
    price_penalty: float
    max_trade_age_minutes: int
    min_edge: float
    coverage: dict[str, int]
    total_pnl: float
    trades: list[SimulatedTrade]
    forecast_models: list[str] = []
    limitations: list[str] = []


def settlement_bucket_probability(
    distribution: FrozenDistribution,
    temperature: float,
    kind: BucketKind,
    *,
    rounds_to_nearest: bool,
) -> float:
    """Evaluate the contract on the pre-rounding temperature axis.

    A rule that rounds to the nearest whole degree (with halves rounded
    up) shifts every integer category boundary down by half a degree.
    """
    lower_bound = temperature - 0.5 if rounds_to_nearest else temperature
    return probability_for_bucket(distribution, lower_bound, kind)


def simulate_trade(
    *,
    condition_id: str,
    forecast_run: datetime,
    decision: datetime,
    token_id: str,
    timestamp: int,
    side: str,
    probability: float,
    price: float,
    winner: str,
    fee_rate: float,
    price_penalty: float,
    min_edge: float,
) -> SimulatedTrade | None:
    """Apply adverse price movement and fees before selecting a contract."""
    entry = price + price_penalty
    if not 0 < entry < 1 or not has_net_edge(probability, entry, min_edge, fee_rate):
        return None
    fee = compute_taker_fee(1.0, entry, fee_rate)
    won = side == winner
    return SimulatedTrade(
        condition_id=condition_id,
        forecast_run=forecast_run,
        decision_time=decision,
        token_id=token_id,
        trade_time=datetime.fromtimestamp(timestamp, UTC),
        side=side,
        probability=probability,
        trade_price=price,
        entry_price=entry,
        fee=fee,
        won=won,
        pnl=float(won) - entry - fee,
    )


class HistoricalPricing:
    """Adapt historical executions to the production scorer's pricing interface."""

    def __init__(
        self, prints: list[TradePrint], decision: datetime, max_age: int, penalty: float
    ) -> None:
        self.prints = prints
        self.decision = decision.timestamp()
        self.penalty = penalty
        self.latest: dict[str, TradePrint] = {}
        for trade in prints:
            if self.decision - trade.timestamp <= max_age * 60:
                self.latest.setdefault(trade.token_id, trade)

    def get_best_ask(self, token_id: str) -> float | None:
        """Estimate the ask from a recent print and an adverse price adjustment."""
        quote = self.latest.get(token_id)
        return quote.price + self.penalty if quote is not None else None

    def get_midpoint_price(self, token_id: str) -> None:
        """Historical prints cannot reconstruct a historical midpoint."""

    def get_buy_fill_price(self, token_id: str, usdc: float) -> None:
        """Historical prints cannot establish book depth."""

    def get_recent_buy_usdc(
        self,
        condition_id: str,
        outcome: str,
        *,
        near_price: float,
        window_seconds: float,
        price_band: float,
    ) -> float:
        """Sum observed buy prints inside the production activity window."""
        return sum(
            trade.size * trade.price
            for trade in self.prints
            if trade.side.upper() == "BUY"
            and trade.outcome.upper() == outcome
            and trade.timestamp >= self.decision - window_seconds
            and abs(trade.price - near_price) <= price_band
        )


def _no_archived_residual(_city: str, _models: list[str], _metric: TempMetric) -> None:
    """Keep present-day bias records out of historical scoring."""


async def _score_historical_market(
    strategy: WeatherStrategy,
    cfg: WeatherStrategyConfig,
    ensemble: EnsembleForecast,
    city: CityRecord,
    raw: HistoricalMarket,
    target: date,
    tokens: dict[str, str],
    pricing: HistoricalPricing,
    rounds_to_nearest: bool,
) -> ScoredOpportunity | None:
    parsed = parse_question(raw.question)
    market = Market(
        condition_id=raw.condition_id,
        question=raw.question,
        city=city.name,
        bucket_temp=parsed.bucket_temp,
        bucket_kind=parsed.bucket_kind,
        metric=parsed.metric,
        token_ids=tokens,
        liquidity=cfg.min_liquidity,
        expiration_date=datetime.combine(target, time.min, UTC),
    )
    return await strategy._build_scored_opportunity(
        market,
        ensemble,
        city.name,
        city,
        "historical",
        pricing,
        residual_std_loader=_no_archived_residual,
        bucket_offset=-0.5 if rounds_to_nearest else 0.0,
    )


def replay_production_scoring(
    client: httpx.Client, args: argparse.Namespace, zone: ZoneInfo
) -> ReplayReport:
    """Replay the production scorer on archived forecasts and proxy asks."""
    return asyncio.run(_replay_production_scoring(client, args, zone))


async def _replay_production_scoring(
    client: httpx.Client, args: argparse.Namespace, zone: ZoneInfo
) -> ReplayReport:
    settings = get_settings()
    cfg = settings.weather_strategy.model_copy(
        update={
            "min_edge": args.min_edge,
            "ensemble_min_std": args.min_std,
            "taker_fee_rate": args.fee_rate,
        }
    )
    models = list(cfg.model_weights) or list(_ARCHIVE_MODELS)
    city = CityRecord(
        name=args.city,
        lat=args.latitude,
        lon=args.longitude,
        active=True,
        station=StationRecord(icao="archive", name="Historical coordinates", id="archive"),
    )
    strategy = WeatherStrategy(CityRegistry({args.city: city}), OpenMeteoClient(), cfg)
    metric = TempMetric(args.metric)
    counts: Counter[str] = Counter()
    trades: list[SimulatedTrade] = []
    for day_offset in range((args.end - args.start).days + 1):
        target = args.start + timedelta(days=day_offset)
        counts["days_requested"] += 1
        decision = datetime.combine(
            target - timedelta(days=1), args.decision_time, zone
        ).astimezone(UTC)
        available_by = decision - timedelta(hours=args.publication_lag)
        run = available_by.replace(hour=available_by.hour // 12 * 12, minute=0, second=0)
        slug = f"{metric}est-temperature-in-{args.city}-on-{target:%B}".lower()
        event = get_event(client, f"{slug}-{target.day}-{target.year}")
        if event is None:
            counts["event_missing"] += 1
            continue
        counts["events_found"] += 1
        counts["markets_found"] += len(event.markets)
        forecasts = {}
        for model in models:
            archive_model = _ARCHIVE_MODELS.get(model)
            if archive_model is None:
                counts[f"forecast_missing_{model}"] += 1
                continue
            temperatures = get_archived_temperatures(
                client,
                lat=city.lat,
                lon=city.lon,
                model=archive_model,
                run=run,
                target=target,
                timezone=zone,
            )
            if not temperatures:
                counts[f"forecast_missing_{model}"] += 1
                continue
            counts[f"forecast_available_{model}"] += 1
            extreme = max(temperatures) if metric is TempMetric.HIGH else min(temperatures)
            forecasts[model] = Forecast(
                city=city.name,
                lat=city.lat,
                lon=city.lon,
                model_name=model,
                temperatures=[extreme],
                dates=[target.isoformat()],
                metric=metric,
                timestamp=run,
            )
        if len(forecasts) != len(models):
            counts["ensemble_incomplete"] += 1
            continue
        counts["complete_ensembles"] += 1
        ensemble = EnsembleForecast(
            city=city.name,
            lat=city.lat,
            lon=city.lon,
            metric=metric,
            model_forecasts=forecasts,
        )
        scored: list[ScoredOpportunity] = []
        trade_by_condition: dict[str, SimulatedTrade] = {}
        lookback = timedelta(minutes=max(args.max_trade_age, cfg.recent_trade_window_hours * 60))
        for raw in event.markets:
            settlement = raw.tokens_and_winner()
            if settlement is None or "°C" not in raw.question.upper():
                counts["unresolved_or_unsupported"] += 1
                continue
            if (
                raw.accepting_orders_at is None
                or not raw.accepting_orders_at <= decision < raw.end_date
            ):
                counts["market_unavailable"] += 1
                continue
            tokens, winner = settlement
            prints = list(iter_trade_history(client, raw.condition_id, decision, lookback))
            pricing = HistoricalPricing(prints, decision, args.max_trade_age, args.price_penalty)
            if tokens["Yes"] not in pricing.latest:
                counts["missing_yes_price"] += 1
                continue
            counts["markets_with_yes_price"] += 1
            rules = " ".join((raw.description or "").casefold().split())
            opportunity = await _score_historical_market(
                strategy,
                cfg,
                ensemble,
                city,
                raw,
                target,
                tokens,
                pricing,
                "rounded to the nearest whole degree" in rules,
            )
            if opportunity is None:
                counts["scorer_rejected"] += 1
                continue
            score_price = opportunity.side_price
            quote = pricing.latest[opportunity.token_id]
            side = "Yes" if opportunity.side == "BUY_YES" else "No"
            fee = compute_taker_fee(1.0, score_price, cfg.taker_fee_rate)
            won = side == winner
            scored.append(opportunity)
            trade_by_condition[raw.condition_id] = SimulatedTrade(
                condition_id=raw.condition_id,
                forecast_run=run,
                decision_time=decision,
                token_id=opportunity.token_id,
                trade_time=datetime.fromtimestamp(quote.timestamp, UTC),
                side=side,
                probability=opportunity.side_prob,
                trade_price=quote.price,
                entry_price=score_price,
                fee=fee,
                won=won,
                pnl=float(won) - score_price - fee,
            )
        cap = compute_emission_cap(
            candidate_count=len(scored),
            max_signals_per_run=cfg.max_signals_per_run,
            max_open_positions=settings.trading.max_open_positions,
            open_position_count=0,
        )
        counts["scored_opportunities"] += len(scored)
        trades.extend(
            trade_by_condition[item.market.condition_id]
            for item in sort_opportunities(scored)[:cap]
        )
    counts["simulated_trades"] = len(trades)
    return ReplayReport(
        city=args.city,
        start=args.start,
        end=args.end,
        latitude=args.latitude,
        longitude=args.longitude,
        metric=metric,
        min_std=args.min_std,
        decision_local=args.decision_time,
        timezone=zone.key,
        forecast_model="production-weighted",
        forecast_models=models,
        publication_lag_hours=args.publication_lag,
        fee_rate=args.fee_rate,
        price_penalty=args.price_penalty,
        max_trade_age_minutes=args.max_trade_age,
        min_edge=args.min_edge,
        coverage=dict(counts),
        total_pnl=sum(t.pnl for t in trades),
        trades=trades,
        limitations=[
            "Point-in-time station bias history is unavailable. Forecasts are uncorrected and the require-bias gate is bypassed.",
            "Trade prints approximate asks. The fill-depth gate rejects markets if enabled.",
            "Historical book liquidity is unavailable. Candidates share the configured minimum liquidity value.",
            "Rank and signal cap apply per city-day with an empty portfolio. P&L assumes one share per entry.",
            "Forecast publication lag is estimated. Archived Best Match may differ from the live response.",
        ],
    )


def replay(client: httpx.Client, args: argparse.Namespace, zone: ZoneInfo) -> ReplayReport:
    """Replay each day and report skipped data separately from absent signals."""
    counts: Counter[str] = Counter()
    trades: list[SimulatedTrade] = []
    for day_offset in range((args.end - args.start).days + 1):
        target = args.start + timedelta(days=day_offset)
        counts["days_requested"] += 1
        prior_day = target - timedelta(days=1)
        decision = datetime.combine(prior_day, args.decision_time, zone).astimezone(UTC)
        latest_run = decision - timedelta(hours=args.publication_lag)
        run = latest_run.replace(hour=latest_run.hour // 12 * 12, minute=0, second=0)
        day_slug = f"{target:%B}".lower() + f"-{target.day}-{target.year}"
        slug = f"{args.metric}est-temperature-in-{args.city}-on-{day_slug}"
        # "highest" and "lowest" are the Gamma slug prefixes.
        event = get_event(client, slug)
        if event is None:
            counts["event_missing"] += 1
            continue
        counts["events_found"] += 1
        counts["markets_found"] += len(event.markets)
        temperatures = get_archived_temperatures(
            client,
            lat=args.latitude,
            lon=args.longitude,
            model=args.model,
            run=run,
            target=target,
            timezone=zone,
        )
        if not temperatures:
            counts["forecast_missing"] += len(event.markets)
            continue
        metric = TempMetric(args.metric)
        extreme = max(temperatures) if metric is TempMetric.HIGH else min(temperatures)
        forecast = Forecast(
            city=args.city,
            lat=args.latitude,
            lon=args.longitude,
            model_name=args.model,
            temperatures=[extreme],
            dates=[target.isoformat()],
            metric=metric,
        )
        ensemble = EnsembleForecast(
            city=args.city,
            lat=args.latitude,
            lon=args.longitude,
            model_forecasts={args.model: forecast},
            metric=metric,
        )
        distribution = fit_normal(compute_ensemble(ensemble), min_std=args.min_std)
        for market in event.markets:
            settlement = market.tokens_and_winner()
            parsed = parse_question(market.question)
            if settlement is None:
                counts["unresolved_or_invalid"] += 1
                continue
            if parsed.bucket_temp is None or "°C" not in market.question.upper():
                counts["unsupported_bucket"] += 1
                continue
            if (
                market.accepting_orders_at is None
                or not market.accepting_orders_at <= decision < market.end_date
            ):
                counts["market_unavailable"] += 1
                continue
            tokens, winner = settlement
            prices = get_recent_trades(
                client, market.condition_id, decision, timedelta(minutes=args.max_trade_age)
            )
            rules = " ".join((market.description or "").casefold().split())
            rounds_to_nearest = "rounded to the nearest whole degree" in rules
            if rounds_to_nearest:
                counts["markets_using_nearest_degree"] += 1
            else:
                counts["markets_using_existing_boundaries"] += 1
            yes = settlement_bucket_probability(
                distribution,
                parsed.bucket_temp,
                parsed.bucket_kind,
                rounds_to_nearest=rounds_to_nearest,
            )
            candidates = []
            for side, probability in (("Yes", yes), ("No", 1 - yes)):
                if (quote := prices.get(tokens[side])) is None:
                    continue
                trade = simulate_trade(
                    condition_id=market.condition_id,
                    forecast_run=run,
                    decision=decision,
                    token_id=tokens[side],
                    timestamp=quote.timestamp,
                    side=side,
                    probability=probability,
                    price=quote.price,
                    winner=winner,
                    fee_rate=args.fee_rate,
                    price_penalty=args.price_penalty,
                    min_edge=args.min_edge,
                )
                if trade is not None:
                    candidates.append(trade)
            if not any(token in prices for token in tokens.values()):
                counts["no_recent_trade"] += 1
                continue
            counts["markets_with_prices"] += 1
            if candidates:
                trades.append(
                    max(candidates, key=lambda item: item.probability - item.entry_price - item.fee)
                )
            else:
                counts["no_edge"] += 1
    counts["simulated_trades"] = len(trades)
    return ReplayReport(
        city=args.city,
        start=args.start,
        end=args.end,
        latitude=args.latitude,
        longitude=args.longitude,
        metric=TempMetric(args.metric),
        min_std=args.min_std,
        decision_local=args.decision_time,
        timezone=zone.key,
        forecast_model=args.model,
        publication_lag_hours=args.publication_lag,
        fee_rate=args.fee_rate,
        price_penalty=args.price_penalty,
        max_trade_age_minutes=args.max_trade_age,
        min_edge=args.min_edge,
        coverage=dict(counts),
        total_pnl=sum(item.pnl for item in trades),
        trades=trades,
    )


def main(argv: list[str]) -> int:
    """Parse historical replay options and print or save its JSON report."""
    parser = argparse.ArgumentParser(
        description="Replay Celsius weather markets using public trades"
    )
    parser.add_argument("--city", required=True, help="City component of the Gamma event slug")
    parser.add_argument("--start", required=True, type=date.fromisoformat)
    parser.add_argument("--end", required=True, type=date.fromisoformat)
    parser.add_argument("--latitude", required=True, type=float, help="Settlement station latitude")
    parser.add_argument(
        "--longitude", required=True, type=float, help="Settlement station longitude"
    )
    parser.add_argument("--timezone", required=True, help="Settlement station IANA time zone")
    parser.add_argument(
        "--fee-rate", required=True, type=float, help="Assumed historical taker rate"
    )
    parser.add_argument("--metric", choices=list(TempMetric), default=TempMetric.HIGH)
    parser.add_argument("--model", default="ecmwf_ifs", help="Archived model with 00Z/12Z runs")
    parser.add_argument("--decision-time", type=time.fromisoformat, default=time(18))
    parser.add_argument("--publication-lag", type=float, default=8)
    parser.add_argument("--max-trade-age", type=int, default=120, help="Minutes")
    parser.add_argument("--price-penalty", type=float, default=0.02, help="Dollars per share")
    parser.add_argument("--min-edge", type=float, help="Defaults to the weather strategy setting")
    parser.add_argument(
        "--min-std", type=float, help="Defaults to the weather strategy sigma floor"
    )
    parser.add_argument(
        "--production-scoring",
        action="store_true",
        help="Use the configured archived ensemble and the production scorer",
    )
    parser.add_argument("--output", type=Path)
    args = parser.parse_args(argv)
    strategy = get_settings().weather_strategy
    if args.min_edge is None:
        args.min_edge = strategy.min_edge
    if args.min_std is None:
        args.min_std = strategy.ensemble_min_std
    if (
        args.end < args.start
        or args.decision_time.tzinfo is not None
        or not -90 <= args.latitude <= 90
        or not -180 <= args.longitude <= 180
        or not 0 <= args.fee_rate <= 1
        or not 0 <= args.price_penalty < 1
        or not 0 <= args.min_edge < 1
        or not 0 < args.min_std < float("inf")
        or not 0 < args.publication_lag <= 48
        or args.max_trade_age <= 0
    ):
        parser.error("Check date order, local decision time, coordinates, and numeric ranges")
    try:
        zone = ZoneInfo(args.timezone)
    except ZoneInfoNotFoundError:
        parser.error(f"Unknown time zone: {args.timezone}")
    try:
        with httpx.Client(timeout=30.0) as client:
            runner = replay_production_scoring if args.production_scoring else replay
            report = runner(client, args, zone)
    except (httpx.HTTPError, ValueError) as exc:
        logger.error("Historical replay failed: {}", exc)
        return 1
    output = report.model_dump_json(indent=2)
    if args.output:
        args.output.write_text(output + "\n", encoding="utf-8")
    print(output)
    return 0
