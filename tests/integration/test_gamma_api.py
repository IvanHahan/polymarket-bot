"""Integration tests for the Polymarket Gamma API client.

These tests hit the real Gamma API to verify that market discovery and
parsing work against live data.  All tests are read-only — no orders are
placed.
"""

from __future__ import annotations

import pytest

from weather_forecast.fetcher.gamma import GAMMA_API_BASE, GammaAPIError, GammaClient
from weather_forecast.models.market import Market, MarketList

from .conftest import skip_if_unreachable


@pytest.mark.integration
def test_fetch_weather_markets_returns_at_least_one_market() -> None:
    """``fetch_weather_markets`` should return at least one weather market."""
    skip_if_unreachable(GAMMA_API_BASE, timeout=10.0)

    client = GammaClient(min_liquidity=0.0)
    markets = client.fetch_weather_markets(limit=20, use_cache=False)

    assert isinstance(markets, MarketList)
    assert len(markets) >= 1, "Expected at least one weather market from Gamma API"


@pytest.mark.integration
def test_markets_have_required_fields() -> None:
    """Each returned market must contain the required core fields."""
    skip_if_unreachable(GAMMA_API_BASE, timeout=10.0)

    client = GammaClient(min_liquidity=0.0)
    markets = client.fetch_weather_markets(limit=20, use_cache=False)

    assert len(markets) >= 1

    for market in markets:
        assert isinstance(market, Market)
        assert market.condition_id, "Market missing condition_id"
        assert market.question, "Market missing question text"
        assert isinstance(market.token_ids, dict), "Market token_ids should be a dict"
