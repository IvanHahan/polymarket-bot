"""Regression coverage for historical replay timing and settlement."""

from datetime import UTC, datetime, timedelta

import httpx
import pytest
from scipy.stats import norm

from weather_forecast.fetcher.historical_markets import HistoricalMarket, get_recent_trades
from weather_forecast.historical_backtest import settlement_bucket_probability, simulate_trade
from weather_forecast.models.market import BucketKind


def test_trade_cutoff_and_cursor() -> None:
    """Use the newest eligible trade per outcome across cursor pages."""
    decision = datetime(2026, 11, 17, 18, tzinfo=UTC)
    ts = int(decision.timestamp())

    def respond(request: httpx.Request) -> httpx.Response:
        assert request.url.params["condition_id"] == "condition"
        second = request.url.params.get("cursor") == "next"
        trades = (
            [("yes", ts - 60, 0.35), ("no", ts - 601, 0.60)]
            if second
            else [("yes", ts + 1, 0.75), ("yes", ts, 0.40)]
        )
        return httpx.Response(
            200,
            json={
                "data": [
                    {"token_id": token, "timestamp": timestamp, "price": price}
                    for token, timestamp, price in trades
                ],
                "pagination": {"next_cursor": None if second else "next"},
            },
        )

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        quotes = get_recent_trades(client, "condition", decision, timedelta(minutes=10))

    assert set(quotes) == {"yes"}
    assert quotes["yes"].price == 0.40


def test_resolution_requires_confirmed_binary_winner() -> None:
    """A closed market with ambiguous or unconfirmed prices cannot be scored."""
    market = HistoricalMarket.model_validate(
        {
            "conditionId": "condition",
            "question": "Weather question",
            "endDate": "2026-11-18T12:00:00Z",
            "closed": True,
            "umaResolutionStatus": "resolved",
            "outcomes": '["No","Yes"]',
            "outcomePrices": '["1","0"]',
            "clobTokenIds": '["no","yes"]',
        }
    )
    assert market.tokens_and_winner() == ({"No": "no", "Yes": "yes"}, "No")
    assert market.model_copy(update={"outcome_prices": [0.5, 0.5]}).tokens_and_winner() is None
    assert market.model_copy(update={"resolution_status": "proposed"}).tokens_and_winner() is None


@pytest.mark.parametrize(("winner", "pnl"), [("Yes", 0.56782), ("No", -0.43218)])
def test_one_share_pnl_includes_adverse_price_and_fee(winner: str, pnl: float) -> None:
    """Settlement pays a dollar on wins and always charges the modeled entry costs."""
    decision = datetime(2026, 11, 17, 18, tzinfo=UTC)
    trade = simulate_trade(
        condition_id="condition",
        forecast_run=decision - timedelta(hours=12),
        decision=decision,
        token_id="yes",
        timestamp=int(decision.timestamp()),
        side="Yes",
        probability=0.7,
        price=0.4,
        winner=winner,
        fee_rate=0.05,
        price_penalty=0.02,
        min_edge=0.08,
    )
    assert trade is not None
    assert trade.entry_price == pytest.approx(0.42)
    assert trade.pnl == pytest.approx(pnl)


def test_archived_run_covers_complete_dst_day() -> None:
    """Use 23 UTC observations for the spring-forward day in London."""
    from zoneinfo import ZoneInfo

    from weather_forecast.fetcher.historical_markets import get_archived_temperatures

    target = datetime(2026, 3, 29, tzinfo=UTC)
    run = target - timedelta(days=1)

    def respond(request: httpx.Request) -> httpx.Response:
        assert request.url.params["run"] == "2026-03-28T00:00"
        return httpx.Response(
            200,
            json={
                "hourly": {
                    "time": [(target + timedelta(hours=h)).isoformat() for h in range(24)],
                    "temperature_2m": list(range(24)),
                }
            },
        )

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        result = get_archived_temperatures(
            client,
            lat=51.5,
            lon=0.05,
            model="ecmwf_ifs",
            run=run,
            target=target.date(),
            timezone=ZoneInfo("Europe/London"),
        )

    assert result == list(range(23))


@pytest.mark.parametrize(
    ("kind", "rounded", "lower", "upper"),
    [
        (BucketKind.EXACT, True, 13.5, 14.5),
        (BucketKind.AT_MOST, True, float("-inf"), 14.5),
        (BucketKind.AT_LEAST, True, 13.5, float("inf")),
        (BucketKind.BELOW, True, float("-inf"), 13.5),
        (BucketKind.ABOVE, True, 14.5, float("inf")),
        (BucketKind.EXACT, False, 14.0, 15.0),
    ],
)
def test_settlement_bucket_boundaries(
    kind: BucketKind, rounded: bool, lower: float, upper: float
) -> None:
    """Use the rule's continuous boundaries for exact buckets and tails."""
    distribution = norm(loc=14.0, scale=1.0)
    expected = round(float(distribution.cdf(upper) - distribution.cdf(lower)), 4)
    assert settlement_bucket_probability(
        distribution, 14.0, kind, rounds_to_nearest=rounded
    ) == pytest.approx(expected)


def test_production_replay_fetches_configured_models_and_uses_shared_scorer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Feed all three archives and recent executions to the live market scorer."""
    from argparse import Namespace
    from datetime import date, time
    from zoneinfo import ZoneInfo

    from weather_forecast import historical_backtest
    from weather_forecast.fetcher.historical_markets import HistoricalEvent, TradePrint

    target = date(2026, 11, 18)
    decision = datetime(2026, 11, 17, 18, tzinfo=UTC)
    event = HistoricalEvent.model_validate(
        {
            "slug": "highest-temperature-in-london-on-november-18-2026",
            "markets": [
                {
                    "conditionId": "condition",
                    "question": "Will the highest temperature in London be 18°C on November 18?",
                    "description": "The value is rounded to the nearest whole degree.",
                    "endDate": "2026-11-18T12:00:00Z",
                    "acceptingOrdersTimestamp": "2026-11-16T00:00:00Z",
                    "closed": True,
                    "umaResolutionStatus": "resolved",
                    "outcomes": ["Yes", "No"],
                    "outcomePrices": [0, 1],
                    "clobTokenIds": ["yes", "no"],
                }
            ],
        }
    )
    models = set()

    def archive(
        _client: httpx.Client,
        *,
        lat: float,
        lon: float,
        model: str,
        run: datetime,
        target: date,
        timezone: ZoneInfo,
    ) -> list[float]:
        assert decision - run >= timedelta(hours=8)
        models.add(model)
        return [14.0] * 24

    timestamp = int((decision - timedelta(minutes=15)).timestamp())
    monkeypatch.setattr(historical_backtest, "get_event", lambda *_: event)
    monkeypatch.setattr(historical_backtest, "get_archived_temperatures", archive)
    monkeypatch.setattr(
        historical_backtest,
        "iter_trade_history",
        lambda *_: iter(
            [
                TradePrint(
                    token_id="yes",
                    timestamp=timestamp,
                    price=0.35,
                    size=50,
                    side="BUY",
                    outcome="Yes",
                ),
                TradePrint(
                    token_id="no",
                    timestamp=timestamp,
                    price=0.65,
                    size=50,
                    side="BUY",
                    outcome="No",
                ),
            ]
        ),
    )
    args = Namespace(
        city="london",
        start=target,
        end=target,
        latitude=51.5053,
        longitude=0.0553,
        fee_rate=0.05,
        min_edge=0.05,
        min_std=1.0,
        decision_time=time(18),
        publication_lag=8,
        metric="high",
        max_trade_age=120,
        price_penalty=0.02,
    )
    with httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(500))) as client:
        result = historical_backtest.replay_production_scoring(
            client, args, ZoneInfo("Europe/London")
        )

    assert models == {"ecmwf_ifs", "gfs_seamless", "best_match"}
    assert result.coverage["complete_ensembles"] == 1
    assert [trade.side for trade in result.trades] == ["No"]
    assert result.trades[0].entry_price == pytest.approx(0.67)


def test_archive_counts_unavailable_model_run_as_missing() -> None:
    """Treat Open-Meteo's specific missing-run response as an archive gap."""
    from zoneinfo import ZoneInfo

    from weather_forecast.fetcher.historical_markets import get_archived_temperatures

    run = datetime(2026, 9, 19, tzinfo=UTC)
    response_body = {
        "error": True,
        "reason": "The requested model run is not available. Model: dwd_icon_d2_native",
    }
    with httpx.Client(
        transport=httpx.MockTransport(lambda _: httpx.Response(400, json=response_body))
    ) as client:
        result = get_archived_temperatures(
            client,
            lat=40.494,
            lon=-3.567,
            model="best_match",
            run=run,
            target=(run + timedelta(days=1)).date(),
            timezone=ZoneInfo("Europe/Madrid"),
        )

    assert result == []
