"""Unit tests for the position watcher (T-052 split).

The watcher is the always-on event-bus subscriber: it subscribes to
``position_opened`` / ``position_closed`` and calls
``monitor.refresh()`` on each. It knows nothing about the DB or the
WebSocket (see ``test_price_monitor_service.py`` for those).
"""

from __future__ import annotations

import asyncio
import os
from unittest.mock import AsyncMock

import pytest

os.environ["_WEATHER_BOT_SKIP_IMPORT_VALIDATION"] = "1"

from weather_forecast.events import reset_bus
from weather_forecast.services import ServiceStatus
from weather_forecast.services.position_watcher import PositionWatcher

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _reset_bus_each_test() -> None:
    reset_bus()


# ---------------------------------------------------------------------------
# Fake monitor (records refresh calls)
# ---------------------------------------------------------------------------


def _make_monitor() -> AsyncMock:
    """A fake monitor whose ``refresh`` records calls."""
    mon = AsyncMock()
    mon.refresh = AsyncMock()
    mon.service_id = "price_monitor"
    return mon


# ---------------------------------------------------------------------------
# Construction
# ---------------------------------------------------------------------------


class TestConstruction:
    def test_initial_status_is_stopped(self) -> None:
        w = PositionWatcher(_make_monitor())
        assert w.status == ServiceStatus.STOPPED

    def test_service_id_and_name(self) -> None:
        w = PositionWatcher(_make_monitor())
        assert w.service_id == "position_watcher"
        assert w.name == "Position Watcher"

    def test_holds_monitor_reference(self) -> None:
        mon = _make_monitor()
        w = PositionWatcher(mon)
        assert w._monitor is mon


# ---------------------------------------------------------------------------
# _run lifecycle (always-on subscriber)
# ---------------------------------------------------------------------------


class TestRun:
    async def test_marks_running_and_subscribes_to_bus(self) -> None:
        w = PositionWatcher(_make_monitor())
        await w.start()
        await asyncio.sleep(0.05)
        assert w.status == ServiceStatus.RUNNING
        assert len(w._bus.subscribers("position_opened")) == 1
        assert len(w._bus.subscribers("position_closed")) == 1
        await w.stop()
        assert w.status == ServiceStatus.STOPPED

    async def test_stop_unsubscribes_from_bus(self) -> None:
        w = PositionWatcher(_make_monitor())
        await w.start()
        await asyncio.sleep(0.02)
        await w.stop()
        assert len(w._bus.subscribers("position_opened")) == 0
        assert len(w._bus.subscribers("position_closed")) == 0


# ---------------------------------------------------------------------------
# Event → refresh forwarding
# ---------------------------------------------------------------------------


class TestEventForwarding:
    async def test_position_opened_triggers_refresh(self) -> None:
        mon = _make_monitor()
        w = PositionWatcher(mon)
        await w.start()
        await asyncio.sleep(0.02)
        w._bus.emit("position_opened", {"position_id": 1})
        await asyncio.sleep(0.02)
        mon.refresh.assert_awaited_once()
        await w.stop()

    async def test_position_closed_triggers_refresh(self) -> None:
        mon = _make_monitor()
        w = PositionWatcher(mon)
        await w.start()
        await asyncio.sleep(0.02)
        w._bus.emit("position_closed", {"position_id": 1})
        await asyncio.sleep(0.02)
        mon.refresh.assert_awaited_once()
        await w.stop()

    async def test_refresh_called_directly_on_handler(self) -> None:
        """The handler ignores the payload and just reloads."""
        mon = _make_monitor()
        w = PositionWatcher(mon)
        await w._on_change({"anything": "here"})
        mon.refresh.assert_awaited_once()
