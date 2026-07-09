"""Unit tests for the process entry point (weather_forecast.main)."""

from __future__ import annotations

import asyncio
import os
import signal
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

os.environ["_WEATHER_BOT_SKIP_IMPORT_VALIDATION"] = "1"

from weather_forecast.main import _build_services, amain  # noqa: E402


def _settings(
    *,
    price_target_delta: float = 0.20,
    stop_loss_delta: float = 0.20,
) -> SimpleNamespace:
    """A minimal settings stand-in (only the fields ``_build_services`` reads)."""
    from weather_forecast.services.operator_bot_config import OperatorBotConfig
    from weather_forecast.services.position_resolver import ResolverConfig
    from weather_forecast.trader.clob import ClobClientConfig

    return SimpleNamespace(
        clob=ClobClientConfig(dry_run=True),
        trading=SimpleNamespace(
            position_budget=50.0,
            max_open_positions=5,
        ),
        operator_bot=OperatorBotConfig(
            telegram_bot_token="test-token",
            telegram_chat_id=111,
            price_target_delta=price_target_delta,
        ),
        position_monitor=SimpleNamespace(
            price_target_delta=price_target_delta,
            stop_loss_delta=stop_loss_delta,
        ),
        position_resolver=ResolverConfig(),
        redis_url="redis://localhost:6379/0",
        database_url="sqlite:///:memory:",
    )


# ----------------------------------------------------------------------
# _build_services
# ----------------------------------------------------------------------


class TestBuildServices:
    """Tests for the service registry builder."""

    def test_registers_all_six_services(self) -> None:
        """All nine services (redis, event_bus, scheduler, trading, bot, notifier,
        monitor, resolver, watcher) are registered."""
        with (
            patch("weather_forecast.main.start_scheduler") as mock_start,
            patch("weather_forecast.db.redis_client.build_redis") as mock_build_redis,
            patch("weather_forecast.services.telegrambot.OperatorBotService") as mock_bot_cls,
            patch("weather_forecast.trader.clob.ClobClientWrapper"),
            patch(
                "weather_forecast.services.position_monitor.PositionMonitorService"
            ) as mock_mon_cls,
            patch(
                "weather_forecast.services.position_resolver.PositionResolverService"
            ) as mock_resolver_cls,
            patch("weather_forecast.services.position_watcher.PositionWatcher") as mock_watcher_cls,
            patch("weather_forecast.services.trading_service.TradingService") as mock_trade_cls,
        ):
            mock_scheduler = MagicMock()
            mock_scheduler.service_id = "scheduler"
            mock_start.return_value = mock_scheduler
            mock_build_redis.return_value = MagicMock()
            mock_trade = MagicMock()
            mock_trade.service_id = "trading"
            mock_trade_cls.return_value = mock_trade
            mock_bot = MagicMock()
            mock_bot.service_id = "operator_bot"
            mock_bot_cls.return_value = mock_bot
            mock_mon = MagicMock()
            mock_mon.service_id = "price_monitor"
            mock_mon_cls.return_value = mock_mon
            mock_resolver = MagicMock()
            mock_resolver.service_id = "position_resolver"
            mock_resolver_cls.return_value = mock_resolver
            mock_watcher = MagicMock()
            mock_watcher.service_id = "position_watcher"
            mock_watcher_cls.return_value = mock_watcher
            registry = asyncio.run(_build_services(_settings()))
        assert "redis" in registry
        assert "event_bus" in registry
        assert "scheduler" in registry
        assert "trading" in registry
        assert "operator_bot" in registry
        assert "telegram_notifier" in registry
        assert "price_monitor" in registry
        assert "position_resolver" in registry
        assert "position_watcher" in registry
        assert len(registry) == 9

    def test_price_monitor_uses_exit_price_target_delta(self) -> None:
        """``settings.position_monitor.price_target_delta`` is passed in the config."""
        with (
            patch("weather_forecast.main.start_scheduler"),
            patch("weather_forecast.db.redis_client.build_redis") as mock_build_redis,
            patch(
                "weather_forecast.services.position_monitor.PositionMonitorService"
            ) as mock_svc_cls,
            patch("weather_forecast.services.position_watcher.PositionWatcher"),
            patch("weather_forecast.services.trading_service.TradingService"),
            patch("weather_forecast.trader.clob.ClobClientWrapper"),
        ):
            mock_build_redis.return_value = MagicMock()
            mock_svc = MagicMock()
            mock_svc.service_id = "price_monitor"
            mock_svc_cls.return_value = mock_svc
            asyncio.run(_build_services(_settings(price_target_delta=0.42)))
        args, _ = mock_svc_cls.call_args
        config = args[0]
        assert config.price_target_delta == 0.42

    def test_installs_redis_event_bus_before_building_services(self) -> None:
        """``_build_services`` installs a RedisEventBus via set_bus before any
        service (which reads the singleton via get_bus() in __init__) is
        constructed."""
        from weather_forecast.events import get_bus, reset_bus
        from weather_forecast.redis_events import RedisEventBus

        reset_bus()
        try:
            with (
                patch("weather_forecast.main.start_scheduler"),
                patch("weather_forecast.db.redis_client.build_redis") as mock_build_redis,
                patch("weather_forecast.services.position_monitor.PositionMonitorService"),
                patch("weather_forecast.services.position_watcher.PositionWatcher"),
                patch("weather_forecast.services.telegrambot.OperatorBotService"),
                patch("weather_forecast.services.trading_service.TradingService"),
                patch("weather_forecast.trader.clob.ClobClientWrapper"),
            ):
                fake_redis = MagicMock()
                mock_build_redis.return_value = fake_redis
                asyncio.run(_build_services(_settings()))
            bus = get_bus()
            assert isinstance(bus, RedisEventBus)
            assert bus._redis is fake_redis
        finally:
            reset_bus()

    def test_watcher_receives_monitor_instance(self) -> None:
        """The watcher is constructed with the monitor instance."""
        with (
            patch("weather_forecast.main.start_scheduler"),
            patch("weather_forecast.db.redis_client.build_redis") as mock_build_redis,
            patch(
                "weather_forecast.services.position_monitor.PositionMonitorService"
            ) as mock_mon_cls,
            patch("weather_forecast.services.position_watcher.PositionWatcher") as mock_watcher_cls,
            patch("weather_forecast.services.telegrambot.OperatorBotService"),
            patch("weather_forecast.services.trading_service.TradingService"),
            patch("weather_forecast.trader.clob.ClobClientWrapper"),
        ):
            mock_build_redis.return_value = MagicMock()
            mock_mon = MagicMock()
            mock_mon.service_id = "price_monitor"
            mock_mon_cls.return_value = mock_mon
            mock_watcher = MagicMock()
            mock_watcher.service_id = "position_watcher"
            mock_watcher_cls.return_value = mock_watcher
            asyncio.run(_build_services(_settings()))
        args, _ = mock_watcher_cls.call_args
        assert args[0] is mock_mon

    def test_sqlite_database_url_skips_postgres_service(self) -> None:
        """No ``PostgresService`` is registered on the sqlite dev/test path."""
        with (
            patch("weather_forecast.main.start_scheduler"),
            patch("weather_forecast.db.redis_client.build_redis") as mock_build_redis,
            patch("weather_forecast.services.position_monitor.PositionMonitorService"),
            patch("weather_forecast.services.position_watcher.PositionWatcher"),
            patch("weather_forecast.services.telegrambot.OperatorBotService"),
            patch("weather_forecast.services.trading_service.TradingService"),
            patch("weather_forecast.trader.clob.ClobClientWrapper"),
        ):
            mock_build_redis.return_value = MagicMock()
            registry = asyncio.run(_build_services(_settings()))
        assert "postgres" not in registry

    def test_postgres_database_url_registers_and_injects_postgres_service(self) -> None:
        """A ``postgresql://`` URL registers ``PostgresService`` and injects it
        into every DB-touching service's constructor."""
        with (
            patch("weather_forecast.main.start_scheduler"),
            patch("weather_forecast.db.redis_client.build_redis") as mock_build_redis,
            patch(
                "weather_forecast.services.position_monitor.PositionMonitorService"
            ) as mock_mon_cls,
            patch(
                "weather_forecast.services.position_resolver.PositionResolverService"
            ) as mock_resolver_cls,
            patch("weather_forecast.services.position_watcher.PositionWatcher"),
            patch("weather_forecast.services.telegrambot.OperatorBotService"),
            patch("weather_forecast.services.trading_service.TradingService") as mock_trade_cls,
            patch("weather_forecast.trader.clob.ClobClientWrapper"),
        ):
            mock_build_redis.return_value = MagicMock()
            mock_mon_cls.return_value.service_id = "price_monitor"
            mock_resolver_cls.return_value.service_id = "position_resolver"
            mock_trade_cls.return_value.service_id = "trading"
            settings = _settings()
            settings.database_url = "postgresql://user:pass@localhost/db"
            registry = asyncio.run(_build_services(settings))

        assert "postgres" in registry
        postgres_instance = registry.get("postgres")
        _, trade_kwargs = mock_trade_cls.call_args
        assert trade_kwargs["postgres"] is postgres_instance
        _, mon_kwargs = mock_mon_cls.call_args
        assert mon_kwargs["postgres"] is postgres_instance
        _, resolver_kwargs = mock_resolver_cls.call_args
        assert resolver_kwargs["postgres"] is postgres_instance


# ----------------------------------------------------------------------
# amain (async flow)
# ----------------------------------------------------------------------


class TestAmainAsyncFlow:
    """Tests for the async ``amain`` orchestration.

    ``main()`` itself is just a thin sync wrapper around ``asyncio.run(amain())``;
    we test ``amain`` directly to keep the loop observable. Signal-driven
    shutdown is exercised by cancelling the task (the ``finally`` block
    runs the same path).
    """

    async def test_awaits_start_all_then_blocks_on_shutdown_event(self) -> None:
        """``amain`` awaits ``start_all`` and then blocks on the shutdown event."""
        with (
            patch("weather_forecast.main._build_services") as mock_build,
            patch("weather_forecast.main.start_scheduler") as mock_start,
        ):
            mock_registry = AsyncMock()
            mock_build.return_value = mock_registry
            mock_scheduler = MagicMock()
            mock_start.return_value = mock_scheduler

            task = asyncio.create_task(amain())
            # Let amain reach the shutdown_event.wait()
            await asyncio.sleep(0.05)
            assert not task.done()
            mock_registry.start_all.assert_awaited_once()

            # Simulate shutdown
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task

            mock_registry.stop_all.assert_awaited_once()
            # Scheduler shutdown is handled by the registry (service lifecycle),
            # so shutdown() is NOT called directly by amain anymore.
            mock_scheduler.shutdown.assert_not_called()

    async def test_registers_signal_handlers_for_sigterm_and_sigint(self) -> None:
        """``amain`` registers SIGTERM and SIGINT handlers on the running loop."""
        with (
            patch("weather_forecast.main._build_services") as mock_build,
            patch("weather_forecast.main.start_scheduler") as mock_start,
        ):
            mock_registry = AsyncMock()
            mock_build.return_value = mock_registry
            mock_start.return_value = MagicMock()

            task = asyncio.create_task(amain())
            await asyncio.sleep(0.05)
            # Pull the running loop from inside amain via the event we created
            # (it's also captured by ``add_signal_handler`` in the event loop)
            # We can't easily inspect amain's local ``loop`` from here, but
            # we can verify the side-effect: cancelling the task does not
            # raise — the signal handlers don't try to set a missing event.
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task

        # Outside the with block: the loop is the asyncio test loop, so
        # ``add_signal_handler`` was actually called on it. Verify by
        # introspecting the test loop (sanity check that the test fixture
        # is what we expect).
        loop = asyncio.get_running_loop()
        # SIGTERM and SIGINT handlers should be set to a callback; the
        # loop exposes them via ``_signal_handlers`` (CPython internal).
        # We just assert the call count via the runtime state.
        # Use the public-ish ``_signal_handlers`` dict.
        assert signal.SIGTERM in loop._signal_handlers  # type: ignore[attr-defined]
        assert signal.SIGINT in loop._signal_handlers  # type: ignore[attr-defined]

    async def test_stop_all_runs_even_if_start_all_raises(self) -> None:
        """If ``start_all`` raises, the ``finally`` block still calls ``stop_all``."""
        with (
            patch("weather_forecast.main._build_services") as mock_build,
            patch("weather_forecast.main.start_scheduler") as mock_start,
        ):
            mock_registry = AsyncMock()
            mock_registry.start_all.side_effect = RuntimeError("boot failed")
            mock_build.return_value = mock_registry
            mock_scheduler = MagicMock()
            mock_start.return_value = mock_scheduler

            with pytest.raises(RuntimeError, match="boot failed"):
                await amain()

            mock_registry.stop_all.assert_awaited_once()
            # Scheduler shutdown is handled by the registry (service lifecycle),
            # so shutdown() is NOT called directly by amain anymore.
            mock_scheduler.shutdown.assert_not_called()


# ----------------------------------------------------------------------
# OperatorBotService contract
# ----------------------------------------------------------------------


class TestOperatorBotServiceContract:
    """Smoke: the OperatorBotService adapter calls the bot's start/stop.

    Patches the ``OperatorBot`` symbol at the location it's imported
    (``weather_forecast.services.telegrambot``), since patching
    ``weather_forecast.operator_bot.OperatorBot`` does not affect the
    service module's local binding.
    """

    async def test_start_runs_bot_and_marks_stopped_on_clean_return(self) -> None:
        """``start()`` schedules ``_run``; when ``bot.start()`` returns, the service is STOPPED."""
        with (
            patch("weather_forecast.services.telegrambot.OperatorBot") as mock_bot_cls,
            patch("weather_forecast.trader.clob.ClobClientWrapper"),
        ):
            bot = mock_bot_cls.return_value
            bot.start = AsyncMock()
            bot.stop = AsyncMock()
            from weather_forecast.services import ServiceStatus
            from weather_forecast.services.telegrambot import OperatorBotService

            svc = OperatorBotService(MagicMock(), MagicMock(), MagicMock())
            await svc.start()
            # Yield so the task enters _run, then returns (bot.start resolved)
            await asyncio.sleep(0)
            await asyncio.sleep(0)
            # The done-callback should have marked STOPPED
            assert svc.status == ServiceStatus.STOPPED
            assert svc.task is None
            bot.start.assert_awaited_once()

    async def test_stop_closes_bot_session_then_cancels_task(self) -> None:
        """``stop()`` calls ``bot.stop()`` first, then ``super().stop()`` cancels the task."""
        with (
            patch("weather_forecast.services.telegrambot.OperatorBot") as mock_bot_cls,
            patch("weather_forecast.trader.clob.ClobClientWrapper"),
        ):
            bot = mock_bot_cls.return_value
            bot.start = AsyncMock()
            bot.stop = AsyncMock()
            from weather_forecast.services import ServiceStatus
            from weather_forecast.services.telegrambot import OperatorBotService

            svc = OperatorBotService(MagicMock(), MagicMock(), MagicMock())
            await svc.start()
            await asyncio.sleep(0)  # let _run enter bot.start()
            assert svc.status == ServiceStatus.RUNNING
            await svc.stop()
            # bot.stop() was called, then the task was cancelled by super().stop()
            bot.stop.assert_awaited_once()
            assert svc.status == ServiceStatus.STOPPED

    async def test_stop_before_start_is_noop(self) -> None:
        """``stop()`` before ``start()`` is a no-op (no task, no bot)."""
        from weather_forecast.services import ServiceStatus
        from weather_forecast.services.telegrambot import OperatorBotService

        svc = OperatorBotService(MagicMock(), MagicMock(), MagicMock())
        await svc.stop()
        assert svc.status == ServiceStatus.STOPPED
