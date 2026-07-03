"""In-process pub/sub event bus.

A simple synchronous publish/subscribe bus for in-process events. The bus
is the transport between :class:`~weather_forecast.service.Service`
instances: services subscribe in their ``_run`` coroutine, unsubscribe
in their ``finally`` block, and emit events via the bus when they have
something to say.

Design
------
- **Sync dispatch.** ``emit()`` calls each handler synchronously. If a
  handler needs to do async work (e.g., a CLOB call), it should
  ``asyncio.create_task`` the work and return immediately. This keeps
  the publisher's loop unblocked by a slow subscriber.
- **Exception isolation.** A handler that raises does not abort the
  ``emit()`` call. The exception is logged, the ``failed_emits`` counter
  is incremented, and the next handler is still called. The publisher
  never sees subscriber errors.
- **Idempotent subscribe / unsubscribe.** Calling ``on()`` with the
  same handler twice is a no-op (the handler is subscribed once).
  Calling ``off()`` for a handler that is not subscribed is also a
  no-op. This makes the "subscribe in ``_run`` / unsubscribe in
  ``finally``" pattern safe across restarts.
- **Single-loop only.** The bus is intended for use within a single
  asyncio event loop. It is not thread-safe. If you need to dispatch
  from a worker thread, marshal the call to the loop first
  (``asyncio.run_coroutine_threadsafe``) or add a ``threading.Lock``
  around the ``_subscribers`` dict.

Lifecycle
---------
The bus is constructed in :func:`weather_forecast.main.amain` and passed
to services via constructor injection. It is **not** a
:class:`~weather_forecast.service.Service` — it has no async body, no
failure mode, and no useful status. It is infrastructure, like
``Settings`` or ``ClobClientWrapper``.

Example
-------
::

    bus = EventBus()

    def on_price_tick(tick):
        print(f"price: {tick['price']}")

    bus.on("price_tick", on_price_tick)
    bus.emit("price_tick", {"token_id": "tk", "price": 0.5})
    bus.off("price_tick", on_price_tick)
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

logger = logging.getLogger(__name__)

# Type alias for event handlers. Sync callables that take a single
# payload argument. The bus does not validate the payload shape;
# subscribers are responsible for narrowing the type.
EventHandler = Callable[[Any], None]


class EventBus:
    """Synchronous in-process pub/sub bus.

    Order semantics: handlers for a given event type are called in the
    order they were subscribed. ``emit()`` iterates over a snapshot
    of the subscriber list, so a handler that subscribes or
    unsubscribes during dispatch does not affect the current call.

    Thread safety: not thread-safe. Use within a single asyncio
    event loop.
    """

    def __init__(self) -> None:
        self._subscribers: dict[str, list[EventHandler]] = {}
        self._failed_emits: int = 0

    def on(self, event_type: str, handler: EventHandler) -> None:
        """Subscribe *handler* to events of *event_type*.

        Idempotent: subscribing the same handler twice is a no-op
        (the handler is subscribed once). This makes the
        "subscribe in ``_run`` / unsubscribe in ``finally``" pattern
        safe against accidental double-subscribe on restart.
        """
        handlers = self._subscribers.setdefault(event_type, [])
        if handler not in handlers:
            handlers.append(handler)

    def off(self, event_type: str, handler: EventHandler) -> None:
        """Unsubscribe *handler* from events of *event_type*.

        Idempotent: unsubscribing a handler that is not subscribed
        is a no-op. The event type entry remains in the bus (with
        an empty handler list) so callers can distinguish "never
        subscribed" from "subscribed, then unsubscribed".
        """
        handlers = self._subscribers.get(event_type)
        if handlers is not None and handler in handlers:
            handlers.remove(handler)

    def emit(self, event_type: str, payload: Any) -> None:
        """Fire *payload* to all subscribers of *event_type*.

        Handlers are called in subscription order. A handler that
        raises is caught and logged; the next handler is still
        called. The publisher never sees subscriber errors.
        """
        # Snapshot the list so handlers can subscribe / unsubscribe
        # during dispatch without affecting this iteration.
        for handler in list(self._subscribers.get(event_type, ())):
            try:
                handler(payload)
            except Exception:
                self._failed_emits += 1
                logger.exception(
                    "EventBus: handler for %r raised",
                    event_type,
                )

    def clear(self) -> None:
        """Remove all subscribers.

        Defensive cleanup. Called on shutdown so the bus does not
        hold references to dead handlers if a service fails to
        unsubscribe in its ``finally`` block.
        """
        self._subscribers.clear()

    def subscribers(self, event_type: str) -> list[EventHandler]:
        """Return a copy of the subscriber list for *event_type*.

        Returns an empty list if no handlers are subscribed. The
        returned list is a snapshot — mutating it does not affect
        the bus's internal state.
        """
        return list(self._subscribers.get(event_type, ()))

    @property
    def failed_emits(self) -> int:
        """Number of handler calls that raised since bus construction.

        Useful for diagnostics: if this counter is climbing, a
        subscriber is broken and the operator should check the log.
        """
        return self._failed_emits

    def __contains__(self, event_type: str) -> bool:
        """Return True if *event_type* has been subscribed to at least once.

        An event type that was subscribed and then had all its
        handlers unsubscribed is still considered "in" the bus —
        the entry is preserved (with an empty handler list) so
        callers can distinguish "never subscribed" from
        "subscribed, then fully unsubscribed". Use
        :meth:`subscribers` to check the actual handler count.
        """
        return event_type in self._subscribers


__all__ = ["EventBus", "EventHandler"]
