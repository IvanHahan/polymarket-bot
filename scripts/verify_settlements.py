#!/usr/bin/env python3
"""Compare Polymarket settlement ICAO codes against the local registry.

Usage::

    python scripts/verify_settlements.py
"""

from __future__ import annotations

import sys

from weather_forecast.fetcher.gamma import GammaClient
from weather_forecast.fetcher.station_registry import lookup_icao


def main() -> int:
    """Fetch Gamma weather events and print settlement verification rows."""
    client = GammaClient(min_liquidity=0.0)
    events = client.fetch_weather_events(limit=200, use_cache=False)

    seen: set[str] = set()
    mismatches = 0
    print(f"{'City':<20} {'ICAO':<6} {'NOAA mapped':<12} {'Liquidity':>10}")
    print("-" * 52)

    for event in sorted(events, key=lambda e: e.liquidity, reverse=True):
        if event.city is None or event.city in seen:
            continue
        seen.add(event.city)
        icao = event.settlement.icao if event.settlement else "—"
        mapped = "yes" if (event.settlement and lookup_icao(event.settlement.icao)) else "NO"
        if mapped == "NO" and event.settlement is not None:
            mismatches += 1
        print(f"{event.city:<20} {icao:<6} {mapped:<12} {event.liquidity:>10.0f}")

    print(f"\nUnique cities: {len(seen)} | Unmapped with ICAO: {mismatches}")
    return 1 if mismatches else 0


if __name__ == "__main__":
    sys.exit(main())
