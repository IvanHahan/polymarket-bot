"""Regression coverage for historical replay timing and settlement."""

from datetime import UTC, datetime, timedelta

import httpx
import pytest

from weather_forecast.fetcher.historical_markets import HistoricalMarket, get_recent_trades
from weather_forecast.historical_backtest import simulate_trade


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
