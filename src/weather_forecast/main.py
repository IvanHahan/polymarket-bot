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
from weather_forecast.jobs.scheduler import GlobalScheduler, start_scheduler
from weather_forecast.services import ServiceRegistry

if TYPE_CHECKING:
    from weather_forecast.config import Settings

from loguru import logger


async def _build_services(
    settings: Settings,
) -> ServiceRegistry:
    """Build the :class:`ServiceRegistry` for the current run.

    Registers every long-lived service the process should own:

    - The ``RedisService`` — owns the one shared Redis connection used
      by every other consumer below (locks, PnL cache, the event bus).
      Registered **first** so it starts first and — since ``stop_all``
      runs in reverse registration order — closes **last**, after
      every service that depends on it has finished shutting down.
    - The ``PostgresService`` (Postgres deployments only, i.e.
      ``settings.database_url`` starts with ``postgresql://`` /
      ``postgres://``) — owns the one shared, pre-bootstrapped
      Postgres connection pool. Constructor-injected (``postgres=``)
      into every DB-touching service below (trading service, position
      monitor/resolver, operator service, Telegram notifier) — same
      convention as ``redis=`` — which each pass it to
      ``weather_forecast.db.async_connection.db_connection`` to borrow
      a pooled connection. Registered **second**, right after
      ``RedisService``, for the same start-first/stop-last reasoning.
      Skipped entirely (``postgres=None`` everywhere) for the sqlite
      dev/test path.
    - The ``EventBusService`` — installs the Redis-backed event bus as
      the process singleton. Registered **second** (right after
      ``RedisService``, before every service below that subscribes to
      or publishes on the bus), so it stops second-to-last: after
      every publisher/subscriber has shut down, but before
      ``RedisService`` closes the connection its consumer tasks were
      reading from.
    - The ``GlobalScheduler`` — runs the trading pipeline on a cron
      schedule via APScheduler.
    - The ``TradingService`` — event-driven trade executor. Subscribes
      to ``position_open_request``, ``position_exit``, and
      ``position_close_request`` on the bus, and emits
      ``position_opened`` / ``position_closed`` after each DB commit.
    - The Telegram operator bot (always enabled when configured).
    - The ``PositionMonitorService`` — always-on WebSocket price monitor.
      Subscribes to ``position_opened`` / ``position_closed`` itself,
      refreshes the watch list from the DB on startup and on each
      event, and runs the WS as a sub-task only while there are
      positions to watch (``waiting_for_positions`` vs
      ``monitoring_positions`` operational states).
    - The ``PositionResolverService`` (T-061) — always-on periodic
      poll + (PR 4) WebSocket trigger for Polymarket market
      resolution. Same self-owned bus subscription and operational
      states as the monitor; the poll sub-task only runs while the
      watch list is non-empty.

    Order matters for ``start_all`` / ``stop_all`` — first registered
    starts first, last registered stops first.

    Returns:
        The populated :class:`ServiceRegistry`. ``amain`` drives its
        whole lifecycle (including the Redis connection and the event
        bus, via ``RedisService`` / ``EventBusService``) through
        ``start_all`` / ``stop_all`` — there is no separate resource
        for the caller to close by hand.
    """
    from weather_forecast.fetcher.gamma import GammaClient
    from weather_forecast.operator_bot.bot import OperatorBot
    from weather_forecast.services.event_bus_service import EventBusService
    from weather_forecast.services.pnl_cache import PnlCache
    from weather_forecast.services.position_enricher import PositionEnricher
    from weather_forecast.services.position_monitor import PositionMonitorService
    from weather_forecast.services.position_resolver import PositionResolverService
    from weather_forecast.services.postgres_service import PostgresService
    from weather_forecast.services.redeemer import MockRedeemer, Redeemer, Web3Redeemer
    from weather_forecast.services.redis_service import RedisService
    from weather_forecast.services.telegram_notifier import TelegramNotifier
    from weather_forecast.services.telegrambot import OperatorBotService
    from weather_forecast.services.trading_service import TradingService
    from weather_forecast.trader.clob import ClobClientWrapper

    services = ServiceRegistry()
    # RedisService builds its client eagerly in __init__ (see its
    # docstring for why that's safe) so `.client` is usable by the
    # constructors below right away — only the Service.start()/stop()
    # lifecycle itself is left for the registry's start_all()/stop_all()
    # to drive, later, in amain().
    redis_service = RedisService(settings.redis_url)
    services.register(redis_service)
    redis = redis_service.client

    # Same constructor-injection convention as ``redis`` above: built
    # once here, handed to every DB-touching service's constructor
    # below (TradingService, PositionMonitorService,
    # PositionResolverService, OperatorBot -> OperatorService,
    # TelegramNotifier). ``None`` for the sqlite dev/test path — those
    # services fall back to the un-pooled connect-per-call path (see
    # ``db.async_connection.db_connection``). Unlike ``redis_service``,
    # the pool itself is not usable until ``start_all()`` has run this
    # service's ``start()`` (opening the pool needs the event loop);
    # that's fine because every consumer only borrows a connection from
    # ``postgres`` inside an async handler, never at construction time.
    postgres: PostgresService | None = None
    if settings.database_url.startswith(("postgresql://", "postgres://")):
        postgres = PostgresService(settings.database_url)
        services.register(postgres)

    # Same story for the event bus: EventBusService installs it as the
    # process singleton in __init__, so get_bus() already returns it
    # for every service constructed below (each reads the singleton
    # via get_bus() in its own __init__). See weather_forecast.redis_events
    # for why Streams (durable, cross-restart) replace the in-process
    # EventBus here.
    event_bus_service = EventBusService(redis)
    services.register(event_bus_service)

    scheduler = start_scheduler()
    services.register(scheduler)
    clob = ClobClientWrapper(settings.clob)
    pnl_cache = PnlCache(redis)
    position_enricher = PositionEnricher(pnl_cache=pnl_cache)
    services.register(
        TradingService(
            settings.trading,
            clob,
            redis=redis,
            pnl_cache=pnl_cache,
            postgres=postgres,
        )
    )
    # Pre-create OperatorBot so it can be shared with TelegramNotifier
    operator_bot = OperatorBot(
        settings.operator_bot,
        clob,
        services,
        pnl_cache=pnl_cache,
        enricher=position_enricher,
        postgres=postgres,
    )
    services.register(OperatorBotService(settings.operator_bot, clob, services, bot=operator_bot))
    services.register(TelegramNotifier(operator_bot, postgres=postgres))
    monitor = PositionMonitorService(
        settings.position_monitor, pnl_cache=pnl_cache, postgres=postgres
    )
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
    resolver = PositionResolverService(
        settings.position_resolver, gamma, redeemer, redis=redis, postgres=postgres
    )
    services.register(resolver)
    return services


async def _maybe_trigger_city_discovery(services: ServiceRegistry) -> None:
    """Trigger ``city_discovery`` when cities or bias factors are missing.

    Runs after :meth:`ServiceRegistry.start_all` so the job appears in
    scheduler status like any other manual trigger. Scheduled as a background
    task from ``amain`` so the main loop stays responsive (Telegram polling).

    Bias can be empty while cities still exist — e.g. after a schema rebuild
    that drops ``bias_factors`` for the HIGH/LOW metric split. With
    ``require_bias: true`` the strategy then evaluates cities but emits zero
    signals; re-running discovery recomputes bias for the active set.
    """
    from weather_forecast.db.cities_crud import count_cities
    from weather_forecast.engine.bias import count_bias_factors

    n_cities = count_cities()
    n_bias = count_bias_factors()
    if n_cities > 0 and n_bias > 0:
        return

    if n_cities == 0:
        logger.info("No cities in database — triggering city_discovery job")
    else:
        logger.info(
            "Cities present ({}) but bias_factors empty ({}) — triggering city_discovery",
            n_cities,
            n_bias,
        )

    scheduler = services.get("scheduler")
    if not isinstance(scheduler, GlobalScheduler):
        logger.warning("Scheduler service missing; skipping city discovery bootstrap")
        return
    result = await scheduler.run_job_now("city_discovery")
    if result.success:
        logger.info(
            "City discovery bootstrap finished (cities={}, bias={})",
            (result.data or {}).get("cities_discovered", "?"),
            (result.data or {}).get("bias", "?"),
        )
    else:
        logger.error("City discovery bootstrap failed: {}", result.error)


async def amain() -> None:
    """Async main: drive the event loop, supervise services.

    Builds the service registry (which creates and registers
    ``RedisService``, ``EventBusService``, and the scheduler alongside
    every other long-lived service), starts all services (each
    service.start() returns once its task is scheduled — it does not
    block for the service's lifetime), then blocks on a shutdown event
    until SIGTERM/SIGINT. The finally block calls ``stop_all()``,
    which — thanks to registration order (``RedisService`` first,
    ``EventBusService`` second) and ``stop_all``'s reverse-order
    teardown — stops every other service first, then the event bus
    (cancelling its Redis consumer tasks), and only then closes the
    shared Redis connection.
    """
    settings = get_settings()
    services = await _build_services(settings)

    loop = asyncio.get_running_loop()
    shutdown_event = asyncio.Event()

    def _on_signal(signum: int) -> None:
        logger.info("Received {} — shutting down", signal.Signals(signum).name)
        shutdown_event.set()

    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, _on_signal, sig)

    try:
        await services.start_all()
        asyncio.create_task(_maybe_trigger_city_discovery(services))
        logger.info("All services started; awaiting shutdown signal")
        await shutdown_event.wait()
    finally:
        try:
            await services.stop_all()
        except Exception:  # noqa: BLE001
            logger.exception("Error during service shutdown")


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
