"""Command-line entry point for the weather forecast trading bot.

Resolves to :func:`weather_forecast.main.main`, which boots the global
scheduler and (when enabled) the in-process operator bot. The ``weather-bot``
console script points here.
"""

from __future__ import annotations

from weather_forecast.main import main

if __name__ == "__main__":
    main()
