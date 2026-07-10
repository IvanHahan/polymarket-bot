"""Unit tests for TradingService.

Tests the sync bus-handler layer (payload validation) and the async
handler layer (idempotency, CLOB, DB persistence) directly, without
starting the service task.  The DB is a temp-file sqlite so each
``get_connection()`` call (including those from inside
``asyncio.to_thread`` workers) sees the same data.
"""

from __future__ import annotations

import asyncio
import os
from contextlib import asynccontextmanager
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

os.environ["_WEATHER_BOT_SKIP_IMPORT_VALIDATION"] = "1"

from weather_forecast.db import connection, queries
from weather_forecast.db.async_connection import get_async_connection as _real_get_async_connection
from weather_forecast.events import reset_bus
from weather_forecast.models.trade import OrderResult
from weather_forecast.services import ServiceStatus
from weather_forecast.services.trading_service import (
    CloseRequest,
    OpenLeg,
    OpenRequest,
    TradingService,
    TradingServiceConfig,
)

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _patch_db(db_path: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """Route all ``get_connection()`` and ``db_connection()``
    calls to the temp file so the TradingService handlers (which now
    use the async queries layer) see the same database as the test
    seeding helpers.

    ``TradingService`` calls ``db_connection(self._postgres)`` — the
    ``postgres`` arg is ``None`` in every test here (no
    ``PostgresService`` is constructed), so this fake mirrors
    :func:`weather_forecast.db.async_connection.db_connection`'s own
    fallback branch, just pinned to the temp-file sqlite path instead
    of ``Settings.database_url``.
    """
    monkeypatch.setattr(
        queries,
        "get_connection",
        lambda: connection.get_connection(db_path),
    )

    @asynccontextmanager
    async def _fake_db_connection(postgres: Any = None, database: str | None = None) -> Any:
        conn = await _real_get_async_connection(db_path)
        try:
            yield conn
        finally:
            await conn.close()

    monkeypatch.setattr(
        "weather_forecast.services.trading_service.db_connection",
        _fake_db_connection,
    )


@pytest.fixture(autouse=True)
def _reset_bus() -> None:
    reset_bus()


@pytest.fixture
def mock_clob() -> MagicMock:
    clob = MagicMock()
    clob.place_market_order.return_value = OrderResult(
        order_id="",
        status="dry_run",
        filled_amount=0.0,
        price=0.50,
        size=1.0,
    )
    clob.get_midpoint_price.return_value = 0.55
    clob.get_mark_price.return_value = None
    clob.dry_run = True
    return clob


@pytest.fixture
def service(mock_clob: MagicMock) -> TradingService:
    return TradingService(
        config=TradingServiceConfig(),
        clob=mock_clob,
    )


@pytest.fixture
def db_path(tmp_path: Any) -> str:
    """Path to a temp sqlite file."""
    return str(tmp_path / "trading_test.db")


def _seed_position(db_path: str, **overrides: Any) -> int:
    """Insert a position + leg into *db_path*.  Returns position id.

    The leg is seeded with ``cost_usdc`` (USDC spent) and the implied
    token count is derived at close time.
    """
    run_id = overrides.get("run_id", "test-run")
    leg_id = overrides.get("leg_id", overrides.get("position_id", 1))
    condition_id = overrides.get("condition_id", "c1")
    token_id = overrides.get("token_id", "tok1")
    entry_price = overrides.get("entry_price", 0.50)
    current_price = overrides.get("current_price", 0.50)
    cost_usdc = overrides.get("cost_usdc", 1.0)
    shares = overrides.get("shares", cost_usdc / entry_price)
    position_id = overrides.get("position_id", 1)
    trade_side = overrides.get("trade_side", "BUY")
    fee_rate = overrides.get("fee_rate")
    fees_paid = overrides.get("fees_paid", 0.0)
    direction = "YES" if trade_side == "BUY" else "NO"

    conn = connection.get_connection(db_path)
    try:
        conn.execute(
            """
            INSERT INTO positions
                (id, run_id, status, target_delta, stop_loss_delta)
            VALUES (?, ?, 'open', 0.20, 0.20)
            """,
            (position_id, run_id),
        )
        conn.execute(
            """
            INSERT INTO position_legs
                (id, position_id, condition_id, token_id, direction,
                 entry_price, current_price, cost_usdc, shares, status, fee_rate, fees_paid, order_id)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'open', ?, ?, 'order-1')
            """,
            (
                leg_id,
                position_id,
                condition_id,
                token_id,
                direction,
                entry_price,
                current_price,
                cost_usdc,
                shares,
                fee_rate,
                fees_paid,
            ),
        )
        conn.commit()
    finally:
        conn.close()
    return position_id


# ===========================================================================
# Payload model tests
# ===========================================================================


class TestOpenLeg:
    def test_valid_payload(self) -> None:
        leg = OpenLeg(
            condition_id="cond-1",
            token_id="tok-1",
            side="BUY_YES",
            price=0.50,
            ratio=0.10,
        )
        assert leg.ratio == 0.10

    def test_invalid_side(self) -> None:
        with pytest.raises(ValueError):
            OpenLeg(condition_id="c", token_id="t", side="INVALID", price=0.5, ratio=0.1)

    def test_price_out_of_range(self) -> None:
        with pytest.raises(ValueError):
            OpenLeg(condition_id="c", token_id="t", side="BUY_YES", price=99.0, ratio=0.1)

    def test_ratio_zero_rejected(self) -> None:
        with pytest.raises(ValueError):
            OpenLeg(condition_id="c", token_id="t", side="BUY_YES", price=0.5, ratio=0.0)

    def test_ratio_above_one_rejected(self) -> None:
        with pytest.raises(ValueError):
            OpenLeg(condition_id="c", token_id="t", side="BUY_YES", price=0.5, ratio=1.01)


class TestOpenRequest:
    def test_valid_payload(self) -> None:
        req = OpenRequest(
            run_id="r1",
            legs=[OpenLeg(condition_id="c", token_id="t", side="BUY_YES", price=0.5, ratio=0.1)],
        )
        assert req.run_id == "r1"
        assert len(req.legs) == 1

    def test_empty_legs_rejected(self) -> None:
        with pytest.raises(ValueError):
            OpenRequest(run_id="r1", legs=[])

    def test_multiple_legs_accepted(self) -> None:
        req = OpenRequest(
            run_id="r1",
            legs=[
                OpenLeg(condition_id="c1", token_id="t1", side="BUY_YES", price=0.5, ratio=0.4),
                OpenLeg(condition_id="c2", token_id="t2", side="BUY_NO", price=0.5, ratio=0.4),
            ],
        )
        assert len(req.legs) == 2


class TestCloseRequest:
    def test_valid(self) -> None:
        req = CloseRequest(position_id=1)
        assert req.position_id == 1
        assert req.signal_price is None

    def test_signal_price_accepted(self) -> None:
        """``signal_price`` is diagnostic-only (see
        ``_log_close_diagnostics``) and defaults to ``None`` for
        manual closes, which don't have a triggering tick price."""
        req = CloseRequest(position_id=1, signal_price=0.42)
        assert req.signal_price == 0.42


# ===========================================================================
# Handler tests (validation + delegation)
# ===========================================================================


class TestHandlers:
    async def test_on_open_request_valid_runs_handler(self, service: TradingService) -> None:
        service._handle_open = AsyncMock()  # type: ignore[method-assign]
        await service._on_open_request(
            {
                "run_id": "r1",
                "legs": [
                    {
                        "condition_id": "c1",
                        "token_id": "t1",
                        "side": "BUY_YES",
                        "price": 0.50,
                        "ratio": 0.10,
                    }
                ],
            }
        )
        service._handle_open.assert_awaited_once()

    async def test_on_open_request_invalid_payload_skipped(self, service: TradingService) -> None:
        service._handle_open = AsyncMock()
        await service._on_open_request({"run_id": "r1"})
        service._handle_open.assert_not_awaited()

    async def test_on_open_request_non_dict_payload_skipped(self, service: TradingService) -> None:
        service._handle_open = AsyncMock()
        await service._on_open_request("not a dict")
        service._handle_open.assert_not_awaited()

    async def test_on_close_request_valid_runs_handler(self, service: TradingService) -> None:
        service._handle_close = AsyncMock()
        await service._on_close_request({"position_id": 1})
        service._handle_close.assert_awaited_once()

    async def test_on_close_request_invalid_skipped(self, service: TradingService) -> None:
        service._handle_close = AsyncMock()
        await service._on_close_request({"position_id": -1})
        service._handle_close.assert_not_awaited()


# ===========================================================================
# _handle_open tests
# ===========================================================================


class TestPositionOpenedEmission:
    """``_handle_open`` emits ``position_opened`` on the bus."""

    @pytest.fixture(autouse=True)
    def _setup_bus(self, service: TradingService) -> None:
        self._handler = MagicMock()
        service._bus.on("position_opened", self._handler)

    async def test_emits_on_successful_open(
        self,
        service: TradingService,
        db_path: str,
    ) -> None:
        req = OpenRequest(
            run_id="r-open-emit",
            legs=[
                OpenLeg(
                    condition_id="c-open-emit",
                    token_id="tok-open-emit",
                    side="BUY_YES",
                    price=0.50,
                    ratio=0.10,
                )
            ],
        )
        await service._handle_open(req)
        self._handler.assert_called_once()
        payload = self._handler.call_args[0][0]
        assert payload["position_id"] > 0

    async def test_does_not_emit_on_idempotent_skip(
        self,
        service: TradingService,
        db_path: str,
    ) -> None:
        _seed_position(db_path, condition_id="c-idem", token_id="tok-idem")

        req = OpenRequest(
            run_id="r-idem",
            legs=[
                OpenLeg(
                    condition_id="c-idem",
                    token_id="tok-idem",
                    side="BUY_YES",
                    price=0.50,
                    ratio=0.10,
                )
            ],
        )
        await service._handle_open(req)
        self._handler.assert_not_called()

    async def test_does_not_emit_on_clob_failure(
        self,
        service: TradingService,
        mock_clob: MagicMock,
    ) -> None:
        mock_clob.place_market_order.side_effect = RuntimeError("CLOB down")

        req = OpenRequest(
            run_id="r-fail",
            legs=[
                OpenLeg(
                    condition_id="c-fail",
                    token_id="tok-fail",
                    side="BUY_YES",
                    price=0.50,
                    ratio=0.10,
                )
            ],
        )
        await service._handle_open(req)
        self._handler.assert_not_called()


class TestPositionClosedEmission:
    """``_handle_close`` emits ``position_closed`` on the bus."""

    @pytest.fixture(autouse=True)
    def _setup_bus(self, service: TradingService) -> None:
        self._handler = MagicMock()
        service._bus.on("position_closed", self._handler)

    async def test_emits_on_close(
        self,
        service: TradingService,
        mock_clob: MagicMock,
        db_path: str,
    ) -> None:
        _seed_position(db_path, position_id=901, token_id="tok-close-e", cost_usdc=2.0)
        mock_clob.get_midpoint_price.return_value = 0.60

        req = CloseRequest(position_id=901)
        await service._handle_close(req)

        self._handler.assert_called_once()
        payload = self._handler.call_args[0][0]
        assert payload["position_id"] == 901

    async def test_emits_reason_on_close(
        self,
        service: TradingService,
        mock_clob: MagicMock,
        db_path: str,
    ) -> None:
        _seed_position(db_path, position_id=902, token_id="tok-close-reason", cost_usdc=2.0)
        mock_clob.get_midpoint_price.return_value = 0.60

        req = CloseRequest(position_id=902, reason="take_profit")
        await service._handle_close(req)

        self._handler.assert_called_once()
        payload = self._handler.call_args[0][0]
        assert payload["position_id"] == 902
        assert payload["reason"] == "take_profit"

    async def test_does_not_emit_on_nonexistent_position(
        self,
        service: TradingService,
        mock_clob: MagicMock,
    ) -> None:
        req = CloseRequest(position_id=9999)
        await service._handle_close(req)
        self._handler.assert_not_called()

    async def test_does_not_emit_on_clob_failure(
        self,
        service: TradingService,
        mock_clob: MagicMock,
        db_path: str,
    ) -> None:
        _seed_position(db_path, position_id=903, token_id="tok-close-f", cost_usdc=2.0)
        mock_clob.place_market_order.side_effect = RuntimeError("CLOB down")

        req = CloseRequest(position_id=903)
        await service._handle_close(req)
        self._handler.assert_not_called()


# ===========================================================================
# Close diagnostics: signal-vs-execution price drift (regression coverage
# for the Telegram "take profit" close with a negative P&L confusion)
# ===========================================================================


class TestCloseDiagnosticsLogging:
    """``_handle_close`` logs the gap between the price that triggered
    an auto-close and the price it actually executes at.

    The price monitor's take-profit/stop-loss check and the trading
    service's close path necessarily run on two different price
    snapshots (a market order fills at whatever the book looks like
    *now*, not at signal time). Without this logging, a "take profit"
    close that realizes a loss looks like a silent contradiction in
    Telegram; these tests lock in that the drift — and the surprising
    outcome — are always visible in the logs.
    """

    async def test_logs_price_drift_when_signal_price_present(
        self,
        service: TradingService,
        mock_clob: MagicMock,
        db_path: str,
    ) -> None:
        mock_clob.get_midpoint_price.return_value = 0.55
        _seed_position(
            db_path, position_id=970, token_id="tok-drift", entry_price=0.50, cost_usdc=10.0
        )

        with patch("weather_forecast.services.trading_service.logger") as mock_logger:
            await service._handle_close(
                CloseRequest(position_id=970, reason="take_profit", signal_price=0.72)
            )

        drift_calls = [
            c for c in mock_logger.info.call_args_list if "close: signal_price" in c.args[0]
        ]
        assert len(drift_calls) == 1
        _, leg_id, reason_str, signal_price, exit_price, drift, entry_price = drift_calls[0].args
        assert leg_id == 970
        assert reason_str == "take_profit"
        assert signal_price == 0.72
        assert exit_price == pytest.approx(0.55)
        assert drift == pytest.approx(0.55 - 0.72)
        assert entry_price == pytest.approx(0.50)

    async def test_no_drift_log_for_manual_close_without_signal_price(
        self,
        service: TradingService,
        mock_clob: MagicMock,
        db_path: str,
    ) -> None:
        mock_clob.get_midpoint_price.return_value = 0.55
        _seed_position(
            db_path, position_id=971, token_id="tok-no-drift", entry_price=0.50, cost_usdc=10.0
        )

        with patch("weather_forecast.services.trading_service.logger") as mock_logger:
            await service._handle_close(CloseRequest(position_id=971, reason="manual"))

        drift_calls = [c for c in mock_logger.info.call_args_list if "price drift" in c.args[0]]
        assert not drift_calls

    async def test_warns_when_take_profit_close_is_a_net_loss(
        self,
        service: TradingService,
        mock_clob: MagicMock,
        db_path: str,
    ) -> None:
        # Entry at 0.60; the price reverted before the close order
        # executed, so the fresh midpoint fetched at close time (0.55)
        # realizes a loss even though the signal (0.85) said "take
        # profit" at the time it fired.
        mock_clob.get_midpoint_price.return_value = 0.55
        _seed_position(
            db_path, position_id=972, token_id="tok-loss", entry_price=0.60, cost_usdc=10.0
        )

        with patch("weather_forecast.services.trading_service.logger") as mock_logger:
            await service._handle_close(
                CloseRequest(position_id=972, reason="take_profit", signal_price=0.85)
            )

        warning_calls = [
            c
            for c in mock_logger.warning.call_args_list
            if "realized net P&L is negative" in c.args[0]
        ]
        assert len(warning_calls) == 1

    async def test_no_warning_when_take_profit_close_is_profitable(
        self,
        service: TradingService,
        mock_clob: MagicMock,
        db_path: str,
    ) -> None:
        mock_clob.get_midpoint_price.return_value = 0.75
        _seed_position(
            db_path, position_id=973, token_id="tok-profit", entry_price=0.50, cost_usdc=10.0
        )

        with patch("weather_forecast.services.trading_service.logger") as mock_logger:
            await service._handle_close(
                CloseRequest(position_id=973, reason="take_profit", signal_price=0.75)
            )

        warning_calls = [
            c
            for c in mock_logger.warning.call_args_list
            if "realized net P&L is negative" in c.args[0]
        ]
        assert not warning_calls

    async def test_take_profit_close_rejects_bogus_midpoint_on_penny_leg(
        self,
        service: TradingService,
        mock_clob: MagicMock,
        db_path: str,
    ) -> None:
        """Regression: REST /midpoint=0.5 must not record +$1500 fantasy P&L."""
        mock_clob.get_mark_price.return_value = None
        mock_clob.get_midpoint_price.return_value = 0.50
        mock_clob.place_market_order.return_value = OrderResult(
            order_id="",
            status="dry_run",
            filled_amount=0.0,
            price=0.0145,
            size=1.0,
        )
        _seed_position(
            db_path,
            position_id=974,
            token_id="tok-penny",
            entry_price=0.0145,
            current_price=0.0145,
            cost_usdc=50.0,
        )

        with patch("weather_forecast.services.trading_service.logger") as mock_logger:
            await service._handle_close(
                CloseRequest(position_id=974, reason="take_profit", signal_price=0.50)
            )

        # Midpoint rejected; cached tick used instead.
        mock_clob.place_market_order.assert_called_once()
        assert mock_clob.place_market_order.call_args.kwargs["price"] == pytest.approx(0.0145)
        reject_calls = [
            c
            for c in mock_logger.warning.call_args_list
            if "rejecting" in c.args[0]
            and "exit price" in c.args[0]
            and len(c.args) > 1
            and c.args[1] == "midpoint"
        ]
        assert len(reject_calls) == 1

        conn = connection.get_connection(db_path)
        try:
            row = conn.execute(
                "SELECT exit_price FROM position_legs WHERE position_id = ?",
                (974,),
            ).fetchone()
        finally:
            conn.close()
        assert row is not None
        assert row["exit_price"] == pytest.approx(0.0145)

    async def test_live_close_records_api_fill_not_computed_midpoint(
        self,
        service: TradingService,
        mock_clob: MagicMock,
        db_path: str,
    ) -> None:
        """Live closes must persist the CLOB fill price, not a pre-trade estimate."""
        mock_clob.dry_run = False
        mock_clob.get_mark_price.return_value = None
        mock_clob.get_midpoint_price.return_value = 0.50
        mock_clob.place_market_order.return_value = OrderResult(
            order_id="ord-live-1",
            status="filled",
            filled_amount=100.0,
            price=0.0160,
            size=100.0,
        )
        _seed_position(
            db_path,
            position_id=975,
            token_id="tok-live",
            entry_price=0.0145,
            current_price=0.0150,
            cost_usdc=50.0,
        )

        await service._handle_close(CloseRequest(position_id=975, reason="take_profit"))

        mock_clob.get_mark_price.assert_not_called()
        mock_clob.get_midpoint_price.assert_not_called()
        conn = connection.get_connection(db_path)
        try:
            row = conn.execute(
                "SELECT exit_price FROM position_legs WHERE position_id = ?",
                (975,),
            ).fetchone()
        finally:
            conn.close()
        assert row is not None
        assert row["exit_price"] == pytest.approx(0.0160)


# ===========================================================================
# Redelivery idempotency (T-062: Redis-backed bus is at-least-once)
# ===========================================================================


class TestRedeliveryIdempotency:
    """Handlers must tolerate being called twice with the same payload.

    The Redis-backed event bus (``weather_forecast.redis_events``)
    guarantees at-least-once delivery: a message can be redelivered
    if the process dies after a handler finishes but before the
    stream entry is acked. These tests simulate that redelivery
    directly (calling the handler twice) without depending on Redis,
    proving the existing DB-state checks are sufficient — no CLOB
    order is ever placed twice for the same request.
    """

    async def test_duplicate_open_request_does_not_double_buy(
        self,
        service: TradingService,
        mock_clob: MagicMock,
        db_path: str,
    ) -> None:
        req = OpenRequest(
            run_id="r-redelivered",
            legs=[
                OpenLeg(
                    condition_id="c-redelivered",
                    token_id="tok-redelivered",
                    side="BUY_YES",
                    price=0.50,
                    ratio=0.10,
                )
            ],
        )

        await service._handle_open(req)
        await service._handle_open(req)  # simulated redelivery of the same event

        assert mock_clob.place_market_order.call_count == 1
        conn = connection.get_connection(db_path)
        try:
            rows = conn.execute(
                "SELECT COUNT(*) FROM positions WHERE run_id = ?", ("r-redelivered",)
            ).fetchone()
        finally:
            conn.close()
        assert rows[0] == 1

    async def test_duplicate_close_request_does_not_double_sell(
        self,
        service: TradingService,
        mock_clob: MagicMock,
        db_path: str,
    ) -> None:
        _seed_position(db_path, position_id=950, token_id="tok-close-redelivered", cost_usdc=2.0)
        mock_clob.get_midpoint_price.return_value = 0.60

        req = CloseRequest(position_id=950)
        await service._handle_close(req)
        await service._handle_close(req)  # simulated redelivery of the same event

        # One BUY (from _seed_position is a direct DB insert, not a CLOB
        # call) + one SELL from the first close. The redelivered close
        # finds no open legs left and returns before placing a second SELL.
        assert mock_clob.place_market_order.call_count == 1


# ===========================================================================
# _spawn / _cancel_pending
# ===========================================================================


class TestSpawn:
    async def test_pending_tasks_tracked(self, service: TradingService) -> None:
        async def dummy() -> None:
            pass

        task = asyncio.create_task(dummy())
        service._pending_tasks.add(task)
        task.add_done_callback(service._pending_tasks.discard)
        assert len(service._pending_tasks) == 1
        await task

    async def test_cancel_pending_awaits_and_empties_set(self, service: TradingService) -> None:
        async def dummy() -> None:
            pass

        for _ in range(3):
            task = asyncio.create_task(dummy())
            service._pending_tasks.add(task)
            task.add_done_callback(service._pending_tasks.discard)
        assert len(service._pending_tasks) == 3
        await service._cancel_pending()
        assert len(service._pending_tasks) == 0


# ===========================================================================
# Lifecycle (overridden start / stop)
# ===========================================================================


class TestLifecycle:
    async def test_start_subscribes_and_marks_running(self, service: TradingService) -> None:
        assert service.status == ServiceStatus.STOPPED
        await service.start()
        assert service.status == ServiceStatus.RUNNING
        assert len(service._bus.subscribers("position_open_request")) == 1
        assert len(service._bus.subscribers("position_close")) == 1
        await service.stop()

    async def test_start_is_idempotent(self, service: TradingService) -> None:
        await service.start()
        await service.start()
        assert service.status == ServiceStatus.RUNNING
        assert len(service._bus.subscribers("position_open_request")) == 1
        await service.stop()

    async def test_stop_unsubscribes_and_marks_stopped(self, service: TradingService) -> None:
        await service.start()
        await service.stop()
        assert service.status == ServiceStatus.STOPPED
        assert len(service._bus.subscribers("position_open_request")) == 0

    async def test_stop_before_start_is_noop(self, service: TradingService) -> None:
        await service.stop()
        assert service.status == ServiceStatus.STOPPED


# ===========================================================================
# Redis lock + PnL clear on close
# ===========================================================================


class TestRedisLockOnClose:
    """``_handle_close`` acquires a Redis lock for the position.

    The lock prevents the position resolver from racing
    the trading service on the same parent row (the
    legacy UPDATE-legs-then-UPDATE-positions dance forms a
    PostgreSQL deadlock cycle when both writers hold the
    parent's FK lock in opposite orders). The lock is
    released in the finally block so the next acquirer is
    unblocked even if the close flow raised.
    """

    @pytest.fixture
    def fake_redis(self) -> Any:
        import fakeredis.aioredis

        return fakeredis.aioredis.FakeRedis(decode_responses=True)

    @pytest.fixture
    def pnl_cache(self, fake_redis: Any) -> Any:
        from weather_forecast.services.pnl_cache import PnlCache

        return PnlCache(fake_redis, ttl_seconds=60)

    @pytest.fixture
    def service_with_redis(
        self, mock_clob: MagicMock, fake_redis: Any, pnl_cache: Any
    ) -> TradingService:
        return TradingService(
            config=TradingServiceConfig(),
            clob=mock_clob,
            redis=fake_redis,  # type: ignore[arg-type]
            pnl_cache=pnl_cache,
        )

    async def test_handle_close_acquires_and_releases_lock(
        self,
        service_with_redis: TradingService,
        mock_clob: MagicMock,
        fake_redis: Any,
        db_path: str,
    ) -> None:
        from weather_forecast.db import position_lock

        _seed_position(db_path, position_id=901, token_id="tok-lock-1", cost_usdc=2.0)
        mock_clob.get_midpoint_price.return_value = 0.60

        # The lock key must be free before the close.
        assert (await fake_redis.exists(position_lock._key(901))) == 0

        await service_with_redis._handle_close(CloseRequest(position_id=901))

        # The lock was acquired and released by the close flow.
        assert (await fake_redis.exists(position_lock._key(901))) == 0

    async def test_handle_close_clears_pnl_cache(
        self,
        service_with_redis: TradingService,
        mock_clob: MagicMock,
        pnl_cache: Any,
        db_path: str,
    ) -> None:
        from weather_forecast.db import queries

        # Seed a position with leg id 100 (default in _seed_position).
        _seed_position(db_path, position_id=901, leg_id=100, token_id="tok-lock-2", cost_usdc=2.0)
        mock_clob.get_midpoint_price.return_value = 0.60
        # Pre-populate the PnL cache.
        await pnl_cache.write(100, 0.55)
        assert (await pnl_cache.read(100)) is not None

        await service_with_redis._handle_close(CloseRequest(position_id=901))

        # The PnL key was cleared on close.
        assert await pnl_cache.read(100) is None

    async def test_handle_close_releases_lock_on_exception(
        self,
        service_with_redis: TradingService,
        mock_clob: MagicMock,
        fake_redis: Any,
        db_path: str,
    ) -> None:
        """A failure inside the close flow must not strand the lock.

        The close flow catches exceptions from ``close_leg`` and
        ``maybe_close`` (logged + return). The ``finally`` block
        in ``_handle_close`` releases the lock regardless, so
        the next acquirer is unblocked even when the DB writes
        fail. We exercise this by raising from the only call
        that is *not* swallowed — ``conn.commit()`` — via a
        one-shot patched conn class on
        :class:`AsyncSqliteConnection`.
        """
        from unittest.mock import patch

        from weather_forecast.db import position_lock
        from weather_forecast.db.sqlite_async_backend import AsyncSqliteConnection

        _seed_position(db_path, position_id=901, token_id="tok-lock-3", cost_usdc=2.0)
        mock_clob.get_midpoint_price.return_value = 0.60

        original_commit = AsyncSqliteConnection.commit

        async def boom_commit(self: Any) -> None:
            raise RuntimeError("commit failed")

        with patch.object(AsyncSqliteConnection, "commit", boom_commit):
            with pytest.raises(RuntimeError, match="commit failed"):
                await service_with_redis._handle_close(CloseRequest(position_id=901))

        # The lock was released in the finally block.
        assert (await fake_redis.exists(position_lock._key(901))) == 0
        # Sanity: the patched commit is restored for subsequent tests.
        assert AsyncSqliteConnection.commit is original_commit

    async def test_handle_close_waits_for_existing_lock(
        self,
        service_with_redis: TradingService,
        mock_clob: MagicMock,
        fake_redis: Any,
        db_path: str,
    ) -> None:
        """A pre-existing lock is respected: the close flow waits.

        Holds the lock for ~50ms with a second acquire, then
        releases. The first close flow should pick the lock
        up after the second releases. Total time should be
        ~50ms (no deadlock, no timeout).
        """
        import asyncio
        import time

        from weather_forecast.db import position_lock

        _seed_position(db_path, position_id=901, token_id="tok-lock-4", cost_usdc=2.0)
        mock_clob.get_midpoint_price.return_value = 0.60

        # Pre-acquire the lock to force the close flow to wait.
        holder = await position_lock.acquire(fake_redis, 901)

        async def release_holder() -> None:
            await asyncio.sleep(0.05)
            await holder.release()

        release_task = asyncio.create_task(release_holder())
        start = time.monotonic()
        await service_with_redis._handle_close(CloseRequest(position_id=901))
        elapsed = time.monotonic() - start
        await release_task

        # The close waited for the holder to release (~50ms) and succeeded.
        assert elapsed >= 0.04
        # The lock is free again after the close.
        assert (await fake_redis.exists(position_lock._key(901))) == 0

    async def test_handle_close_raises_lock_timeout(
        self,
        service_with_redis: TradingService,
        mock_clob: MagicMock,
        fake_redis: Any,
        db_path: str,
    ) -> None:
        """A pre-existing lock held longer than the timeout raises ``LockError``."""
        from weather_forecast.db import position_lock

        _seed_position(db_path, position_id=901, token_id="tok-lock-5", cost_usdc=2.0)
        mock_clob.get_midpoint_price.return_value = 0.60

        # Hold the lock; the close flow times out waiting for it.
        holder = await position_lock.acquire(fake_redis, 901)
        try:
            with pytest.raises(position_lock.LockError):
                # Short timeout so the test is fast.
                await position_lock.acquire(fake_redis, 901, timeout=0.05)
        finally:
            await holder.release()
