"""Integration test: Gamma London settlement resolves to EGLC."""

from __future__ import annotations

import pytest

from weather_forecast.fetcher.gamma import GAMMA_API_BASE, GammaClient

from .conftest import skip_if_unreachable


@pytest.mark.integration
def test_london_event_settlement_is_eglc() -> None:
    """Live Gamma rules for London must reference City Airport (EGLC)."""
    skip_if_unreachable(GAMMA_API_BASE, timeout=10.0)

    client = GammaClient(min_liquidity=0.0)
    events = client.fetch_weather_events(limit=200, use_cache=False)

    london_events = [e for e in events if e.city == "London" and e.settlement is not None]
    assert london_events, "Expected at least one London event with settlement metadata"

    icaos = {e.settlement.icao for e in london_events if e.settlement is not None}
    assert icaos == {"EGLC"}, f"Unexpected London settlement ICAO(s): {icaos}"
