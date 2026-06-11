"""Command-line entry point for the weather forecast trading bot.

Boots the APScheduler, which triggers the 6-hour pipeline (dry-run by default)
at 00:15 / 06:15 / 12:15 / 18:15 UTC and blocks until interrupted.
"""

from __future__ import annotations

from weather_forecast.scheduler import main

if __name__ == "__main__":
    main()
