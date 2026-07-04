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
from typing import TYPE_CHECKING

from weather_forecast.config import get_settings
from weather_forecast.jobs.scheduler import start_scheduler
from weather_forecast.services import ServiceRegistry

if TYPE_CHECKING:
    from weather_forecast.config import Settings

logger = logging.getLogger(__name__)


def _build_services(settings: Settings) -> ServiceRegistry:
    """Build the :class:`ServiceRegistry` for the current run.

    Registers every long-lived service the process should own:

    - The ``GlobalScheduler`` — runs the trading pipeline on a cron
      schedule via APScheduler.
    - The ``TradingService`` — event-driven trade executor. Subscribes
      to ``position_open_request``, ``position_exit``, and
      ``position_close_request`` on the bus, and emits
      ``position_opened`` / ``position_closed`` after each DB commit.
    - The Telegram operator bot (always enabled when configured).
    - The ``PositionMonitorService`` — always-on WebSocket price monitor.
      ``_run`` refreshes the watch list from the DB on startup and blocks;
      the WS runs as a sub-task only while there are positions to watch.
    - The ``PositionWatcher`` — always-on event-bus subscriber that calls
      ``PositionMonitorService.refresh()`` on ``position_opened`` /
      ``position_closed`` events. Registered after the monitor so the
      monitor has refreshed before events start flowing.

    Order matters for ``start_all`` / ``stop_all`` — first registered
    starts first, last registered stops first. The scheduler is
    registered first so it starts before dependent services. The
    watcher is registered after the monitor so the monitor's WS sub-task
    stops first on shutdown.
    """
    from weather_forecast.services.position_monitor import (
        PositionMonitorService,
        PriceMonitorConfig,
    )
    from weather_forecast.services.position_watcher import PositionWatcher
    from weather_forecast.services.telegrambot import OperatorBotService
    from weather_forecast.services.trading_service import TradingService, TradingServiceConfig
    from weather_forecast.trader.clob import ClobClientWrapper

    services = ServiceRegistry()
    scheduler = start_scheduler()
    services.register(scheduler)
    clob = ClobClientWrapper(settings)
    services.register(
        TradingService(
            TradingServiceConfig(
                target_delta=settings.exit_.price_target_delta,
                stop_loss_delta=settings.exit_.stop_loss_delta,
                position_budget=settings.trading.position_budget,
                max_open_positions=settings.trading.max_open_positions,
                kelly_fraction=settings.trading.kelly_fraction,
            ),
            clob,
        )
    )
    services.register(OperatorBotService(settings.operator_bot_config, clob))
    price_monitor_config = PriceMonitorConfig(
        price_target_delta=settings.exit_.price_target_delta,
        stop_loss_delta=settings.exit_.stop_loss_delta,
    )
    monitor = PositionMonitorService(price_monitor_config)
    services.register(monitor)
    services.register(PositionWatcher(monitor))
    return services


async def amain() -> None:
    """Async main: drive the event loop, supervise services.

    Builds the service registry (which creates and registers the
    scheduler alongside every other long-lived service), starts all
    services (each service.start() returns once its task is
    scheduled — it does not block for the service's lifetime), then
    blocks on a shutdown event until SIGTERM/SIGINT. The finally block
    stops all services — the scheduler is stopped by the registry
    along with every other service.
    """
    settings = get_settings()
    services = _build_services(settings)

    loop = asyncio.get_running_loop()
    shutdown_event = asyncio.Event()

    def _on_signal(signum: int) -> None:
        logger.info("Received %s — shutting down", signal.Signals(signum).name)
        shutdown_event.set()

    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, _on_signal, sig)

    try:
        await services.start_all()
        logger.info("All services started; awaiting shutdown signal")
        await shutdown_event.wait()
    finally:
        try:
            await services.stop_all()
        except Exception:  # noqa: BLE001
            logger.exception("Error during service shutdown")


def main() -> None:
    """Run the bot as a standalone process.

    Sync entry point: sets up logging, then runs :func:`amain` inside
    a single ``asyncio.run`` call. ``asyncio.run`` creates a new event
    loop, drives ``amain`` to completion, and closes the loop on exit.
    The signal handlers installed in ``amain`` set a shutdown event
    that ``amain`` awaits; on signal, ``amain`` enters its ``finally``
    block to stop all services.
    """
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    asyncio.run(amain())
