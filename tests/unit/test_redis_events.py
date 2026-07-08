"""Unit tests for :class:`weather_forecast.redis_events.RedisEventBus`.

Uses :class:`fakeredis.aioredis.FakeRedis` (same pattern as
``tests/unit/db/test_position_lock.py``) so Stream/consumer-group
semantics run against a real (if in-memory) implementation rather than
mocks. A separate integration test against a real Redis is out of
scope for this pass — see ``tests/integration/test_redis.py`` for the
existing gated-on-``REDIS_TEST_URL`` pattern this could extend to.

What's exercised
-----------------
- ``add_listener`` / ``emit`` / ``publish`` round-trip, sync and async
  handlers
- Two differently-named listeners on the same event type both receive
  their own copy (fan-out via distinct consumer groups)
- ``remove_listener`` stops delivery
- A handler exception is isolated (logged, ``failed_emits``
  incremented) and does not stop the consumer loop
- **Durability**: an event published while nothing is subscribed is
  still delivered once a listener resubscribes under the same name —
  the property the in-process ``EventBus`` cannot offer and the whole
  reason this transport exists
- ``get_listeners`` / ``subscribers`` / ``__contains__`` / ``clear`` /
  ``aclose`` interface parity with ``EventBus``
"""

from __future__ import annotations

import asyncio
import os
from typing import Any

os.environ["_WEATHER_BOT_SKIP_IMPORT_VALIDATION"] = "1"

import fakeredis.aioredis
import pytest

from weather_forecast.events import Listener
from weather_forecast.redis_events import RedisEventBus

# Generous relative to _EMPTY_POLL_SLEEP_SECONDS (0.05s) so a consumer
# loop has had several poll iterations to pick up a published event.
_SETTLE_SECONDS = 0.3


async def _settle() -> None:
    await asyncio.sleep(_SETTLE_SECONDS)


@pytest.fixture
async def fake_redis() -> Any:
    client = fakeredis.aioredis.FakeRedis(decode_responses=True)
    try:
        yield client
    finally:
        await client.aclose()


@pytest.fixture
async def bus(fake_redis: Any) -> Any:
    b = RedisEventBus(fake_redis)
    try:
        yield b
    finally:
        await b.aclose()


# ---------------------------------------------------------------------------
# Basic publish/subscribe round trip
# ---------------------------------------------------------------------------


class TestRoundTrip:
    async def test_add_listener_returns_listener(self, bus: RedisEventBus) -> None:
        listener = bus.add_listener("Test Service", "evt", lambda _p: None)
        assert isinstance(listener, Listener)
        assert listener.name == "Test Service"
        assert listener.event_type == "evt"

    async def test_sync_handler_receives_published_payload(self, bus: RedisEventBus) -> None:
        received: list[Any] = []
        bus.add_listener("Test Service", "evt", lambda p: received.append(p))
        await bus.publish("evt", {"price": 0.5})
        await _settle()
        assert received == [{"price": 0.5}]

    async def test_async_handler_receives_published_payload(self, bus: RedisEventBus) -> None:
        received: list[Any] = []

        async def handler(payload: Any) -> None:
            received.append(payload)

        bus.add_listener("Test Service", "evt", handler)
        await bus.publish("evt", {"price": 0.5})
        await _settle()
        assert received == [{"price": 0.5}]

    async def test_emit_is_fire_and_forget_but_still_delivers(self, bus: RedisEventBus) -> None:
        received: list[Any] = []
        bus.add_listener("Test Service", "evt", lambda p: received.append(p))
        bus.emit("evt", {"n": 1})
        await _settle()
        assert received == [{"n": 1}]

    async def test_payload_round_trips_through_json_envelope(self, bus: RedisEventBus) -> None:
        received: list[Any] = []
        bus.add_listener("Test Service", "evt", lambda p: received.append(p))
        payload = {"nested": {"key": [1, 2, 3]}, "flag": True}
        await bus.publish("evt", payload)
        await _settle()
        assert received == [payload]

    async def test_different_event_types_isolated(self, bus: RedisEventBus) -> None:
        a: list[Any] = []
        b: list[Any] = []
        bus.add_listener("Svc", "evt_a", lambda p: a.append(p))
        bus.add_listener("Svc", "evt_b", lambda p: b.append(p))
        await bus.publish("evt_a", {"v": 1})
        await _settle()
        assert a == [{"v": 1}]
        assert b == []


# ---------------------------------------------------------------------------
# Fan-out (distinct names -> distinct consumer groups)
# ---------------------------------------------------------------------------


class TestFanOut:
    async def test_two_named_listeners_both_receive_the_same_event(
        self, bus: RedisEventBus
    ) -> None:
        """Mirrors PositionWatcher + TelegramNotifier both subscribing to
        position_opened: distinct names must each get their own copy."""
        watcher_seen: list[Any] = []
        notifier_seen: list[Any] = []
        bus.add_listener("Position Watcher", "position_opened", lambda p: watcher_seen.append(p))
        bus.add_listener("Telegram Notifier", "position_opened", lambda p: notifier_seen.append(p))
        await bus.publish("position_opened", {"position_id": 1})
        await _settle()
        assert watcher_seen == [{"position_id": 1}]
        assert notifier_seen == [{"position_id": 1}]


# ---------------------------------------------------------------------------
# Unsubscribe
# ---------------------------------------------------------------------------


class TestRemoveListener:
    async def test_remove_listener_stops_delivery(self, bus: RedisEventBus) -> None:
        received: list[Any] = []
        listener = bus.add_listener("Svc", "evt", lambda p: received.append(p))
        await bus.publish("evt", {"n": 1})
        await _settle()
        assert received == [{"n": 1}]

        bus.remove_listener(listener)
        await bus.publish("evt", {"n": 2})
        await _settle()
        # Nothing new delivered — the consumer task for this group was cancelled.
        assert received == [{"n": 1}]

    async def test_remove_listener_is_idempotent(self, bus: RedisEventBus) -> None:
        listener = bus.add_listener("Svc", "evt", lambda _p: None)
        bus.remove_listener(listener)
        bus.remove_listener(listener)  # should not raise

    async def test_get_listeners_reflects_add_and_remove(self, bus: RedisEventBus) -> None:
        listener = bus.add_listener("Svc", "evt", lambda _p: None)
        assert listener in bus.get_listeners()
        bus.remove_listener(listener)
        assert listener not in bus.get_listeners()


# ---------------------------------------------------------------------------
# Exception isolation
# ---------------------------------------------------------------------------


class TestExceptionIsolation:
    async def test_handler_exception_does_not_stop_consumer_loop(self, bus: RedisEventBus) -> None:
        received: list[Any] = []

        def boom(_p: Any) -> None:
            raise RuntimeError("boom")

        bus.add_listener("Svc", "evt", boom)
        bus.add_listener("Svc2", "evt", lambda p: received.append(p))

        await bus.publish("evt", {"n": 1})
        await _settle()
        # The failing listener's group didn't take down the other
        # listener's independent consumer task.
        assert received == [{"n": 1}]
        assert bus.failed_emits == 1

        # The same (failing) group keeps processing subsequent events too.
        await bus.publish("evt", {"n": 2})
        await _settle()
        assert received == [{"n": 1}, {"n": 2}]
        assert bus.failed_emits == 2

    async def test_publish_failure_is_counted_not_raised(self, bus: RedisEventBus) -> None:
        async def boom_xadd(*_args: Any, **_kwargs: Any) -> None:
            raise ConnectionError("redis down")

        bus._redis.xadd = boom_xadd  # type: ignore[method-assign]
        await bus.publish("evt", {"n": 1})  # must not raise
        assert bus.failed_emits == 1


# ---------------------------------------------------------------------------
# Backlog discard: a busy consumer drops piled-up messages, it doesn't
# queue them for later
# ---------------------------------------------------------------------------


class TestBacklogDiscard:
    async def test_only_newest_processed_when_backlog_preexists(self, fake_redis: Any) -> None:
        """If several messages are already queued by the time a
        consumer group first reads, only the newest is dispatched —
        the rest are dropped, not run afterward."""
        for i in range(3):
            await fake_redis.xadd("events:evt", {"data": _envelope_json("evt", {"n": i})})

        received: list[Any] = []
        bus = RedisEventBus(fake_redis)
        bus.add_listener("Svc", "evt", lambda p: received.append(p))
        await _settle()

        assert received == [{"n": 2}]
        assert bus.discarded_while_busy == 2
        await bus.aclose()

    async def test_discarded_messages_are_acked_not_left_pending(self, fake_redis: Any) -> None:
        """Discarded entries must be ack'd — otherwise they would sit
        in the group's pending list forever instead of being dropped
        cleanly."""
        for i in range(3):
            await fake_redis.xadd("events:evt", {"data": _envelope_json("evt", {"n": i})})

        bus = RedisEventBus(fake_redis)
        bus.add_listener("Svc", "evt", lambda _p: None)
        await _settle()
        await bus.aclose()

        pending = await fake_redis.xpending("events:evt", "svc")
        assert pending["pending"] == 0

    async def test_no_discard_when_events_are_spaced_out(self, bus: RedisEventBus) -> None:
        """The normal, non-backlogged case is unaffected: one event at
        a time, fully settled between each, is never discarded."""
        received: list[Any] = []
        bus.add_listener("Svc", "evt", lambda p: received.append(p))
        await bus.publish("evt", {"n": 1})
        await _settle()
        await bus.publish("evt", {"n": 2})
        await _settle()

        assert received == [{"n": 1}, {"n": 2}]
        assert bus.discarded_while_busy == 0


# ---------------------------------------------------------------------------
# Durability: the whole point of Streams over Pub/Sub or the in-memory bus
# ---------------------------------------------------------------------------


class TestDurability:
    async def test_event_published_while_unsubscribed_is_delivered_on_resubscribe(
        self, fake_redis: Any
    ) -> None:
        """Simulates a service being down when an event fires, then
        restarting: the event must still be delivered, not lost."""
        bus1 = RedisEventBus(fake_redis)
        received: list[Any] = []
        listener = bus1.add_listener("Trading Service", "position_open_request", received.append)
        await bus1.publish("position_open_request", {"run_id": "r1"})
        await _settle()
        assert received == [{"run_id": "r1"}]

        # "Service goes down": consumer task stopped, but the Redis
        # consumer group itself persists independently of this Python
        # object (see module docstring — that's the point).
        bus1.remove_listener(listener)
        await bus1.aclose()

        # An event fires while nobody is consuming — this is exactly
        # what the in-process EventBus would silently drop forever.
        await fake_redis.xadd(
            "events:position_open_request",
            {"data": _envelope_json("position_open_request", {"run_id": "run2"})},
        )

        # "Service restarts": a brand new RedisEventBus instance (same
        # Redis, same consumer group name) picks up right where the
        # group's cursor was left, including the backlog entry above.
        bus2 = RedisEventBus(fake_redis)
        received2: list[Any] = []
        bus2.add_listener("Trading Service", "position_open_request", received2.append)
        await _settle()
        assert received2 == [{"run_id": "run2"}]
        await bus2.aclose()


def _envelope_json(event_type: str, payload: dict[str, Any]) -> str:
    from weather_forecast.models.event_envelope import EventEnvelope

    return EventEnvelope(
        event_id="test-id",
        event_type=event_type,
        payload=payload,
    ).model_dump_json()


# ---------------------------------------------------------------------------
# Interface parity: subscribers / __contains__ / clear / aclose
# ---------------------------------------------------------------------------


class TestInterfaceParity:
    async def test_subscribers_returns_handlers_for_event_type(self, bus: RedisEventBus) -> None:
        def h1(_p: Any) -> None: ...
        def h2(_p: Any) -> None: ...

        bus.add_listener("Svc1", "evt", h1)
        bus.add_listener("Svc2", "evt", h2)
        subs = bus.subscribers("evt")
        assert h1 in subs
        assert h2 in subs
        assert len(subs) == 2

    async def test_contains_true_after_add_listener(self, bus: RedisEventBus) -> None:
        assert "evt" not in bus
        bus.add_listener("Svc", "evt", lambda _p: None)
        assert "evt" in bus

    async def test_on_off_low_level_api(self, bus: RedisEventBus) -> None:
        received: list[Any] = []
        handler = received.append
        bus.on("evt", handler)
        await bus.publish("evt", {"n": 1})
        await _settle()
        assert received == [{"n": 1}]

        bus.off("evt", handler)
        await bus.publish("evt", {"n": 2})
        await _settle()
        assert received == [{"n": 1}]

    async def test_clear_cancels_tasks_and_drops_state(self, bus: RedisEventBus) -> None:
        bus.add_listener("Svc", "evt", lambda _p: None)
        assert bus.get_listeners()
        bus.clear()
        assert bus.get_listeners() == []
        assert bus.subscribers("evt") == []

    async def test_set_loop_is_a_harmless_noop(self, bus: RedisEventBus) -> None:
        bus.set_loop()  # must not raise
        bus.set_loop(asyncio.get_running_loop())  # must not raise

    async def test_aclose_stops_all_consumer_tasks(self, fake_redis: Any) -> None:
        bus = RedisEventBus(fake_redis)
        received: list[Any] = []
        bus.add_listener("Svc", "evt", lambda p: received.append(p))
        await bus.aclose()

        await fake_redis.xadd("events:evt", {"data": _envelope_json("evt", {"n": "after-close"})})
        await _settle()
        # No consumer task is running anymore to pick this up.
        assert received == []
