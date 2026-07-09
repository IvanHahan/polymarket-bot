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
Production code obtains the bus via :func:`get_bus` rather than
constructing :class:`EventBus` directly. By default ``get_bus()``
lazily creates an in-process :class:`EventBus` — this is what every
unit test gets. :func:`weather_forecast.main._build_services` installs
a :class:`~weather_forecast.redis_events.RedisEventBus` instead via
:func:`set_bus`, before any service is constructed, so real runs get
durable cross-restart delivery over Redis Streams while unit tests
keep the simple synchronous in-memory bus with zero setup. Both
implementations satisfy :class:`EventBusProtocol`, so service code
that only calls ``get_bus()`` never needs to know which one it got.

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

import asyncio
import enum
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Protocol, runtime_checkable

from loguru import logger

# Type alias for event handlers. Supports both sync (returns None) and
# async (returns a Coroutine) callables.
EventHandler = Callable[[Any], Any]


# ---------------------------------------------------------------------------
# Event type constants (single source of truth for the entire process)
# ---------------------------------------------------------------------------


class EventType(enum.StrEnum):
    """Well-known event type strings used across services.

    Values are usable as plain strings (``str`` mixin), so they can be
    passed directly to :meth:`EventBus.on` / :meth:`EventBus.emit` /
    :func:`get_bus`.
    """

    POSITION_OPEN_REQUEST = "position_open_request"
    POSITION_CLOSE = "position_close"
    POSITION_OPENED = "position_opened"
    POSITION_CLOSED = "position_closed"
    # Resolution events (T-061: PositionResolverService). Emitted when a
    # Polymarket market resolves and the resolver finalises the open
    # positions tied to it via token redemption (won) or loss recording
    # (lost). The payload is a PositionResolutionEvent; the position
    # is also re-emitted under POSITION_CLOSED so the existing
    # PositionWatcher chain drops the price-monitor's WS subscription.
    POSITION_RESOLVED = "position_resolved"
    # Emitted when a market resolved but the resolver cannot act on it
    # (market was voided / disputed by the UMA oracle, or
    # ``winning_outcome`` is missing from the Gamma response). The
    # operator is alerted and the position is left in the ``open``
    # state for manual review.
    POSITION_RESOLUTION_UNKNOWN = "position_resolution_unknown"
    # Emitted when a winning leg was identified but the on-chain
    # ``clob.redeem`` call failed after all retries. The position is
    # marked as resolved in the DB but the actual USDC transfer is
    # pending; a follow-up retry job or operator action is required.
    POSITION_REDEEM_FAILED = "position_redeem_failed"
    # City discovery / settlement gating (T-066..T-071)
    SETTLEMENT_UNAVAILABLE = "settlement_unavailable"
    STATION_UNMAPPED = "station_unmapped"
    STATION_CONFLICT = "station_conflict"
    CITY_UNKNOWN = "city_unknown"


# ---------------------------------------------------------------------------
# Listener abstraction
# ---------------------------------------------------------------------------


@dataclass
class Listener:
    """A registered event-bus subscriber with introspection metadata.

    One listener represents a single ``(name, event_type, handler)``
    triple. A service that subscribes to multiple events creates one
    :class:`Listener` per event.

    Attributes:
        name: Human-readable subscriber name (e.g. ``"Trading Service"``).
        event_type: The event type string this listener subscribes to.
        handler: The callable invoked when *event_type* is emitted.
        created_at: When this listener was registered (UTC).
        last_received_at: When *handler* was last called, or ``None``
            if it has never been invoked.
    """

    name: str
    event_type: str
    handler: EventHandler
    created_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    last_received_at: datetime | None = None


@runtime_checkable
class EventBusProtocol(Protocol):
    """Structural interface shared by :class:`EventBus` and
    :class:`~weather_forecast.redis_events.RedisEventBus`.

    :func:`get_bus` returns this type. Service code should depend on
    the protocol (or just call ``get_bus()`` without annotating the
    result) rather than importing either concrete class, so it works
    unchanged whichever backend :func:`set_bus` installed.

    ``emit`` stays synchronous and fire-and-forget on both
    implementations — a publish that needs a stronger guarantee
    (awaited until the write actually lands) should call
    :meth:`publish` instead. See :mod:`weather_forecast.redis_events`
    for why this split exists.
    """

    def on(self, event_type: str, handler: EventHandler) -> None: ...

    def off(self, event_type: str, handler: EventHandler) -> None: ...

    def add_listener(self, name: str, event_type: str, handler: EventHandler) -> Listener: ...

    def remove_listener(self, listener: Listener) -> None: ...

    def get_listeners(self) -> list[Listener]: ...

    def emit(self, event_type: str, payload: Any) -> None: ...

    async def publish(self, event_type: str, payload: Any) -> None: ...

    def set_loop(self, loop: asyncio.AbstractEventLoop | None = None) -> None: ...

    def clear(self) -> None: ...

    async def aclose(self) -> None: ...

    def subscribers(self, event_type: str) -> list[EventHandler]: ...

    @property
    def failed_emits(self) -> int: ...

    def __contains__(self, event_type: str) -> bool: ...


class EventBus:
    """Pub/sub bus supporting both sync and async handlers.

    Order semantics: handlers for a given event type are called in the
    order they were subscribed. ``emit()`` iterates over a snapshot
    of the subscriber list, so a handler that subscribes or
    unsubscribes during dispatch does not affect the current call.

    Thread safety
    -------------
    ``emit()`` is safe to call from any thread **after**
    :meth:`set_loop` has been called from the asyncio thread.
    Before ``set_loop`` is called (e.g. during early startup)
    the bus uses the current running loop as a fallback, which is
    only safe from the asyncio thread itself.
    """

    def __init__(self) -> None:
        self._subscribers: dict[str, list[EventHandler]] = {}
        self._listeners: dict[str, list[Listener]] = {}
        self._failed_emits: int = 0
        self._main_loop: asyncio.AbstractEventLoop | None = None

    def set_loop(self, loop: asyncio.AbstractEventLoop | None = None) -> None:
        """Store a reference to the main event loop.

        Must be called from the asyncio thread (typically in a
        service's ``_run()``). Once set, ``emit()`` becomes
        thread-safe for background-thread callers that dispatch
        async handlers.
        """
        self._main_loop = loop or asyncio.get_running_loop()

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

    def add_listener(
        self,
        name: str,
        event_type: str,
        handler: EventHandler,
    ) -> Listener:
        """Register a named listener and subscribe its handler.

        Combines subscription (:meth:`on`) with metadata tracking for
        the Telegram listeners status view.

        Args:
            name: Human-readable subscriber name (e.g. ``"Trading Service"``).
            event_type: Event type string to subscribe to.
            handler: Callable to invoke when *event_type* is emitted.

        Returns:
            The created :class:`Listener` instance (the caller does not
            need to hold a reference; :meth:`remove_listener` matches
            by identity).
        """
        listener = Listener(name=name, event_type=event_type, handler=handler)
        self._listeners.setdefault(event_type, []).append(listener)
        self.on(event_type, handler)
        return listener

    def remove_listener(self, listener: Listener) -> None:
        """Unsubscribe a previously registered listener.

        Matches by identity (the exact :class:`Listener` instance
        returned by :meth:`add_listener`). Idempotent: calling
        ``remove_listener`` twice for the same listener is a no-op.
        """
        listeners = self._listeners.get(listener.event_type)
        if listeners is not None and listener in listeners:
            listeners.remove(listener)
        self.off(listener.event_type, listener.handler)

    def get_listeners(self) -> list[Listener]:
        """Return a flat list of all registered listeners.

        The returned list is a snapshot — mutating it does not affect
        the bus's internal state.
        """
        result: list[Listener] = []
        for ll in self._listeners.values():
            result.extend(ll)
        return result

    def emit(self, event_type: str, payload: Any) -> None:
        """Fire *payload* to all subscribers of *event_type*.

        Sync handlers are called inline. Async handlers are scheduled
        on the main event loop as :class:`asyncio.Task` instances and
        are awaited by the loop — ``emit()`` itself does not block.

        A handler that raises is caught and logged; the next handler
        is still called. The publisher never sees subscriber errors.
        """
        now = datetime.now(UTC)
        for handler in list(self._subscribers.get(event_type, ())):
            try:
                if asyncio.iscoroutinefunction(handler):
                    self._emit_async(handler, payload)
                else:
                    handler(payload)
            except Exception:
                self._failed_emits += 1
                logger.exception(
                    "EventBus: handler for {!r} raised",
                    event_type,
                )
        for listener in self._listeners.get(event_type, ()):
            listener.last_received_at = now

    async def publish(self, event_type: str, payload: Any) -> None:
        """Async alias for :meth:`emit`.

        Exists so callers written against :class:`EventBusProtocol`
        (e.g. the trading-critical publish sites that want a
        guarantee the write actually happened before continuing) can
        ``await bus.publish(...)`` regardless of whether ``get_bus()``
        returned this class or
        :class:`~weather_forecast.redis_events.RedisEventBus`. For
        the in-memory bus, dispatch is already synchronous and
        in-process, so there is nothing to await — this just calls
        :meth:`emit`.
        """
        self.emit(event_type, payload)

    async def aclose(self) -> None:
        """No-op, for interface parity with ``RedisEventBus.aclose``.

        The in-memory bus owns no background tasks or connections to
        tear down.
        """
        return

    def _emit_async(self, handler: EventHandler, payload: Any) -> None:
        """Schedule an async handler on the appropriate event loop."""
        loop = self._main_loop
        if loop is None:
            try:
                loop = asyncio.get_running_loop()
            except RuntimeError:
                logger.warning(
                    "EventBus: no loop available for async handler {!r} — dropping",
                    handler.__name__,
                )
                return

        try:
            current_loop = asyncio.get_running_loop()
        except RuntimeError:
            current_loop = None

        if current_loop is loop:
            loop.create_task(handler(payload))
        else:
            asyncio.run_coroutine_threadsafe(handler(payload), loop)

    def clear(self) -> None:
        """Remove all subscribers and listeners.

        Defensive cleanup. Called on shutdown so the bus does not
        hold references to dead handlers if a service fails to
        unsubscribe in its ``finally`` block.
        """
        self._subscribers.clear()
        self._listeners.clear()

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


# ---------------------------------------------------------------------------
# Singleton accessor
# ---------------------------------------------------------------------------

_bus_instance: EventBusProtocol | None = None


def get_bus() -> EventBusProtocol:
    """Return the process-global event bus singleton.

    Lazily creates an in-process :class:`EventBus` on first access if
    nothing else has installed a bus via :func:`set_bus`. Production
    code should always call ``get_bus()`` rather than passing a
    ``bus`` reference through constructors and function parameters.
    """
    global _bus_instance
    if _bus_instance is None:
        _bus_instance = EventBus()
    return _bus_instance


def set_bus(bus: EventBusProtocol) -> None:
    """Install *bus* as the process-global singleton.

    Called once from :func:`weather_forecast.main._build_services`
    with a :class:`~weather_forecast.redis_events.RedisEventBus`
    before any service is constructed (services read the singleton
    in their ``__init__`` via :func:`get_bus`). Not needed by tests,
    which get the default in-memory :class:`EventBus` unless they
    call this explicitly.
    """
    global _bus_instance
    _bus_instance = bus


def reset_bus() -> None:
    """Clear the singleton (for testing)."""
    global _bus_instance
    _bus_instance = None


__all__ = [
    "EventBus",
    "EventBusProtocol",
    "EventHandler",
    "EventType",
    "Listener",
    "get_bus",
    "reset_bus",
    "set_bus",
]
