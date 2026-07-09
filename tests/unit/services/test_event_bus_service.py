"""Unit tests for EventBusService.

EventBusService installs the Redis-backed event bus as the process
singleton and tears it down, so that's driven by the ServiceRegistry
like every other long-lived resource, instead of being installed/torn
down by hand in ``main.py``. The bus is installed eagerly in
``__init__`` (constructing a ``RedisEventBus`` and calling ``set_bus``
are both plain synchronous calls), so ``get_bus()`` already returns it
before ``start()`` is ever called; ``start()``/``stop()`` are pure
lifecycle bookkeeping driven by the registry, except that ``start()``
transparently reinstalls the bus if ``stop()`` had previously torn it
down (the pause/resume path).
"""

from __future__ import annotations

import os
from unittest.mock import AsyncMock, MagicMock

import pytest

os.environ["_WEATHER_BOT_SKIP_IMPORT_VALIDATION"] = "1"

from weather_forecast.events import get_bus, reset_bus
from weather_forecast.redis_events import RedisEventBus
from weather_forecast.services import ServiceStatus
from weather_forecast.services.event_bus_service import EventBusService

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _reset_bus_each_test() -> None:
    reset_bus()


# ---------------------------------------------------------------------------
# Construction
# ---------------------------------------------------------------------------


class TestConstruction:
    def test_initial_status_is_stopped(self) -> None:
        svc = EventBusService(MagicMock())
        assert svc.status == ServiceStatus.STOPPED

    def test_service_id_and_name(self) -> None:
        svc = EventBusService(MagicMock())
        assert svc.service_id == "event_bus"
        assert svc.name == "Event Bus"

    def test_bus_installed_immediately_after_construction(self) -> None:
        """The bus is installed in __init__, not start() — get_bus()
        returns it right away, before start() is ever called."""
        fake_redis = MagicMock()
        EventBusService(fake_redis)
        bus = get_bus()
        assert isinstance(bus, RedisEventBus)
        assert bus._redis is fake_redis


# ---------------------------------------------------------------------------
# start / stop
# ---------------------------------------------------------------------------


class TestStartStop:
    async def test_start_marks_running_without_reinstalling_the_bus(self) -> None:
        fake_redis = MagicMock()
        svc = EventBusService(fake_redis)
        installed_bus = get_bus()
        await svc.start()
        assert get_bus() is installed_bus
        assert svc.status == ServiceStatus.RUNNING

    async def test_start_is_idempotent(self) -> None:
        svc = EventBusService(MagicMock())
        await svc.start()
        installed_bus = get_bus()
        await svc.start()
        assert get_bus() is installed_bus

    async def test_stop_cancels_consumer_tasks_and_marks_stopped(self) -> None:
        svc = EventBusService(MagicMock())
        await svc.start()
        bus = get_bus()
        bus.aclose = AsyncMock()  # type: ignore[method-assign]
        await svc.stop()
        bus.aclose.assert_awaited_once()
        assert svc.status == ServiceStatus.STOPPED

    async def test_stop_before_start_still_cancels_the_eagerly_installed_bus(self) -> None:
        """The bus exists from __init__ regardless of start() ever being
        called, so stop() must still cancel its consumer tasks."""
        svc = EventBusService(MagicMock())
        bus = get_bus()
        bus.aclose = AsyncMock()  # type: ignore[method-assign]
        await svc.stop()
        bus.aclose.assert_awaited_once()
        assert svc.status == ServiceStatus.STOPPED

    async def test_start_after_stop_reinstalls_the_bus(self) -> None:
        """The pause/resume path: start() must reinstall the bus after
        stop() tore it down."""
        fake_redis = MagicMock()
        svc = EventBusService(fake_redis)
        first_bus = get_bus()
        first_bus.aclose = AsyncMock()  # type: ignore[method-assign]
        await svc.stop()
        await svc.start()
        second_bus = get_bus()
        assert isinstance(second_bus, RedisEventBus)
        assert second_bus is not first_bus
        assert second_bus._redis is fake_redis
        assert svc.status == ServiceStatus.RUNNING
