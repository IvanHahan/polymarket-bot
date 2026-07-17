"""Redis Streams-backed event bus — the cross-restart-durable transport.

Drop-in for :class:`weather_forecast.events.EventBus` (same
:class:`~weather_forecast.events.EventBusProtocol` surface:
``on``/``off``/``add_listener``/``remove_listener``/``get_listeners``/
``emit``/``publish``/``clear``/``subscribers``/``failed_emits``/
``__contains__``), installed in place of it via
:func:`weather_forecast.events.set_bus` from
:func:`weather_forecast.main._build_services`. Service code never
imports this module directly — it only ever calls
:func:`weather_forecast.events.get_bus`.

Why Streams, not Pub/Sub
------------------------
Redis Pub/Sub is fire-and-forget: a subscriber that isn't connected at
publish time simply never sees the message. For a trading bot that is
unacceptable — a missed ``position_open_request`` is a missed trade,
not a missed log line. Redis Streams persist entries until a consumer
group acknowledges them, so a service that is briefly down (crash,
manual restart from the operator bot) catches up on whatever
accumulated the moment it resubscribes, instead of losing it forever.

Design
------
- **One stream per event type**: ``events:{event_type}``.
- **One consumer group per subscriber name**: the ``name`` passed to
  :meth:`RedisEventBus.add_listener` (e.g. ``"Trading Service"``) is
  slugified into the Redis consumer group id. Different names on the
  same stream fan out (each gets its own copy, e.g. both
  the position monitor / resolver and ``TelegramNotifier`` see every
  ``position_opened``); the same name across multiple process
  instances would load-balance (only relevant once this process is
  actually split — see AGENTS.md).
- **One background asyncio task per (event_type, group)**, spawned on
  first ``add_listener`` for that pair and cancelled when the last
  handler for it is removed. Each task owns a long-lived
  ``XREADGROUP`` loop and dispatches to the locally registered
  handler(s) directly — no thread hop, no ``set_loop()`` needed
  (``set_loop`` is kept as a no-op purely for interface parity, since
  every ``Service`` calls it unconditionally today).
- **At-least-once delivery, but no backlog queue.** A message is
  ``XACK``-ed after its handlers have all run, *regardless of whether
  a handler raised* — this mirrors the in-memory bus's existing "log
  and move on" exception isolation rather than introducing
  redelivery-loop / dead-letter machinery (out of scope for this
  pass; see AGENTS.md follow-ups). The result: redelivery only
  happens if the *process* dies between a handler completing and the
  ``XACK`` landing, not on ordinary handler bugs. Because delivery is
  at-least-once, handlers that mutate state
  (``TradingService._on_open_request`` / ``_on_close_request``) must
  be idempotent against being called twice with the same payload —
  see the DB-state checks in ``trading_service.py``
  (``has_open_leg_for_token`` / "no open legs left") that double as
  this guard. Separately, a consumer never works through a backlog:
  if more than one message has accumulated on a ``(event_type,
  group)`` by the time a read happens (because the previous dispatch
  was still running), only the *newest* is handed to its handlers —
  the rest are ``XACK``-ed and dropped *without* running handlers
  (see :attr:`RedisEventBus.discarded_while_busy`). A consumer that
  is busy never builds up a queue of stale work to grind through
  later; it always acts on the freshest state once it comes up for
  air (a trading signal's value is time-sensitive — an older queued
  request is never preferable to a newer one for the same decision).
- **Payloads must be JSON-safe.** Each entry is one
  :class:`~weather_forecast.models.event_envelope.EventEnvelope`,
  stored as a single ``data`` field containing
  ``model_dump_json()``. This was already true in practice for every
  current payload; it is now an enforced constraint of the transport.

``emit`` vs. ``publish``
------------------------
``emit()`` stays synchronous and fire-and-forget (schedules the
``XADD`` as a background task) so every existing call site
(``self._bus.emit(...)``, many of them in code that cannot ``await``,
e.g. a sync WebSocket callback) keeps working unmodified. The
trade-off: if the process crashes in the narrow window between
``emit()`` returning and the background task's ``XADD`` actually
completing, that event is lost — the same zero-durability floor the
in-memory bus already has today, just with a much smaller window.
Call sites that can ``await`` and want that window closed entirely
(the trading signal path) use :meth:`publish` directly instead.
"""

from __future__ import annotations

import asyncio
import re
import socket
import uuid
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, cast

import redis.exceptions
from loguru import logger

from weather_forecast.db import redis_client as db_redis_client
from weather_forecast.events import EventHandler, Listener
from weather_forecast.models.event_envelope import EventEnvelope

if TYPE_CHECKING:
    from redis.asyncio import Redis

# ``xreadgroup``'s stub return type is a broad union covering every
# RESP encoding mode the client supports; with ``decode_responses=True``
# (the only mode this project's Redis client is built with — see
# db/redis_client.py) it is always this shape at runtime.
_XReadGroupResponse = list[tuple[str, list[tuple[str, dict[str, str]]]]]

# Approximate cap on entries retained per stream (``XADD ... MAXLEN ~``).
# These are low-volume, single-operator event streams (position
# lifecycle events, a handful per trading run); this is just a safety
# net against unbounded growth if a consumer group falls permanently
# behind, not a tuned throughput parameter.
_STREAM_MAXLEN = 10_000

# Max entries fetched per XREADGROUP call. This must comfortably cover
# any realistic backlog for these low-volume streams so the "discard
# everything but the oldest" logic in _consume_loop sees the *whole*
# pile-up in one read, not just a chunk of it.
_READ_COUNT = 1_000

# Block duration (ms) for each XREADGROUP poll against a real Redis
# server. Just caps how long a consumer loop can be blocked inside one
# call — cancellation (service stop) interrupts it immediately
# regardless of this value.
#
# This MUST stay safely *below* the shared client's
# ``db.redis_client.SOCKET_TIMEOUT_SECONDS``: that's a client-side
# socket read timeout enforced by redis-py itself, independent of the
# server-side BLOCK argument above. If BLOCK_MS were allowed to reach
# (or exceed) the socket timeout, the client would raise a spurious
# ``redis.exceptions.TimeoutError`` on essentially every empty poll —
# the client-side deadline fires before the server's own block
# naturally expires, which looks exactly like a Redis outage in the
# logs but is really just this constant being misconfigured relative
# to the client's timeout (this bit us in production once already).
# Deriving from the shared constant (rather than a second hardcoded
# number) means the two can't drift back out of sync.
_BLOCK_MARGIN_SECONDS = 1.0
_BLOCK_MS = int((db_redis_client.SOCKET_TIMEOUT_SECONDS - _BLOCK_MARGIN_SECONDS) * 1000)

# Explicit yield after an empty read. Real Redis honours ``block`` and
# so already suspends the coroutine for up to _BLOCK_MS; this sleep is
# a defensive floor for any client (fakeredis in tests included) whose
# blocking read returns immediately instead of actually waiting —
# without it, a `while True: await xreadgroup(...)` never hits a real
# suspension point and starves the event loop instead of cooperating.
_EMPTY_POLL_SLEEP_SECONDS = 0.05

# Group used by ``on()``/``off()`` calls that bypass ``add_listener``
# and so carry no subscriber name to derive a group id from. Only the
# no-name low-level API needs this; every production subscriber in
# this codebase uses ``add_listener``.
_ANONYMOUS_GROUP = "_anonymous"


def _stream_key(event_type: str) -> str:
    return f"events:{event_type}"


def _slugify(name: str) -> str:
    """Turn a human-readable listener name into a Redis-safe group id."""
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    return slug or "default"


class RedisEventBus:
    """Event bus backed by Redis Streams. See module docstring for design.

    Args:
        redis: The shared async Redis client (same instance used for
            the PnL cache and position locks).
    """

    def __init__(self, redis: Redis) -> None:
        self._redis = redis
        # (event_type, group) -> handlers registered under that name.
        self._handlers: dict[tuple[str, str], list[EventHandler]] = {}
        # (event_type, group) -> the XREADGROUP consumer task for it.
        self._tasks: dict[tuple[str, str], asyncio.Task[None]] = {}
        # event_type -> Listener metadata, for get_listeners() / status screens.
        self._listeners: dict[str, list[Listener]] = {}
        self._failed_emits = 0
        self._discarded_while_busy = 0
        self._consumer_name = f"{socket.gethostname()}-{id(self)}"

    # ------------------------------------------------------------------
    # Interface parity no-ops
    # ------------------------------------------------------------------

    def set_loop(self, loop: asyncio.AbstractEventLoop | None = None) -> None:
        """No-op. Each consumer task already runs on its own creator's loop.

        Kept because every :class:`~weather_forecast.services.service.Service`
        calls ``self._bus.set_loop()`` unconditionally today.
        """
        return

    # ------------------------------------------------------------------
    # Low-level subscribe API (prefer add_listener; see _ANONYMOUS_GROUP)
    # ------------------------------------------------------------------

    def on(self, event_type: str, handler: EventHandler) -> None:
        """Subscribe *handler* under the shared anonymous group.

        Prefer :meth:`add_listener` in production code — it gives the
        subscription a name, which becomes its own consumer group (so
        it fans out correctly alongside other named subscribers) and
        shows up in the operator's listener status screen. ``on()`` is
        kept for interface parity with :class:`EventBus` and for
        tests that don't care about a name.
        """
        self._subscribe(event_type, _ANONYMOUS_GROUP, handler)

    def off(self, event_type: str, handler: EventHandler) -> None:
        """Unsubscribe *handler* from the shared anonymous group."""
        self._unsubscribe(event_type, _ANONYMOUS_GROUP, handler)

    # ------------------------------------------------------------------
    # Named listener API (used by every Service today)
    # ------------------------------------------------------------------

    def add_listener(self, name: str, event_type: str, handler: EventHandler) -> Listener:
        """Register a named listener and subscribe its handler.

        The consumer group id is derived from *name*. Two listeners
        with different names on the same *event_type* each get their
        own group and therefore their own copy of every message
        (fan-out); re-registering the same name (e.g. after a
        restart) rejoins the same group and resumes from wherever
        that group's cursor left off.
        """
        group = _slugify(name)
        listener = Listener(name=name, event_type=event_type, handler=handler)
        self._listeners.setdefault(event_type, []).append(listener)
        self._subscribe(event_type, group, handler)
        return listener

    def remove_listener(self, listener: Listener) -> None:
        """Unsubscribe a previously registered listener. Idempotent."""
        listeners = self._listeners.get(listener.event_type)
        if listeners is not None and listener in listeners:
            listeners.remove(listener)
        self._unsubscribe(listener.event_type, _slugify(listener.name), listener.handler)

    def get_listeners(self) -> list[Listener]:
        """Return a flat snapshot of all registered listeners."""
        result: list[Listener] = []
        for ll in self._listeners.values():
            result.extend(ll)
        return result

    # ------------------------------------------------------------------
    # Publish
    # ------------------------------------------------------------------

    def emit(self, event_type: str, payload: Any) -> None:  # noqa: ANN401
        """Fire-and-forget publish. See module docstring for the trade-off."""
        asyncio.create_task(self.publish(event_type, payload), name=f"redis-bus-emit:{event_type}")

    async def publish(self, event_type: str, payload: Any) -> None:  # noqa: ANN401
        """Publish *payload* to ``events:{event_type}`` and wait for the write.

        A publish failure (Redis unreachable, etc.) is caught, logged,
        and counted in :attr:`failed_emits` — mirroring the in-memory
        bus's "the publisher never sees subscriber/transport errors"
        contract — rather than raised to the caller.
        """
        envelope = EventEnvelope(
            event_id=str(uuid.uuid4()),
            event_type=event_type,
            emitted_at=datetime.now(UTC),
            payload=payload if isinstance(payload, dict) else {"value": payload},
        )
        try:
            await self._redis.xadd(
                _stream_key(event_type),
                {"data": envelope.model_dump_json()},
                maxlen=_STREAM_MAXLEN,
                approximate=True,
            )
        except Exception:
            self._failed_emits += 1
            logger.exception("RedisEventBus: publish failed for {!r}", event_type)

    # ------------------------------------------------------------------
    # Shutdown / introspection
    # ------------------------------------------------------------------

    async def aclose(self) -> None:
        """Cancel every consumer task and wait for them to finish.

        Call once during process shutdown, before the shared Redis
        client is closed (see ``weather_forecast.main.amain``).
        """
        tasks = list(self._tasks.values())
        self._tasks.clear()
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    def clear(self) -> None:
        """Best-effort sync cleanup: cancel tasks (without awaiting) and

        drop all local state. Prefer :meth:`aclose` for a clean async
        shutdown; this exists for interface parity with
        :meth:`EventBus.clear` and emergency/test teardown.
        """
        for task in self._tasks.values():
            task.cancel()
        self._tasks.clear()
        self._handlers.clear()
        self._listeners.clear()

    def subscribers(self, event_type: str) -> list[EventHandler]:
        """Return every handler subscribed to *event_type*, across all groups."""
        result: list[EventHandler] = []
        for (et, _group), handlers in self._handlers.items():
            if et == event_type:
                result.extend(handlers)
        return result

    @property
    def failed_emits(self) -> int:
        """Count of publish failures and handler exceptions since construction."""
        return self._failed_emits

    @property
    def discarded_while_busy(self) -> int:
        """Count of messages dropped because a backlog built up while busy.

        See the "no backlog queue" section of the module docstring.
        Distinct from :attr:`failed_emits`: these are not errors, just
        the deliberate "process the oldest, drop the rest" policy.
        """
        return self._discarded_while_busy

    def __contains__(self, event_type: str) -> bool:
        return event_type in self._listeners or any(
            et == event_type for et, _group in self._handlers
        )

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------

    def _subscribe(self, event_type: str, group: str, handler: EventHandler) -> None:
        key = (event_type, group)
        handlers = self._handlers.setdefault(key, [])
        if handler not in handlers:
            handlers.append(handler)
        if key not in self._tasks:
            self._tasks[key] = asyncio.create_task(
                self._consume_loop(event_type, group),
                name=f"redis-bus-consume:{event_type}:{group}",
            )

    def _unsubscribe(self, event_type: str, group: str, handler: EventHandler) -> None:
        key = (event_type, group)
        handlers = self._handlers.get(key)
        if handlers is not None and handler in handlers:
            handlers.remove(handler)
        if handlers is not None and not handlers:
            task = self._tasks.pop(key, None)
            if task is not None:
                task.cancel()

    async def _consume_loop(self, event_type: str, group: str) -> None:
        """Long-lived ``XREADGROUP`` loop for one (event_type, group) pair."""
        stream = _stream_key(event_type)
        try:
            await self._redis.xgroup_create(stream, group, id="0", mkstream=True)
        except redis.exceptions.ResponseError as exc:
            if "BUSYGROUP" not in str(exc):
                raise

        while True:
            try:
                response = cast(
                    "_XReadGroupResponse",
                    await self._redis.xreadgroup(
                        group,
                        self._consumer_name,
                        {stream: ">"},
                        count=_READ_COUNT,
                        block=_BLOCK_MS,
                    ),
                )
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception(
                    "RedisEventBus: XREADGROUP failed for {!r}/{!r}; retrying", event_type, group
                )
                await asyncio.sleep(1.0)
                continue

            if not response:
                # See _EMPTY_POLL_SLEEP_SECONDS: guarantees a real
                # suspension point even against a client that doesn't
                # honour `block`.
                await asyncio.sleep(_EMPTY_POLL_SLEEP_SECONDS)
                continue

            for _stream_name, messages in response:
                if not messages:
                    continue
                # Only the newest message is dispatched; anything else
                # that piled up while the previous dispatch was still
                # running is dropped, not queued for a later turn — a
                # busy consumer always acts on the freshest state, not
                # stale queued-up ones. See the "no backlog queue"
                # section of the module docstring.
                message_id, fields = messages[-1]
                stale = messages[:-1]
                if stale:
                    self._discarded_while_busy += len(stale)
                    for stale_id, _stale_fields in stale:
                        await self._redis.xack(stream, group, stale_id)
                    logger.info(
                        "RedisEventBus: dropping {} message(s) on {!r}/{!r} (busy); "
                        "processing only the newest ({!r})",
                        len(stale),
                        event_type,
                        group,
                        message_id,
                    )
                await self._dispatch(stream, group, event_type, message_id, fields)

    async def _dispatch(
        self,
        stream: str,
        group: str,
        event_type: str,
        message_id: str,
        fields: dict[str, str],
    ) -> None:
        """Decode one Stream entry, run its handlers, then XACK.

        Acked unconditionally (even if a handler raised) — see the
        "At-least-once delivery" section of the module docstring for
        why this does not attempt retry/dead-letter in this pass.
        """
        now = datetime.now(UTC)
        try:
            envelope = EventEnvelope.model_validate_json(fields["data"])
        except Exception:
            logger.exception("RedisEventBus: malformed envelope on {!r}; dropping", stream)
            await self._redis.xack(stream, group, message_id)
            return

        for handler in list(self._handlers.get((event_type, group), ())):
            try:
                if asyncio.iscoroutinefunction(handler):
                    await handler(envelope.payload)
                else:
                    handler(envelope.payload)
            except Exception:
                self._failed_emits += 1
                logger.exception(
                    "RedisEventBus: handler for {!r} (group={!r}) raised", event_type, group
                )

        for listener in self._listeners.get(event_type, ()):
            if _slugify(listener.name) == group:
                listener.last_received_at = now

        await self._redis.xack(stream, group, message_id)


__all__ = ["RedisEventBus"]
