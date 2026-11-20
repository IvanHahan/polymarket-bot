"""Historical weather-market replay invoked by scripts/backtest.py."""

from __future__ import annotations

import argparse
from collections import Counter
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import httpx
from loguru import logger
from pydantic import BaseModel

from weather_forecast.config import get_settings
from weather_forecast.engine.edge import has_net_edge
from weather_forecast.engine.ensemble import compute_ensemble
from weather_forecast.engine.fees import compute_taker_fee
from weather_forecast.engine.probabilities import fit_normal, probability_for_bucket
from weather_forecast.fetcher.historical_markets import (
    get_archived_temperatures,
    get_event,
    get_recent_trades,
)
from weather_forecast.models.forecast import EnsembleForecast, Forecast
from weather_forecast.models.market import TempMetric, parse_question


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
            yes = probability_for_bucket(distribution, parsed.bucket_temp, parsed.bucket_kind)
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
            report = replay(client, args, zone)
    except (httpx.HTTPError, ValueError) as exc:
        logger.error("Historical replay failed: {}", exc)
        return 1
    output = report.model_dump_json(indent=2)
    if args.output:
        args.output.write_text(output + "\n", encoding="utf-8")
    print(output)
    return 0
