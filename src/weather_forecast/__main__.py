"""Allow ``python -m weather_forecast`` to boot the bot.

Delegates to :func:`weather_forecast.scheduler.main` so both this form and
the ``weather-bot`` console script (which points at ``cli.main``) share
the same code path.
"""

from __future__ import annotations

from weather_forecast.scheduler import main

if __name__ == "__main__":
    main()
