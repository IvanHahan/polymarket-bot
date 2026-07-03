#!/usr/bin/env python3
"""Operator bot entry point (T-043; see ADR-006).

Boots the Telegram bot, which polls for updates and routes them to
the :class:`OperatorService`. The bot is gated by ``OPERATOR__ENABLED=true``
in the environment (or ``operator.enabled: true`` in YAML).

Run locally (dry-run by default; set ``DRY_RUN=true`` in ``.env``)::

    OPERATOR__ENABLED=true \
    OPERATOR__TELEGRAM_BOT_TOKEN=... \
    OPERATOR__TELEGRAM_ALLOWED_CHAT_IDS='[123,456]' \
    python scripts/operator_bot.py

In the compose stack this is the ``operator-bot`` service.
"""

from __future__ import annotations

import asyncio
import logging
import sys
from pathlib import Path

# Allow ``weather_forecast`` to be imported when the script is run
# from the repo root (mirrors ``scripts/run_once.py``).
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from weather_forecast.config import get_settings  # noqa: E402
from weather_forecast.operator_bot import OperatorBot  # noqa: E402
from weather_forecast.trader.clob import ClobClientWrapper  # noqa: E402


def main() -> int:
    """Build, start, and run the operator bot.

    Returns:
        ``0`` on a clean shutdown; ``1`` if the configuration is
        missing required fields.
    """
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    settings = get_settings()

    # Fail-fast checks. The entry-point is the only place that
    # requires these settings together; the library code stays
    # permissive so unit tests can construct partial configs.
    if not settings.operator.enabled:
        print(
            "ERROR: OPERATOR__ENABLED is not set to true. "
            "Set OPERATOR__ENABLED=true in the environment to start the bot.",
            file=sys.stderr,
        )
        return 1
    if not settings.operator.telegram_bot_token:
        print(
            "ERROR: OPERATOR__TELEGRAM_BOT_TOKEN is not configured. "
            "Set it in the environment before starting the bot.",
            file=sys.stderr,
        )
        return 1
    if not settings.operator.telegram_allowed_chat_ids:
        print(
            "ERROR: OPERATOR__TELEGRAM_ALLOWED_CHAT_IDS is empty. "
            "Configure at least one chat id to use the bot.",
            file=sys.stderr,
        )
        return 1

    clob = ClobClientWrapper(settings)
    bot = OperatorBot(settings, clob)

    try:
        asyncio.run(bot.start())
    except KeyboardInterrupt:
        print("\nShutting down (KeyboardInterrupt)", file=sys.stderr)
    finally:
        # ``asyncio.run`` closes the loop, so we can't await stop()
        # here cleanly. The signal handler in the dispatcher will
        # take care of the graceful shutdown; this is a safety net.
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
