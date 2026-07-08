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
import signal
from typing import TYPE_CHECKING

from weather_forecast.config import get_settings
from weather_forecast.jobs.scheduler import start_scheduler
from weather_forecast.services import ServiceRegistry

if TYPE_CHECKING:
    from redis.asyncio import Redis

    from weather_forecast.config import Settings

from loguru import logger


async def _build_services(
    settings: Settings,
) -> tuple[ServiceRegistry, Redis]:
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
    - The ``PositionResolverService`` (T-061) — periodic poll + (PR 4)
      WebSocket trigger for Polymarket market resolution. Disabled
      by default (``settings.position_resolver.enabled``); when
      enabled, it stays in ``STOPPED`` until the first open position
      triggers a refresh via the watcher.
    - The ``PositionWatcher`` — always-on event-bus subscriber that
      calls ``PositionMonitorService.refresh()`` and
      ``PositionResolverService.refresh()`` on every
      ``position_opened`` / ``position_closed`` event. Registered
      after the monitor and resolver so they have refreshed before
      events start flowing.

    Order matters for ``start_all`` / ``stop_all`` — first registered
    starts first, last registered stops first. The scheduler is
    registered first so it starts before dependent services. The
    watcher is registered after the monitor and resolver so their
    sub-tasks stop first on shutdown.

    Returns:
        A ``(services, redis)`` tuple. The Redis client is
        returned alongside the registry so :func:`amain` can
        close it in the shutdown ``finally`` block; the
        services hold a reference to the same client for the
        lifetime of the process.
    """
    from weather_forecast.db.redis_client import build_redis
    from weather_forecast.events import set_bus
    from weather_forecast.fetcher.gamma import GammaClient
    from weather_forecast.operator_bot.bot import OperatorBot
    from weather_forecast.redis_events import RedisEventBus
    from weather_forecast.services.pnl_cache import PnlCache
    from weather_forecast.services.position_enricher import PositionEnricher
    from weather_forecast.services.position_monitor import PositionMonitorService
    from weather_forecast.services.position_resolver import PositionResolverService
    from weather_forecast.services.position_watcher import PositionWatcher
    from weather_forecast.services.redeemer import MockRedeemer, Redeemer, Web3Redeemer
    from weather_forecast.services.telegram_notifier import TelegramNotifier
    from weather_forecast.services.telegrambot import OperatorBotService
    from weather_forecast.services.trading_service import TradingService
    from weather_forecast.trader.clob import ClobClientWrapper

    services = ServiceRegistry()
    scheduler = start_scheduler()
    services.register(scheduler)
    clob = ClobClientWrapper(settings.clob)
    redis = await build_redis(settings.redis_url)
    # Install the Redis-backed bus before any service is constructed —
    # every Service reads the singleton via get_bus() in its __init__.
    # See weather_forecast.redis_events for why Streams (durable,
    # cross-restart) replace the in-process EventBus here.
    set_bus(RedisEventBus(redis))
    pnl_cache = PnlCache(redis)
    position_enricher = PositionEnricher(pnl_cache=pnl_cache)
    services.register(
        TradingService(
            settings.trading,
            clob,
            redis=redis,
            pnl_cache=pnl_cache,
        )
    )
    # Pre-create OperatorBot so it can be shared with TelegramNotifier
    operator_bot = OperatorBot(
        settings.operator_bot,
        clob,
        services,
        pnl_cache=pnl_cache,
        enricher=position_enricher,
    )
    services.register(OperatorBotService(settings.operator_bot, clob, services, bot=operator_bot))
    services.register(TelegramNotifier(operator_bot))
    monitor = PositionMonitorService(settings.position_monitor, pnl_cache=pnl_cache)
    services.register(monitor)
    # Single GammaClient shared with the resolver (T-061) and any
    # other consumer (the trading pipeline uses the same
    # fetch_weather_markets call). The client owns its own in-memory
    # market cache; the resolver uses a different endpoint
    # (get_market) that does not interact with the list-endpoint
    # cache.
    gamma = GammaClient()
    # T-061: the resolver needs a Redeemer. Backend selection:
    #   - DRY_RUN: MockRedeemer (simulated=True) — no on-chain call
    #   - Live + private key set: Web3Redeemer (real CTF redeem)
    #   - Live + no private key: MockRedeemer with simulated=False
    #     so the leg is recorded as real in the DB (a no-op
    #     redeem is fine for development; the operator must wire
    #     the wallet key before live trading).
    redeemer: Redeemer
    if settings.clob.dry_run:
        redeemer = MockRedeemer(simulated=True)
    elif settings.clob.polymarket_private_key:
        redeemer = Web3Redeemer(
            rpc_url=settings.clob.polygon_rpc_url,
            private_key=settings.clob.polymarket_private_key,
        )
    else:
        logger.warning(
            "Live mode (DRY_RUN=false) but polymarket_private_key is missing; "
            "falling back to MockRedeemer(simulated=False). On-chain redeems "
            "are NOT executed until the operator sets POLYMARKET_PRIVATE_KEY."
        )
        redeemer = MockRedeemer(simulated=False)
    resolver = PositionResolverService(settings.position_resolver, gamma, redeemer, redis=redis)
    services.register(resolver)
    services.register(PositionWatcher(monitor, resolver))
    return services, redis


async def amain() -> None:
    """Async main: drive the event loop, supervise services.

    Builds the service registry (which creates and registers the
    scheduler alongside every other long-lived service), starts all
    services (each service.start() returns once its task is
    scheduled — it does not block for the service's lifetime), then
    blocks on a shutdown event until SIGTERM/SIGINT. The finally block
    stops all services, cancels the event bus's Redis consumer tasks,
    and closes the shared Redis client — in that order, since the bus
    tasks hold a reference to the same connection.
    """
    from weather_forecast.db.redis_client import close_redis
    from weather_forecast.events import get_bus

    settings = get_settings()
    services, redis = await _build_services(settings)

    loop = asyncio.get_running_loop()
    shutdown_event = asyncio.Event()

    def _on_signal(signum: int) -> None:
        logger.info("Received {} — shutting down", signal.Signals(signum).name)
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
        await get_bus().aclose()
        await close_redis(redis)


def configure_loguru(settings: Settings) -> None:
    """Configure loguru sinks per settings.

    Removes the default handler and adds one formatted per
    ``settings.log_format`` (``"text"`` for colorised terminal output,
    ``"json"`` for structured JSON lines).  Log level is read from
    ``settings.log_level``.
    """
    logger.level(settings.log_level)


def main() -> None:
    """Run the bot as a standalone process.

    Sync entry point: sets up logging, then runs :func:`amain` inside
    a single ``asyncio.run`` call. ``asyncio.run`` creates a new event
    loop, drives ``amain`` to completion, and closes the loop on exit.
    The signal handlers installed in ``amain`` set a shutdown event
    that ``amain`` awaits; on signal, ``amain`` enters its ``finally``
    block to stop all services.
    """
    settings = get_settings()
    configure_loguru(settings)
    asyncio.run(amain())
