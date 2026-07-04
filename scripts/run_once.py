#!/usr/bin/env python3
"""Run a single pipeline cycle against the configured database, then exit.

Boots **no scheduler**: one fetch -> bias -> ensemble -> probabilities ->
markets -> edge -> sizing -> trade cycle runs once (dry-run by default, per
``DRY_RUN``) and the process exits. Intended for manual / smoke-test use, e.g.::

    docker compose exec bot python scripts/run_once.py

This is the one-shot counterpart to the long-running
``python -m weather_forecast`` (which schedules a cycle every 6h via
APScheduler and blocks). Useful for the T-036 compose smoke test and for
operators who want to force a cycle outside the cron windows.
"""

from __future__ import annotations

import asyncio
import logging
import sys

# Allow import of ``weather_forecast`` when running from repo root.
sys.path.insert(0, "src")

from weather_forecast.strategies import WeatherStrategy


def main() -> int:
    """Run one strategy cycle and return the exit code.

    Returns:
        ``0`` (per-city failures are logged by the strategy and do not abort
        the process; the strategy is designed so one city's failure does not
        fail the run — see ``AGENTS.md`` -> "One-city failure").
    """
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    strategy = WeatherStrategy()
    asyncio.run(strategy.run_cities())
    return 0


if __name__ == "__main__":
    sys.exit(main())
