"""Unit tests for Gamma weather event parsing."""

from __future__ import annotations

import json
from pathlib import Path

from weather_forecast.fetcher.gamma import GammaClient

_FIXTURE = Path(__file__).resolve().parents[2] / "fixtures" / "gamma" / "london_high_temp.json"


class TestGammaWeatherEvents:
    def test_events_from_response(self) -> None:
        raw = [json.loads(_FIXTURE.read_text())]
        client = GammaClient(min_liquidity=0.0)
        events = client._events_from_response(raw)
        assert len(events) == 1
        event = events[0]
        assert event.city == "London"
        assert event.settlement is not None
        assert event.settlement.icao == "EGLC"
        assert len(event.markets) == 1
        assert event.liquidity == 1200.0
