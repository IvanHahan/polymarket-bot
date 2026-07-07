"""Unit tests for the position watcher (T-052 split, T-061 refactor).

The watcher is the always-on event-bus subscriber: it subscribes to
``position_opened`` / ``position_closed`` and calls ``monitor.refresh()``
*and* ``resolver.refresh()`` on each. It knows nothing about the DB
or the WebSocket (see ``test_price_monitor_service.py`` and
``test_position_resolver.py`` for those).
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
# Fake services (record refresh calls)
# ---------------------------------------------------------------------------


def _make_monitor() -> AsyncMock:
    """A fake monitor whose ``refresh`` records calls."""
    mon = AsyncMock()
    mon.refresh = AsyncMock()
    mon.service_id = "price_monitor"
    return mon


def _make_resolver() -> AsyncMock:
    """A fake resolver whose ``refresh`` records calls (T-061)."""
    res = AsyncMock()
    res.refresh = AsyncMock()
    res.service_id = "position_resolver"
    return res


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

    def test_holds_resolver_reference_when_provided(self) -> None:
        """T-061: the watcher now also takes a resolver."""
        mon = _make_monitor()
        res = _make_resolver()
        w = PositionWatcher(mon, res)
        assert w._resolver is res

    def test_resolver_optional(self) -> None:
        """Resolver is optional — the watcher can be constructed without one.

        Lets the resolver be opt-in via configuration without forcing
        every test to wire both services.
        """
        w = PositionWatcher(_make_monitor(), resolver=None)
        assert w._resolver is None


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
# Event → refresh forwarding (T-061: now refreshes both monitor + resolver)
# ---------------------------------------------------------------------------


class TestEventForwarding:
    async def test_position_opened_refreshes_both(self) -> None:
        mon = _make_monitor()
        res = _make_resolver()
        w = PositionWatcher(mon, res)
        await w.start()
        await asyncio.sleep(0.02)
        w._bus.emit("position_opened", {"position_id": 1})
        await asyncio.sleep(0.02)
        mon.refresh.assert_awaited_once()
        res.refresh.assert_awaited_once()
        await w.stop()

    async def test_position_closed_refreshes_both(self) -> None:
        mon = _make_monitor()
        res = _make_resolver()
        w = PositionWatcher(mon, res)
        await w.start()
        await asyncio.sleep(0.02)
        w._bus.emit("position_closed", {"position_id": 1})
        await asyncio.sleep(0.02)
        mon.refresh.assert_awaited_once()
        res.refresh.assert_awaited_once()
        await w.stop()

    async def test_refresh_called_directly_on_handler(self) -> None:
        """The handler ignores the payload and reloads both services."""
        mon = _make_monitor()
        res = _make_resolver()
        w = PositionWatcher(mon, res)
        await w._on_change({"anything": "here"})
        mon.refresh.assert_awaited_once()
        res.refresh.assert_awaited_once()

    async def test_monitor_refresh_failure_does_not_block_resolver(self) -> None:
        """A failing monitor refresh must not stop the resolver from refreshing."""
        mon = _make_monitor()
        mon.refresh = AsyncMock(side_effect=RuntimeError("monitor down"))
        res = _make_resolver()
        w = PositionWatcher(mon, res)
        await w._on_change({})
        mon.refresh.assert_awaited_once()
        res.refresh.assert_awaited_once()

    async def test_resolver_refresh_failure_does_not_block_monitor(self) -> None:
        res = _make_resolver()
        res.refresh = AsyncMock(side_effect=RuntimeError("resolver down"))
        mon = _make_monitor()
        w = PositionWatcher(mon, res)
        await w._on_change({})
        mon.refresh.assert_awaited_once()
        res.refresh.assert_awaited_once()

    async def test_works_without_resolver(self) -> None:
        """When the resolver is ``None``, only the monitor is refreshed."""
        mon = _make_monitor()
        w = PositionWatcher(mon, resolver=None)
        await w._on_change({})
        mon.refresh.assert_awaited_once()
