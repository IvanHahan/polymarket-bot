"""Unit tests for the in-process event bus (T-050)."""

from __future__ import annotations

import os
from typing import Any

import pytest

os.environ["_WEATHER_BOT_SKIP_IMPORT_VALIDATION"] = "1"

from weather_forecast.events import (
    EventBus,
    EventBusProtocol,
    EventType,
    Listener,
    get_bus,
    reset_bus,
    set_bus,
)


def _noop(_payload: Any) -> None:
    """No-op event handler. Used as a placeholder subscriber."""


# ---------------------------------------------------------------------------
# Construction
# ---------------------------------------------------------------------------


class TestConstruction:
    def test_initial_failed_emits_is_zero(self) -> None:
        assert EventBus().failed_emits == 0

    def test_no_subscribers_by_default(self) -> None:
        bus = EventBus()
        assert bus.subscribers("anything") == []

    def test_event_type_not_in_bus_by_default(self) -> None:
        bus = EventBus()
        assert "price_tick" not in bus


# ---------------------------------------------------------------------------
# on / off
# ---------------------------------------------------------------------------


class TestOnOff:
    def test_on_adds_subscriber(self) -> None:
        bus = EventBus()
        handler = _noop
        bus.on("price_tick", handler)
        assert bus.subscribers("price_tick") == [handler]

    def test_off_removes_subscriber(self) -> None:
        bus = EventBus()
        handler = _noop
        bus.on("price_tick", handler)
        bus.off("price_tick", handler)
        assert bus.subscribers("price_tick") == []

    def test_on_is_idempotent(self) -> None:
        """Subscribing the same handler twice is a no-op."""
        bus = EventBus()
        handler = _noop
        bus.on("price_tick", handler)
        bus.on("price_tick", handler)
        assert bus.subscribers("price_tick") == [handler]

    def test_off_is_idempotent_for_unknown_event_type(self) -> None:
        bus = EventBus()
        bus.off("never_subscribed", _noop)  # should not raise

    def test_off_is_idempotent_for_unknown_handler(self) -> None:
        bus = EventBus()
        bus.on("price_tick", _noop)
        bus.off("price_tick", lambda _p: None)  # different handler; no-op
        assert len(bus.subscribers("price_tick")) == 1

    def test_multiple_handlers_for_same_event(self) -> None:
        bus = EventBus()

        def a(_p: Any) -> None: ...
        def b(_p: Any) -> None: ...

        bus.on("price_tick", a)
        bus.on("price_tick", b)
        assert bus.subscribers("price_tick") == [a, b]

    def test_off_only_removes_matching_handler(self) -> None:
        bus = EventBus()

        def a(_p: Any) -> None: ...
        def b(_p: Any) -> None: ...

        bus.on("price_tick", a)
        bus.on("price_tick", b)
        bus.off("price_tick", a)
        assert bus.subscribers("price_tick") == [b]

    def test_subscribers_returns_copy(self) -> None:
        """Mutating the returned list does not affect the bus."""
        bus = EventBus()
        handler = _noop
        bus.on("price_tick", handler)
        snapshot = bus.subscribers("price_tick")
        snapshot.clear()
        assert bus.subscribers("price_tick") == [handler]


# ---------------------------------------------------------------------------
# emit
# ---------------------------------------------------------------------------


class TestEmit:
    def test_calls_handler_with_payload(self) -> None:
        bus = EventBus()
        received: list[Any] = []

        def collect(p: Any) -> None:
            received.append(p)

        bus.on("price_tick", collect)
        bus.emit("price_tick", {"price": 0.5})
        assert received == [{"price": 0.5}]

    def test_calls_handlers_in_subscription_order(self) -> None:
        bus = EventBus()
        order: list[str] = []
        bus.on("price_tick", lambda _p: order.append("first"))
        bus.on("price_tick", lambda _p: order.append("second"))
        bus.on("price_tick", lambda _p: order.append("third"))
        bus.emit("price_tick", None)
        assert order == ["first", "second", "third"]

    def test_emit_with_no_subscribers_is_noop(self) -> None:
        bus = EventBus()
        bus.emit("never_subscribed", {"x": 1})  # should not raise

    def test_payload_passed_unchanged(self) -> None:
        bus = EventBus()
        captured: list[Any] = []

        def collect(p: Any) -> None:
            captured.append(p)

        payload = {"nested": {"key": [1, 2, 3]}}
        bus.on("price_tick", _noop)
        bus.on("price_tick", collect)
        bus.emit("price_tick", payload)
        assert captured == [payload]

    def test_different_event_types_isolated(self) -> None:
        bus = EventBus()
        a: list[Any] = []
        b: list[Any] = []
        bus.on("a", lambda p: a.append(p))
        bus.on("b", lambda p: b.append(p))
        bus.emit("a", 1)
        assert a == [1]
        assert b == []

    def test_only_matching_event_type_called(self) -> None:
        bus = EventBus()
        a: list[Any] = []
        b: list[Any] = []
        bus.on("a", lambda p: a.append(p))
        bus.on("b", lambda p: b.append(p))
        bus.emit("a", 1)
        bus.emit("b", 2)
        assert a == [1]
        assert b == [2]

    def test_unsubscribed_handler_not_called(self) -> None:
        bus = EventBus()
        received: list[Any] = []

        def handler(p: Any) -> None:
            received.append(p)

        bus.on("price_tick", handler)
        bus.off("price_tick", handler)
        bus.emit("price_tick", 1)
        assert received == []


# ---------------------------------------------------------------------------
# Exception isolation
# ---------------------------------------------------------------------------


class TestExceptionIsolation:
    def test_handler_exception_does_not_abort_emit(self) -> None:
        bus = EventBus()
        a: list[Any] = []
        bus.on("price_tick", lambda _p: a.append(1))
        bus.on("price_tick", lambda _p: (_ for _ in ()).throw(RuntimeError("boom")))
        bus.on("price_tick", lambda _p: a.append(3))
        # Should not raise, and the third handler should still be called.
        bus.emit("price_tick", None)
        assert a == [1, 3]

    def test_failed_emits_counter_increments(self) -> None:
        bus = EventBus()
        bus.on("price_tick", lambda _p: (_ for _ in ()).throw(RuntimeError("boom")))
        bus.on("price_tick", lambda _p: (_ for _ in ()).throw(ValueError("boom2")))
        bus.emit("price_tick", None)
        assert bus.failed_emits == 2

    def test_failed_emits_persists_across_emits(self) -> None:
        bus = EventBus()
        bus.on("price_tick", lambda _p: (_ for _ in ()).throw(RuntimeError("boom")))
        bus.emit("price_tick", None)
        bus.emit("price_tick", None)
        assert bus.failed_emits == 2

    def test_successful_handlers_do_not_increment_counter(self) -> None:
        bus = EventBus()
        bus.on("price_tick", lambda _p: None)
        bus.emit("price_tick", None)
        bus.emit("price_tick", None)
        assert bus.failed_emits == 0

    def test_handler_exception_does_not_propagate(self) -> None:
        bus = EventBus()
        bus.on("price_tick", lambda _p: (_ for _ in ()).throw(RuntimeError("boom")))
        # Should not raise even though the handler raises.
        bus.emit("price_tick", None)


# ---------------------------------------------------------------------------
# Re-entrancy
# ---------------------------------------------------------------------------


class TestReentrancy:
    def test_handler_can_subscribe_during_emit(self) -> None:
        """A handler that subscribes during emit does not receive the
        current emit (it was added after the snapshot was taken)."""
        bus = EventBus()
        order: list[str] = []
        late: list[Any] = []

        def first(_p: Any) -> None:
            order.append("first")
            bus.on("price_tick", late.append)

        bus.on("price_tick", first)
        bus.emit("price_tick", None)
        assert order == ["first"]
        # The late subscriber was added during the emit, so it was not
        # called for this one. It will be called for the next emit.
        assert late == []

        bus.emit("price_tick", None)
        assert late == [None]

    def test_handler_can_unsubscribe_during_emit(self) -> None:
        """A handler that unsubscribes another handler during emit does
        not affect the current iteration (the snapshot is taken before
        dispatch), but the unsubscribe takes effect for subsequent
        emits.
        """
        bus = EventBus()
        order: list[str] = []

        def a(_p: Any) -> None:
            order.append("a")
            bus.off("price_tick", b)

        def b(_p: Any) -> None:
            order.append("b")

        bus.on("price_tick", a)
        bus.on("price_tick", b)
        bus.emit("price_tick", 1)
        # Both called for the current emit (snapshot was taken first).
        assert order == ["a", "b"]
        # b was unsubscribed by a, so the next emit skips it.
        bus.emit("price_tick", 2)
        assert order == ["a", "b", "a"]


# ---------------------------------------------------------------------------
# clear
# ---------------------------------------------------------------------------


class TestClear:
    def test_clear_removes_all_subscribers(self) -> None:
        bus = EventBus()
        bus.on("a", lambda _p: None)
        bus.on("b", lambda _p: None)
        bus.clear()
        assert bus.subscribers("a") == []
        assert bus.subscribers("b") == []
        assert "a" not in bus
        assert "b" not in bus

    def test_clear_does_not_reset_failed_emits(self) -> None:
        """``clear`` only touches subscribers; the diagnostic counter
        is preserved across clears."""
        bus = EventBus()
        bus.on("a", lambda _p: (_ for _ in ()).throw(RuntimeError("boom")))
        bus.emit("a", None)
        assert bus.failed_emits == 1
        bus.clear()
        assert bus.failed_emits == 1

    def test_can_resubscribe_after_clear(self) -> None:
        bus = EventBus()
        handler = lambda p: None  # noqa: E731
        bus.on("a", handler)
        bus.clear()
        bus.on("a", handler)
        assert bus.subscribers("a") == [handler]


# ---------------------------------------------------------------------------
# __contains__
# ---------------------------------------------------------------------------


class TestContains:
    def test_event_type_present_after_subscribe(self) -> None:
        bus = EventBus()
        bus.on("price_tick", lambda _p: None)
        assert "price_tick" in bus

    def test_event_type_present_after_last_unsubscribe(self) -> None:
        """The event type is still in the bus even if all subscribers
        have unsubscribed — the bus tracks the type, not the count."""
        bus = EventBus()
        handler = lambda _p: None  # noqa: E731
        bus.on("price_tick", handler)
        bus.off("price_tick", handler)
        assert "price_tick" in bus
        assert bus.subscribers("price_tick") == []

    def test_event_type_absent_before_subscribe(self) -> None:
        bus = EventBus()
        assert "never_subscribed" not in bus


# ---------------------------------------------------------------------------
# add_listener / remove_listener / get_listeners
# ---------------------------------------------------------------------------


class TestListeners:
    def test_add_listener_returns_listener(self) -> None:
        bus = EventBus()
        listener = bus.add_listener("Test Service", "test_event", _noop)
        assert isinstance(listener, Listener)
        assert listener.name == "Test Service"
        assert listener.event_type == "test_event"
        assert listener.handler is _noop
        assert listener.last_received_at is None

    def test_add_listener_also_creates_subscriber(self) -> None:
        bus = EventBus()
        bus.add_listener("Test Service", "test_event", _noop)
        assert bus.subscribers("test_event") == [_noop]
        assert "test_event" in bus

    def test_get_listeners_returns_flat_list(self) -> None:
        bus = EventBus()

        def a(_p: Any) -> None: ...
        def b(_p: Any) -> None: ...

        l1 = bus.add_listener("Svc1", "evt_a", a)
        l2 = bus.add_listener("Svc2", "evt_b", b)
        result = bus.get_listeners()
        assert l1 in result
        assert l2 in result
        assert len(result) == 2

    def test_get_listeners_returns_snapshot(self) -> None:
        bus = EventBus()
        bus.add_listener("Svc", "evt", _noop)
        snapshot = bus.get_listeners()
        snapshot.clear()
        assert len(bus.get_listeners()) == 1

    def test_remove_listener_unsubscribes_and_removes(self) -> None:
        bus = EventBus()
        listener = bus.add_listener("Svc", "evt", _noop)
        bus.remove_listener(listener)
        assert bus.subscribers("evt") == []
        assert bus.get_listeners() == []

    def test_remove_listener_is_idempotent(self) -> None:
        bus = EventBus()
        listener = bus.add_listener("Svc", "evt", _noop)
        bus.remove_listener(listener)
        bus.remove_listener(listener)  # second call should not raise

    def test_multiple_listeners_same_service_different_events(self) -> None:
        bus = EventBus()

        def h1(_p: Any) -> None: ...
        def h2(_p: Any) -> None: ...

        l1 = bus.add_listener("Svc", "evt_a", h1)
        l2 = bus.add_listener("Svc", "evt_b", h2)
        assert len(bus.get_listeners()) == 2
        bus.remove_listener(l1)
        assert len(bus.get_listeners()) == 1
        assert bus.get_listeners()[0] is l2

    def test_two_listeners_same_event_same_service(self) -> None:
        bus = EventBus()

        def h1(_p: Any) -> None: ...
        def h2(_p: Any) -> None: ...

        bus.add_listener("Svc", "evt", h1)
        bus.add_listener("Svc", "evt", h2)
        assert len(bus.get_listeners()) == 2

    def test_clear_also_clears_listeners(self) -> None:
        bus = EventBus()
        bus.add_listener("Svc", "evt", _noop)
        bus.clear()
        assert bus.get_listeners() == []
        assert bus.subscribers("evt") == []

    def test_last_received_at_is_none_initially(self) -> None:
        bus = EventBus()
        listener = bus.add_listener("Svc", "evt", _noop)
        assert listener.last_received_at is None

    def test_last_received_at_updated_on_emit(self) -> None:
        bus = EventBus()
        listener = bus.add_listener("Svc", "evt", _noop)
        bus.emit("evt", None)
        assert listener.last_received_at is not None

    def test_last_received_at_not_updated_for_other_events(self) -> None:
        bus = EventBus()
        listener = bus.add_listener("Svc", "evt_a", _noop)
        bus.emit("evt_b", None)
        assert listener.last_received_at is None


# ---------------------------------------------------------------------------
# EventType (T-061 PR 2: resolution event types)
# ---------------------------------------------------------------------------


class TestEventType:
    """EventType is a StrEnum whose values are plain strings for the bus."""

    def test_existing_types_still_present(self) -> None:
        """Pre-existing event types are preserved across the T-061 changes."""
        assert EventType.POSITION_OPEN_REQUEST == "position_open_request"
        assert EventType.POSITION_CLOSE == "position_close"
        assert EventType.POSITION_OPENED == "position_opened"
        assert EventType.POSITION_CLOSED == "position_closed"

    def test_resolution_types_added(self) -> None:
        assert EventType.POSITION_RESOLVED == "position_resolved"
        assert EventType.POSITION_RESOLUTION_UNKNOWN == "position_resolution_unknown"
        assert EventType.POSITION_REDEEM_FAILED == "position_redeem_failed"

    def test_event_types_are_strings(self) -> None:
        """StrEnum members must work as plain strings for the bus API."""
        for et in EventType:
            assert isinstance(et, str)
            assert isinstance(et.value, str)

    @pytest.mark.parametrize(
        "event_type",
        [
            EventType.POSITION_RESOLVED,
            EventType.POSITION_RESOLUTION_UNKNOWN,
            EventType.POSITION_REDEEM_FAILED,
        ],
    )
    def test_resolution_event_type_round_trip_through_bus(self, event_type: str) -> None:
        """A handler subscribed with the EventType member receives the emit."""
        bus = EventBus()
        received: list[Any] = []
        bus.on(event_type, lambda p: received.append(p))
        bus.emit(event_type, {"position_id": 1})
        assert received == [{"position_id": 1}]

    def test_resolution_event_types_isolated(self) -> None:
        """Subscribing to POSITION_RESOLVED does not receive POSITION_CLOSED."""
        bus = EventBus()
        received: list[Any] = []
        bus.on(EventType.POSITION_RESOLVED, lambda p: received.append(p))
        bus.emit(EventType.POSITION_CLOSED, {"position_id": 1})
        assert received == []
        bus.emit(EventType.POSITION_RESOLVED, {"position_id": 2})
        assert received == [{"position_id": 2}]


# ---------------------------------------------------------------------------
# publish / aclose (interface parity with RedisEventBus)
# ---------------------------------------------------------------------------


class TestPublishAndAclose:
    async def test_publish_delivers_like_emit(self) -> None:
        bus = EventBus()
        received: list[Any] = []
        bus.on("evt", lambda p: received.append(p))
        await bus.publish("evt", {"n": 1})
        assert received == [{"n": 1}]

    async def test_aclose_is_a_harmless_noop(self) -> None:
        bus = EventBus()
        handler = lambda _p: None  # noqa: E731
        bus.on("evt", handler)
        await bus.aclose()  # must not raise
        # Unlike RedisEventBus.aclose(), this does not tear down state.
        assert bus.subscribers("evt") == [handler]


# ---------------------------------------------------------------------------
# get_bus / set_bus / reset_bus singleton wiring
# ---------------------------------------------------------------------------


class TestSingleton:
    @pytest.fixture(autouse=True)
    def _reset(self) -> Any:
        reset_bus()
        yield
        reset_bus()

    def test_get_bus_lazily_creates_an_event_bus(self) -> None:
        bus = get_bus()
        assert isinstance(bus, EventBus)
        assert get_bus() is bus

    def test_set_bus_installs_a_custom_instance(self) -> None:
        custom = EventBus()
        set_bus(custom)
        assert get_bus() is custom

    def test_reset_bus_drops_the_installed_instance(self) -> None:
        set_bus(EventBus())
        reset_bus()
        # get_bus() lazily creates a fresh default again.
        assert isinstance(get_bus(), EventBus)

    def test_event_bus_satisfies_the_protocol(self) -> None:
        assert isinstance(EventBus(), EventBusProtocol)
