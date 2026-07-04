"""Position watcher — event-bus trigger for the WS price monitor.

Decouples the two lifecycles that previously lived inside
:class:`~weather_forecast.services.position_monitor.PositionMonitorService`:

- The **watcher** (this module) is the always-on event-bus subscriber. It
  listens for ``position_opened`` / ``position_closed`` and calls
  :meth:`~weather_forecast.services.position_monitor.PositionMonitorService.refresh`
  on each. It knows nothing about the DB or the WebSocket — it is a
  thin "something changed, reload" trigger.
- The **monitor** owns the WebSocket lifecycle and the watch list,
  both rebuilt from the DB by ``refresh()`` (called on startup inside
  its own ``_run``, and here on every position event).

Both services are registered with the
:class:`~weather_forecast.services.registry.ServiceRegistry`; ``start_all``
starts the monitor first (which refreshes on startup), then the watcher.
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, Any

from weather_forecast.events import get_bus
from weather_forecast.services.service import Service

if TYPE_CHECKING:
    from weather_forecast.services.position_monitor import PositionMonitorService

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Event type constants
# ---------------------------------------------------------------------------

_EVENT_OPENED = "position_opened"
_EVENT_CLOSED = "position_closed"


# ---------------------------------------------------------------------------
# Service
# ---------------------------------------------------------------------------


class PositionWatcher(Service):
    """Event-bus trigger that reloads the WS price monitor on position changes.

    Always-on subscriber: ``_run`` subscribes to ``position_opened`` and
    ``position_closed`` on the :class:`EventBus`, marks ``RUNNING``, and
    blocks until cancelled. Both events call the monitor's ``refresh()``.

    Args:
        monitor: The :class:`PositionMonitorService` whose watch list is
            reloaded on each event.
    """

    def __init__(self, monitor: PositionMonitorService) -> None:
        super().__init__("position_watcher", "Position Watcher")
        self._monitor = monitor
        self._bus = get_bus()
        self._gate = asyncio.Event()

    async def _run(self) -> None:
        """Subscribe to position events and block until cancelled."""
        self._bus.set_loop()
        self._bus.on(_EVENT_OPENED, self._on_change)
        self._bus.on(_EVENT_CLOSED, self._on_change)

        self._mark_running()
        logger.info("PositionWatcher: subscribed and running")

        try:
            await self._gate.wait()
        finally:
            self._bus.off(_EVENT_OPENED, self._on_change)
            self._bus.off(_EVENT_CLOSED, self._on_change)
            logger.info("PositionWatcher: stopped")

    async def _on_change(self, _payload: Any) -> None:
        """Reload the monitor's watch list from the DB."""
        await self._monitor.refresh()


__all__ = ["PositionWatcher"]
