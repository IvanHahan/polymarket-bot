"""Unit tests for EventBusService.

EventBusService installs the Redis-backed event bus as the process
singleton and tears it down, so that's driven by the ServiceRegistry
like every other long-lived resource, instead of being installed/torn
down by hand in ``main.py``.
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


# ---------------------------------------------------------------------------
# start / stop
# ---------------------------------------------------------------------------


class TestStartStop:
    async def test_start_installs_redis_event_bus_and_marks_running(self) -> None:
        fake_redis = MagicMock()
        svc = EventBusService(fake_redis)
        await svc.start()
        bus = get_bus()
        assert isinstance(bus, RedisEventBus)
        assert bus._redis is fake_redis
        assert svc.status == ServiceStatus.RUNNING

    async def test_start_is_idempotent(self) -> None:
        fake_redis = MagicMock()
        svc = EventBusService(fake_redis)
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

    async def test_stop_before_start_is_noop(self) -> None:
        svc = EventBusService(MagicMock())
        await svc.stop()
        assert svc.status == ServiceStatus.STOPPED
