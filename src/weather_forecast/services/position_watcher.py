"""Position watcher — event-bus trigger for the WS price monitor + resolver.

Decouples the two lifecycles that previously lived inside
:class:`~weather_forecast.services.position_monitor.PositionMonitorService`:

- The **watcher** (this module) is the always-on event-bus subscriber. It
  listens for ``position_opened`` / ``position_closed`` and calls
  :meth:`~weather_forecast.services.position_monitor.PositionMonitorService.refresh`
  *and* :meth:`~weather_forecast.services.position_resolver.PositionResolverService.refresh`
  on each. It knows nothing about the DB or the WebSocket — it is a
  thin "something changed, reload" trigger.
- The **monitor** owns the WebSocket price-tick lifecycle and the watch list.
- The **resolver** owns the periodic resolution poll and (in PR 4+) the
  WebSocket market-event subscription.

Both services are registered with the
:class:`weather_forecast.services.registry.ServiceRegistry`; ``start_all``
starts the monitor first (which refreshes on startup), then the watcher.

T-061 refactor
--------------
Originally the watcher only refreshed the price monitor. With the
introduction of the :class:`PositionResolverService`, the watcher now
refreshes both services on every event. The two refresh calls share
the same gate semantics: each service only marks itself ``RUNNING``
when the watch list transitions from empty to non-empty, and marks
itself ``STOPPED`` when it goes the other way. So the watcher
triggering both refreshes keeps the services in lockstep — neither
runs when there are no open positions, both start within one
event-bus round-trip when the first position opens.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

from weather_forecast.events import EventType, Listener, get_bus
from weather_forecast.services.service import Service

if TYPE_CHECKING:
    from weather_forecast.services.position_monitor import PositionMonitorService
    from weather_forecast.services.position_resolver import PositionResolverService

from loguru import logger

# ---------------------------------------------------------------------------
# Service
# ---------------------------------------------------------------------------


class PositionWatcher(Service):
    """Event-bus trigger that reloads the WS price monitor + resolver on position changes.

    Always-on subscriber: ``_run`` subscribes to ``position_opened`` and
    ``position_closed`` on the :class:`EventBus`, marks ``RUNNING``, and
    blocks until cancelled. Both events call ``monitor.refresh()`` and
    ``resolver.refresh()``.

    Args:
        monitor: The :class:`PositionMonitorService` whose watch list
            is reloaded on each event.
        resolver: The :class:`PositionResolverService` whose watch list
            is reloaded on each event. Either an instance or ``None``;
            ``None`` is treated as a no-op (the resolver is optional
            and may be disabled by configuration).
    """

    def __init__(
        self,
        monitor: PositionMonitorService,
        resolver: PositionResolverService | None = None,
    ) -> None:
        super().__init__("position_watcher", "Position Watcher")
        self._monitor = monitor
        self._resolver = resolver
        self._bus = get_bus()
        self._listeners: list[Listener] = []
        self._gate = asyncio.Event()

    async def _run(self) -> None:
        """Subscribe to position events and block until cancelled."""
        self._bus.set_loop()
        self._listeners = [
            self._bus.add_listener("Position Watcher", EventType.POSITION_OPENED, self._on_change),
            self._bus.add_listener("Position Watcher", EventType.POSITION_CLOSED, self._on_change),
        ]

        self._mark_running()
        logger.info("PositionWatcher: subscribed and running")

        try:
            await self._gate.wait()
        finally:
            for listener in self._listeners:
                self._bus.remove_listener(listener)
            self._listeners.clear()
            logger.info("PositionWatcher: stopped")

    async def _on_change(self, _payload: Any) -> None:
        """Reload the watch list on both the monitor and the resolver.

        Both refreshes are awaited in sequence. Each is independent:
        a failure in one does not block the other. The payload
        (position id, token, etc.) is intentionally ignored — a
        full reload from the DB is cheap and avoids missing
        cross-position state changes.
        """
        try:
            await self._monitor.refresh()
        except Exception:  # noqa: BLE001
            logger.exception("PositionWatcher: monitor.refresh() failed")
        if self._resolver is not None:
            try:
                await self._resolver.refresh()
            except Exception:  # noqa: BLE001
                logger.exception("PositionWatcher: resolver.refresh() failed")


__all__ = ["PositionWatcher"]
