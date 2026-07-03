"""Process entry point for the weather forecast trading bot.

Owns process-level startup, signal handling, and graceful shutdown. This
module lives at the top of the ``weather_forecast`` package so the scheduler
subpackage stays a library (no signal handlers, no asyncio loop) and the
bootstrap wiring lives in one place.

Run as ``python -m weather_forecast`` or via the ``weather-bot`` console
script (both resolve to :func:`main`).
"""

from __future__ import annotations

import asyncio
import logging
import signal
import time
from typing import TYPE_CHECKING

from weather_forecast.config import get_settings
from weather_forecast.scheduler.scheduler import start_scheduler

if TYPE_CHECKING:
    from weather_forecast.config import Settings

logger = logging.getLogger(__name__)


async def _run_operator_bot(settings: Settings) -> None:
    """Start the Telegram operator bot inside the scheduler process.

    Runs ``OperatorBot.start()`` (which blocks on aiogram polling) and
    guarantees ``stop()`` runs on exit, including when a signal interrupts
    the asyncio loop. The bot reads the scheduler via
    :func:`get_global_scheduler`.

    Args:
        settings: Validated application settings.
    """
    from weather_forecast.operator_bot import OperatorBot
    from weather_forecast.trader.clob import ClobClientWrapper

    clob = ClobClientWrapper(settings)
    bot = OperatorBot(settings, clob)
    try:
        await bot.start()
    finally:
        await bot.stop()


def main() -> None:
    """Run the scheduler as a standalone process.

    Starts the global scheduler (BackgroundScheduler, runs jobs in its
    own thread pool). When ``settings.operator.enabled`` is true, also
    starts the Telegram operator bot in the main thread's asyncio loop
    so it can read the in-memory scheduler singleton. Otherwise blocks
    the main thread. Handles SIGTERM (Docker's ``stop``) by raising
    SystemExit; SIGINT defaults to KeyboardInterrupt. Both trigger a
    clean scheduler shutdown.
    """
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    settings = get_settings()
    scheduler = start_scheduler()

    def _on_sigterm(signum: int, _frame: object) -> None:
        logger.info("Received %s — shutting down", signal.Signals(signum).name)
        raise SystemExit(0)

    signal.signal(signal.SIGTERM, _on_sigterm)

    try:
        if settings.operator.enabled:
            logger.info("Operator bot enabled; starting in-process")
            asyncio.run(_run_operator_bot(settings))
        else:
            while scheduler.is_running:
                next_run = scheduler.next_run_time
                if next_run:
                    logger.info("Next scheduled run at %s UTC", next_run)
                time.sleep(300)
    except (KeyboardInterrupt, SystemExit):
        logger.info("Shutdown signal received")
    finally:
        scheduler.shutdown(wait=True)
