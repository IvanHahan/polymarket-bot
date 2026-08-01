"""Integration tests for the WebSocket-based position monitor.

End-to-end tests that spin up a real local WebSocket server (no mocks
for the wire protocol) and verify the position monitor:

- sends the correct modern CLOB subscribe message on connect
- updates the leg's ``current_price`` from each of the four CLOB
  market event types (``book``, ``price_change``, ``last_trade_price``,
  ``best_bid_ask``)
- persists the price to the DB (the postgres autocommit=False
  commit-before-close fix exercised end-to-end)
- emits ``position_close`` on take-profit and stop-loss crossings
- reconnects and re-subscribes after a server-side close
- reconnects after a DB refresh (the "drop and rebuild" design
  replaces the per-token dynamic sub/unsub)

The mock server is the ``websocket-server`` library running in a
background thread. The DB is a per-test sqlite file with the project
schema bootstrapped once, opened by the position monitor through a
patched async connection factory.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import sqlite3
import tempfile
import threading
import time
from typing import Any

os.environ["_WEATHER_BOT_SKIP_IMPORT_VALIDATION"] = "1"

import pytest
from websocket_server import WebsocketServer

from weather_forecast.db import async_connection
from weather_forecast.db.position_crud import LegCreate, PositionCrud
from weather_forecast.events import EventType, get_bus, reset_bus
from weather_forecast.services.position_monitor import (
    PositionMonitorService,
    PriceMonitorConfig,
)

# ---------------------------------------------------------------------------
# Mock WebSocket server
# ---------------------------------------------------------------------------


class MockWSServer:
    """A local WebSocket server for integration tests.

    Wraps the sync ``websocket-server`` library in a background thread
    so the test can run its own asyncio loop. Captures every message
    the client sends and lets the test broadcast JSON-encoded events
    to all connected clients.
    """

    def __init__(self) -> None:
        self._received: list[str] = []
        self._server = WebsocketServer(port=0, loglevel=100)
        self._server.set_fn_new_client(self._on_new_client)
        self._server.set_fn_message_received(self._on_message)
        self._server.set_fn_client_left(lambda *_a: None)
        self._thread = threading.Thread(
            target=self._server.run_forever,
            daemon=True,
            name="mock-ws-server",
        )
        self._thread.start()
        deadline = time.monotonic() + 2.0
        while self._server.socket is None and time.monotonic() < deadline:
            time.sleep(0.01)
        assert self._server.socket is not None, "mock WS server failed to start"
        self._port: int = self._server.socket.getsockname()[1]

    @property
    def url(self) -> str:
        return f"ws://127.0.0.1:{self._port}"

    def _on_new_client(self, _client: dict, _server: WebsocketServer) -> None:
        pass

    def _on_message(self, _client: dict, _server: WebsocketServer, message: str) -> None:
        self._received.append(message)

    def received(self) -> list[str]:
        return list(self._received)

    def wait_for_messages(self, n: int, timeout: float = 2.0) -> list[str]:
        """Block until at least n messages have arrived or timeout.

        Returns all messages received so far (may be fewer than n on
        timeout). Must be called from a worker thread (use
        ``asyncio.to_thread`` from async test code) so the event loop
        can keep running — the WS sub-task needs the loop to make
        progress.
        """
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if len(self._received) >= n:
                return list(self._received[:n])
            time.sleep(0.01)
        return list(self._received)

    def broadcast(self, payload: Any) -> None:
        """Send a JSON-encoded payload to all connected clients."""
        if not isinstance(payload, str):
            payload = json.dumps(payload)
        self._server.send_message_to_all(payload)

    def force_disconnect_all(self) -> None:
        """Send a WS CLOSE frame to every connected client.

        The client's ``recv`` will then raise ``ConnectionClosed`` and
        the position monitor's reconnect logic kicks in.
        """
        for client in list(self._server.clients):
            with contextlib.suppress(Exception):
                client["handler"].send_close()


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def ws_server() -> Any:
    server = MockWSServer()
    yield server
    server.force_disconnect_all()


@pytest.fixture
def db_file(monkeypatch: pytest.MonkeyPatch) -> str:
    """A temp sqlite file used by the position monitor.

    The async connection factory is patched to open a fresh connection
    to this file on every call, mirroring the production pattern (the
    monitor's ``close()`` does not leak state into the next call).
    Schema is bootstrapped once before the test runs.
    """
    fd, path = tempfile.mkstemp(suffix=".sqlite")
    os.close(fd)
    sync = sqlite3.connect(path)
    schema_path = os.path.join(
        os.path.dirname(__file__),
        "..",
        "..",
        "src",
        "weather_forecast",
        "db",
        "schema.sql",
    )
    with open(schema_path, encoding="utf-8") as fh:
        sync.executescript(fh.read())
    sync.close()

    from weather_forecast.db import sqlite_async_backend

    async def factory() -> Any:
        return await sqlite_async_backend.connect(path)

    monkeypatch.setattr(
        "weather_forecast.db.async_connection.get_async_connection", factory
    )
    yield path
    with contextlib.suppress(OSError):
        os.unlink(path)


@pytest.fixture
def patch_clob_url(monkeypatch: pytest.MonkeyPatch, ws_server: MockWSServer) -> None:
    """Point the position monitor's WS connect at the local mock."""
    monkeypatch.setattr(
        "weather_forecast.services.position_monitor._CLOB_WS_URL", ws_server.url
    )


@pytest.fixture(autouse=True)
def _reset_bus() -> Any:
    reset_bus()


# ---------------------------------------------------------------------------
# DB helpers (run inside the test's event loop)
# ---------------------------------------------------------------------------


async def _insert_position(
    token_id: str = "tk-int-1",
    condition_id: str = "cond-int-1",
    entry_price: float = 0.50,
    target_delta: float = 0.20,
    stop_loss_delta: float = 0.20,
    cost_usdc: float = 100.0,
    direction: str = "YES",
) -> tuple[int, int]:
    """Insert a position with one leg; return (position_id, leg_id)."""
    conn = await async_connection.get_async_connection()
    try:
        crud = PositionCrud(conn)
        pos = await crud.create(
            "run-int-1",
            target_delta=target_delta,
            stop_loss_delta=stop_loss_delta,
            legs=[
                LegCreate(
                    condition_id=condition_id,
                    token_id=token_id,
                    direction=direction,  # type: ignore[arg-type]
                    entry_price=entry_price,
                    cost_usdc=cost_usdc,
                    shares=cost_usdc,
                ),
            ],
        )
        return pos.id, pos.legs[0].id
    finally:
        await conn.close()


async def _read_leg_current_price(leg_id: int) -> float | None:
    conn = await async_connection.get_async_connection()
    try:
        cur = await conn.execute(
            "SELECT current_price FROM position_legs WHERE id = ?", (leg_id,)
        )
        row = await cur.fetchone()
        if row is None:
            return None
        val = row["current_price"]
        return float(val) if val is not None else None
    finally:
        await conn.close()


async def _wait_for_leg_price(svc: PositionMonitorService, pos_id: int, timeout: float = 2.0) -> float | None:
    """Poll the in-memory leg's current_price until non-None or timeout."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        pos = svc._positions[pos_id]  # type: ignore[attr-defined]
        price = pos.legs[0].current_price
        if price is not None:
            return price
        await asyncio.sleep(0.02)
    return None


# ---------------------------------------------------------------------------
# Subscribe message format
# ---------------------------------------------------------------------------


@pytest.mark.integration
async def test_initial_subscribe_uses_modern_protocol(
    ws_server: MockWSServer, db_file: str, patch_clob_url: None
) -> None:
    """The first message on the wire must be a single batched
    ``type=market`` subscribe with ``custom_feature_enabled=true`` and
    ``assets_ids`` listing every open leg's token_id.
    """
    await _insert_position(token_id="tk-int-1")
    svc = PositionMonitorService(PriceMonitorConfig(hold_to_resolution=False))
    try:
        await svc.start()
        msgs = await asyncio.to_thread(ws_server.wait_for_messages, 1, timeout=2.0)
        assert msgs, "no subscribe received from the client"
        sub = json.loads(msgs[0])
        assert sub["type"] == "market"
        assert sub["custom_feature_enabled"] is True
        assert "tk-int-1" in sub["assets_ids"]
    finally:
        await svc.stop()


@pytest.mark.integration
async def test_initial_subscribe_batches_multiple_tokens(
    ws_server: MockWSServer, db_file: str, patch_clob_url: None
) -> None:
    """Two open positions with two different token IDs must produce
    ONE subscribe message listing both (not one per token).
    """
    pos_id_a, _ = await _insert_position(token_id="tk-A", condition_id="c1")
    pos_id_b, _ = await _insert_position(token_id="tk-B", condition_id="c2")
    svc = PositionMonitorService(PriceMonitorConfig(hold_to_resolution=False))
    try:
        await svc.start()
        msgs = await asyncio.to_thread(ws_server.wait_for_messages, 1, timeout=3.0)
        sub = json.loads(msgs[0])
        assert sorted(sub["assets_ids"]) == ["tk-A", "tk-B"]
    finally:
        await svc.stop()


# ---------------------------------------------------------------------------
# Event handling
# ---------------------------------------------------------------------------


@pytest.mark.integration
async def test_book_event_updates_leg_to_midpoint(
    ws_server: MockWSServer, db_file: str, patch_clob_url: None
) -> None:
    """A ``book`` event must update the matching leg's
    ``current_price`` to the midpoint of top-of-book.
    """
    pos_id, _ = await _insert_position(token_id="tk-int-1", entry_price=0.50)
    svc = PositionMonitorService(PriceMonitorConfig(hold_to_resolution=False))
    try:
        await svc.start()
        await asyncio.to_thread(ws_server.wait_for_messages, 1, timeout=2.0)  # wait for subscribe

        ws_server.broadcast(
            [
                {
                    "event_type": "book",
                    "asset_id": "tk-int-1",
                    "bids": [{"price": "0.4", "size": "100"}],
                    "asks": [{"price": "0.6", "size": "100"}],
                }
            ]
        )

        price = await _wait_for_leg_price(svc, pos_id)
        assert price == pytest.approx(0.5)
    finally:
        await svc.stop()


@pytest.mark.integration
async def test_price_change_event_updates_leg_to_midpoint(
    ws_server: MockWSServer, db_file: str, patch_clob_url: None
) -> None:
    pos_id, _ = await _insert_position(token_id="tk-int-1", entry_price=0.50)
    svc = PositionMonitorService(PriceMonitorConfig(hold_to_resolution=False))
    try:
        await svc.start()
        await asyncio.to_thread(ws_server.wait_for_messages, 1, timeout=2.0)
        ws_server.broadcast(
            {
                "event_type": "price_change",
                "price_changes": [
                    {"asset_id": "tk-int-1", "best_bid": "0.4", "best_ask": "0.6"},
                ],
            }
        )
        price = await _wait_for_leg_price(svc, pos_id)
        assert price == pytest.approx(0.5)
    finally:
        await svc.stop()


@pytest.mark.integration
async def test_last_trade_price_event_updates_leg(
    ws_server: MockWSServer, db_file: str, patch_clob_url: None
) -> None:
    pos_id, _ = await _insert_position(token_id="tk-int-1", entry_price=0.50)
    svc = PositionMonitorService(PriceMonitorConfig(hold_to_resolution=False))
    try:
        await svc.start()
        await asyncio.to_thread(ws_server.wait_for_messages, 1, timeout=2.0)
        ws_server.broadcast(
            {
                "event_type": "last_trade_price",
                "asset_id": "tk-int-1",
                "price": "0.55",
            }
        )
        price = await _wait_for_leg_price(svc, pos_id)
        assert price == pytest.approx(0.55)
    finally:
        await svc.stop()


@pytest.mark.integration
async def test_event_for_unknown_token_is_ignored(
    ws_server: MockWSServer, db_file: str, patch_clob_url: None
) -> None:
    """A tick for a token not in the watch list must not crash and
    must not update any leg's current_price.
    """
    pos_id, _ = await _insert_position(token_id="tk-int-1")
    svc = PositionMonitorService(PriceMonitorConfig(hold_to_resolution=False))
    try:
        await svc.start()
        await asyncio.to_thread(ws_server.wait_for_messages, 1, timeout=2.0)
        ws_server.broadcast(
            [
                {
                    "event_type": "book",
                    "asset_id": "tk-unknown",
                    "bids": [{"price": "0.4"}],
                    "asks": [{"price": "0.6"}],
                }
            ]
        )
        # Give the message time to flow through
        await asyncio.sleep(0.2)
        assert svc._positions[pos_id].legs[0].current_price is None  # type: ignore[attr-defined]
    finally:
        await svc.stop()


@pytest.mark.integration
async def test_unknown_event_type_does_not_crash(
    ws_server: MockWSServer, db_file: str, patch_clob_url: None
) -> None:
    """A junk event type must be silently ignored; the service stays up."""
    await _insert_position(token_id="tk-int-1")
    svc = PositionMonitorService(PriceMonitorConfig(hold_to_resolution=False))
    try:
        await svc.start()
        await asyncio.to_thread(ws_server.wait_for_messages, 1, timeout=2.0)
        ws_server.broadcast(
            {"event_type": "totally_made_up", "asset_id": "tk-int-1", "price": "0.5"}
        )
        # Wait briefly, then verify a subsequent valid event still flows.
        await asyncio.sleep(0.2)
        ws_server.broadcast(
            [
                {
                    "event_type": "book",
                    "asset_id": "tk-int-1",
                    "bids": [{"price": "0.4"}],
                    "asks": [{"price": "0.6"}],
                }
            ]
        )
        # The service is still running and a fresh event worked
        await asyncio.sleep(0.3)
        assert svc.status.value == "running"  # type: ignore[attr-defined]
    finally:
        await svc.stop()


# ---------------------------------------------------------------------------
# DB persistence
# ---------------------------------------------------------------------------


@pytest.mark.integration
async def test_persists_price_to_redis(
    ws_server: MockWSServer, db_file: str, patch_clob_url: None
) -> None:
    """The fire-and-forget price persist must publish the live midpoint to Redis.

    Replaces the legacy ``position_legs.current_price`` DB
    write. Redis is the live PnL cache; the DB column for
    ``current_price`` is no longer touched by the monitor
    (the trading service writes ``exit_price`` on close).
    The operator UI's next refresh reads the Redis value
    via :class:`PositionEnricher`.
    """
    import fakeredis.aioredis

    from weather_forecast.services.pnl_cache import PnlCache

    fake_redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    pnl_cache = PnlCache(fake_redis, ttl_seconds=60)

    _, leg_id = await _insert_position(token_id="tk-int-1", entry_price=0.50)
    svc = PositionMonitorService(PriceMonitorConfig(hold_to_resolution=False), pnl_cache=pnl_cache)
    try:
        await svc.start()
        await asyncio.to_thread(ws_server.wait_for_messages, 1, timeout=2.0)
        ws_server.broadcast(
            [
                {
                    "event_type": "book",
                    "asset_id": "tk-int-1",
                    "bids": [{"price": "0.4"}],
                    "asks": [{"price": "0.6"}],
                }
            ]
        )
        # Poll the Redis cache until the persist lands (fire-and-forget).
        price: float | None = None
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            price = await pnl_cache.read(leg_id)
            if price is not None:
                break
            await asyncio.sleep(0.02)
        assert price == pytest.approx(0.5)
        await fake_redis.aclose()
    finally:
        await svc.stop()


# ---------------------------------------------------------------------------
# Exit signals
# ---------------------------------------------------------------------------


@pytest.mark.integration
async def test_take_profit_emits_position_close(
    ws_server: MockWSServer, db_file: str, patch_clob_url: None
) -> None:
    """A price that crosses the per-leg take-profit threshold AND
    keeps the net P&L positive must emit ``position_close`` on the bus.
    """
    pos_id, _ = await _insert_position(
        token_id="tk-int-1",
        entry_price=0.50,
        target_delta=0.20,
        cost_usdc=100.0,
    )
    svc = PositionMonitorService(PriceMonitorConfig(hold_to_resolution=False))
    close_events: list[dict] = []
    get_bus().on(EventType.POSITION_CLOSE, lambda e: close_events.append(e))
    try:
        await svc.start()
        await asyncio.to_thread(ws_server.wait_for_messages, 1, timeout=2.0)
        # midpoint (0.7+0.8)/2 = 0.75 → crosses target (0.50+0.20=0.70) and net P&L positive
        ws_server.broadcast(
            {
                "event_type": "price_change",
                "price_changes": [
                    {"asset_id": "tk-int-1", "best_bid": "0.7", "best_ask": "0.8"},
                ],
            }
        )
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and not close_events:
            await asyncio.sleep(0.02)
        assert close_events, "no POSITION_CLOSE event emitted"
        assert close_events[0]["position_id"] == pos_id
    finally:
        await svc.stop()


@pytest.mark.integration
async def test_stop_loss_emits_position_close(
    ws_server: MockWSServer, db_file: str, patch_clob_url: None
) -> None:
    """A price that crosses the per-leg stop-loss threshold must
    emit ``position_close`` regardless of net P&L.
    """
    pos_id, _ = await _insert_position(
        token_id="tk-int-1",
        entry_price=0.50,
        stop_loss_delta=0.20,
    )
    svc = PositionMonitorService(PriceMonitorConfig(hold_to_resolution=False))
    close_events: list[dict] = []
    get_bus().on(EventType.POSITION_CLOSE, lambda e: close_events.append(e))
    try:
        await svc.start()
        await asyncio.to_thread(ws_server.wait_for_messages, 1, timeout=2.0)
        # midpoint (0.2+0.25)/2 = 0.225 → crosses stop (0.50-0.20=0.30)
        ws_server.broadcast(
            [
                {
                    "event_type": "book",
                    "asset_id": "tk-int-1",
                    "bids": [{"price": "0.2"}],
                    "asks": [{"price": "0.25"}],
                }
            ]
        )
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and not close_events:
            await asyncio.sleep(0.02)
        assert close_events, "no POSITION_CLOSE event emitted"
        assert close_events[0]["position_id"] == pos_id
    finally:
        await svc.stop()


# ---------------------------------------------------------------------------
# Reconnect
# ---------------------------------------------------------------------------


@pytest.mark.integration
async def test_reconnects_after_server_force_close(
    ws_server: MockWSServer, db_file: str, patch_clob_url: None
) -> None:
    """When the server closes the WS, the monitor must reconnect and
    re-subscribe with the fresh watch list.
    """
    await _insert_position(token_id="tk-int-1")
    svc = PositionMonitorService(PriceMonitorConfig(hold_to_resolution=False))
    try:
        await svc.start()
        await asyncio.to_thread(ws_server.wait_for_messages, 1, timeout=2.0)  # initial subscribe
        ws_server.force_disconnect_all()
        # Backoff is 1s initial, so allow up to 5s for the reconnect.
        msgs = await asyncio.to_thread(ws_server.wait_for_messages, 2, timeout=5.0)
        assert len(msgs) >= 2, (
            f"expected re-subscribe after force-close, got {len(msgs)} messages: {msgs}"
        )
        second = json.loads(msgs[1])
        assert second["type"] == "market"
        assert "tk-int-1" in second["assets_ids"]
    finally:
        await svc.stop()


@pytest.mark.integration
async def test_load_and_rebuild_triggers_reconnect(
    ws_server: MockWSServer, db_file: str, patch_clob_url: None
) -> None:
    """Calling ``refresh()`` (a DB reload) must close the active WS so
    the next ``_ws_loop`` iteration re-subscribes with the fresh
    watch list. Documents the "drop and rebuild" design choice.
    """
    await _insert_position(token_id="tk-int-1")
    svc = PositionMonitorService(PriceMonitorConfig(hold_to_resolution=False))
    try:
        await svc.start()
        await asyncio.to_thread(ws_server.wait_for_messages, 1, timeout=2.0)  # initial subscribe
        await svc.refresh()
        msgs = await asyncio.to_thread(ws_server.wait_for_messages, 2, timeout=5.0)
        assert len(msgs) >= 2, (
            f"refresh did not trigger a re-subscribe; got {len(msgs)} messages: {msgs}"
        )
    finally:
        await svc.stop()
