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
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

os.environ["_WEATHER_BOT_SKIP_IMPORT_VALIDATION"] = "1"

from weather_forecast.db import connection, queries
from weather_forecast.db.async_connection import get_async_connection as _real_get_async_connection
from weather_forecast.events import reset_bus
from weather_forecast.models.trade import OrderResult
from weather_forecast.services import ServiceStatus
from weather_forecast.services.trading_service import (
    CloseRequest,
    ExitRequest,
    OpenRequest,
    TradingService,
    TradingServiceConfig,
)

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _patch_db(db_path: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """Route all ``get_connection()`` and ``get_async_connection()``
    calls to the temp file so the TradingService handlers (which now
    use the async queries layer) see the same database as the test
    seeding helpers.
    """
    monkeypatch.setattr(
        queries,
        "get_connection",
        lambda: connection.get_connection(db_path),
    )
    monkeypatch.setattr(
        "weather_forecast.services.trading_service.get_async_connection",
        lambda: _real_get_async_connection(db_path),
    )


@pytest.fixture(autouse=True)
def _reset_bus() -> None:
    reset_bus()


@pytest.fixture
def mock_clob() -> MagicMock:
    clob = MagicMock()
    clob.place_limit_order.return_value = OrderResult(
        order_id="",
        status="dry_run",
        filled_amount=0.0,
        price=0.50,
        size=1.0,
    )
    clob.get_midpoint_price.return_value = 0.55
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


def _seed_run(conn: Any, run_id: str = "test-run") -> None:
    conn.execute(
        "INSERT OR IGNORE INTO runs (id, status) VALUES (?, 'completed')",
        (run_id,),
    )
    conn.commit()


def _seed_position(db_path: str, **overrides: Any) -> int:
    """Insert a run + trade + position into *db_path*.  Returns position id."""
    run_id = overrides.get("run_id", "test-run")
    trade_id = overrides.get("trade_id", "t1")
    condition_id = overrides.get("condition_id", "c1")
    token_id = overrides.get("token_id", "tok1")
    entry_price = overrides.get("entry_price", 0.50)
    current_price = overrides.get("current_price", 0.50)
    size = overrides.get("size", 1.0)
    position_id = overrides.get("position_id", 1)
    trade_side = overrides.get("trade_side", "BUY")

    conn = connection.get_connection(db_path)
    try:
        _seed_run(conn, run_id)
        conn.execute(
            "INSERT INTO trades (id, run_id, condition_id, token_id, side, price, size, status) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, 'filled')",
            (trade_id, run_id, condition_id, token_id, trade_side, entry_price, size),
        )
        conn.execute(
            "INSERT INTO positions (id, trade_id, condition_id, token_id, entry_price, current_price, size, status) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, 'open')",
            (position_id, trade_id, condition_id, token_id, entry_price, current_price, size),
        )
        conn.commit()
    finally:
        conn.close()
    return position_id


# ===========================================================================
# Payload model tests
# ===========================================================================


class TestOpenRequest:
    def test_valid_payload(self) -> None:
        req = OpenRequest(
            run_id="r1",
            condition_id="cond-1",
            token_id="tok-1",
            side="BUY_YES",
            price=0.50,
            forecast_prob=0.60,
            market_price=0.40,
            kelly_fraction=0.10,
        )
        assert req.run_id == "r1"

    def test_invalid_side(self) -> None:
        with pytest.raises(ValueError):
            OpenRequest(
                run_id="r1",
                condition_id="cond-1",
                token_id="tok-1",
                side="INVALID",
                price=0.50,
                forecast_prob=0.60,
                market_price=0.40,
                kelly_fraction=0.10,
            )

    def test_price_out_of_range(self) -> None:
        with pytest.raises(ValueError):
            OpenRequest(
                run_id="r1",
                condition_id="cond-1",
                token_id="tok-1",
                side="BUY_YES",
                price=99.0,
                forecast_prob=0.60,
                market_price=0.40,
                kelly_fraction=0.10,
            )

    def test_forecast_prob_out_of_range(self) -> None:
        with pytest.raises(ValueError):
            OpenRequest(
                run_id="r1",
                condition_id="cond-1",
                token_id="tok-1",
                side="BUY_YES",
                price=0.50,
                forecast_prob=1.5,
                market_price=0.40,
                kelly_fraction=0.10,
            )

    def test_market_price_out_of_range(self) -> None:
        with pytest.raises(ValueError):
            OpenRequest(
                run_id="r1",
                condition_id="cond-1",
                token_id="tok-1",
                side="BUY_YES",
                price=0.50,
                forecast_prob=0.60,
                market_price=0.0,
                kelly_fraction=0.10,
            )


class TestExitRequest:
    def test_valid(self) -> None:
        req = ExitRequest(position_id=1, token_id="tok-1", exit_price=0.60)
        assert req.position_id == 1


class TestCloseRequest:
    def test_valid(self) -> None:
        req = CloseRequest(position_id=1)
        assert req.position_id == 1


# ===========================================================================
# Handler tests (validation + delegation)
# ===========================================================================


class TestHandlers:
    async def test_on_open_request_valid_runs_handler(self, service: TradingService) -> None:
        service._handle_open = AsyncMock()  # type: ignore[method-assign]
        await service._on_open_request(
            {
                "run_id": "r1",
                "condition_id": "c1",
                "token_id": "t1",
                "side": "BUY_YES",
                "price": 0.50,
                "forecast_prob": 0.60,
                "market_price": 0.40,
                "kelly_fraction": 0.10,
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

    async def test_on_exit_valid_runs_handler(self, service: TradingService) -> None:
        service._handle_exit = AsyncMock()
        await service._on_exit({"position_id": 1, "token_id": "t1", "exit_price": 0.60})
        service._handle_exit.assert_awaited_once()

    async def test_on_exit_invalid_skipped(self, service: TradingService) -> None:
        service._handle_exit = AsyncMock()
        await service._on_exit({"position_id": -1})
        service._handle_exit.assert_not_awaited()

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


class TestHandleOpen:
    async def test_successful_open_creates_trade_and_position(
        self,
        service: TradingService,
        db_path: str,
    ) -> None:
        conn = connection.get_connection(db_path)
        try:
            _seed_run(conn, "r1")
        finally:
            conn.close()

        req = OpenRequest(
            run_id="r1",
            condition_id="c1",
            token_id="tok-open-1",
            side="BUY_YES",
            price=0.50,
            forecast_prob=0.60,
            market_price=0.40,
            kelly_fraction=0.08333,
        )
        await service._handle_open(req)

        trades = queries.get_trades_by_run("r1")
        assert len(trades) == 1
        assert trades[0]["token_id"] == "tok-open-1"
        assert trades[0]["side"] == "BUY"
        # size = kelly_fraction * position_budget = 0.08333 * 50 = ~4.17
        assert trades[0]["size"] == pytest.approx(4.17, abs=0.02)

        positions = queries.get_open_positions()
        assert len(positions) == 1
        assert positions[0]["token_id"] == "tok-open-1"
        assert positions[0]["entry_price"] == 0.50
        assert positions[0]["size"] == pytest.approx(4.17, abs=0.02)

    async def test_idempotent_skip_when_position_already_open(
        self,
        service: TradingService,
        db_path: str,
    ) -> None:
        _seed_position(db_path, condition_id="c1", token_id="tok1")

        req = OpenRequest(
            run_id="r2",
            condition_id="c1",
            token_id="tok1",
            side="BUY_YES",
            price=0.50,
            forecast_prob=0.60,
            market_price=0.40,
            kelly_fraction=0.10,
        )
        await service._handle_open(req)

        assert len(queries.get_trades_by_run("r2")) == 0

    async def test_clob_failure_does_not_create_trade(
        self,
        service: TradingService,
        mock_clob: MagicMock,
    ) -> None:
        mock_clob.place_limit_order.side_effect = RuntimeError("CLOB down")

        req = OpenRequest(
            run_id="r3",
            condition_id="c3",
            token_id="tok3",
            side="BUY_NO",
            price=0.30,
            forecast_prob=0.60,
            market_price=0.40,
            kelly_fraction=0.10,
        )
        await service._handle_open(req)

        assert len(queries.get_trades_by_run("r3")) == 0

    async def test_rejected_order_status_does_not_create_trade(
        self,
        service: TradingService,
        mock_clob: MagicMock,
    ) -> None:
        mock_clob.place_limit_order.return_value = OrderResult(
            order_id="", status="failed", filled_amount=0.0, price=0.50, size=1.0
        )

        req = OpenRequest(
            run_id="r4",
            condition_id="c4",
            token_id="tok4",
            side="BUY_YES",
            price=0.50,
            forecast_prob=0.60,
            market_price=0.40,
            kelly_fraction=0.10,
        )
        await service._handle_open(req)

        assert len(queries.get_trades_by_run("r4")) == 0

    async def test_skip_when_no_edge(
        self,
        service: TradingService,
        db_path: str,
    ) -> None:
        """kelly_fraction == 0 → skip."""
        conn = connection.get_connection(db_path)
        try:
            _seed_run(conn, "r5")
        finally:
            conn.close()

        req = OpenRequest(
            run_id="r5",
            condition_id="c5",
            token_id="tok5",
            side="BUY_YES",
            price=0.50,
            forecast_prob=0.30,
            market_price=0.40,
            kelly_fraction=0.0,
        )
        await service._handle_open(req)

        assert len(queries.get_trades_by_run("r5")) == 0

    async def test_skip_when_max_open_positions_reached(
        self,
        service: TradingService,
        db_path: str,
    ) -> None:
        """No new position when open count >= max_open_positions."""
        # Seed 5 open positions (max_open_positions defaults to 5)
        for i in range(5):
            _seed_position(
                db_path,
                position_id=100 + i,
                trade_id=f"t-max-{i}",
                condition_id=f"c-max-{i}",
                token_id=f"tok-max-{i}",
            )

        conn = connection.get_connection(db_path)
        try:
            _seed_run(conn, "r6")
        finally:
            conn.close()

        req = OpenRequest(
            run_id="r6",
            condition_id="c-new",
            token_id="tok-new",
            side="BUY_YES",
            price=0.50,
            forecast_prob=0.60,
            market_price=0.40,
            kelly_fraction=0.10,
        )
        await service._handle_open(req)

        assert len(queries.get_trades_by_run("r6")) == 0

    async def test_opens_when_under_max_positions(
        self,
        service: TradingService,
        db_path: str,
    ) -> None:
        """Position opens when count < max_open_positions."""
        # Seed 4 open positions (max_open_positions defaults to 5)
        for i in range(4):
            _seed_position(
                db_path,
                position_id=200 + i,
                trade_id=f"t-under-{i}",
                condition_id=f"c-under-{i}",
                token_id=f"tok-under-{i}",
            )

        conn = connection.get_connection(db_path)
        try:
            _seed_run(conn, "r7")
        finally:
            conn.close()

        req = OpenRequest(
            run_id="r7",
            condition_id="c-under-new",
            token_id="tok-under-new",
            side="BUY_YES",
            price=0.50,
            forecast_prob=0.60,
            market_price=0.40,
            kelly_fraction=0.10,
        )
        await service._handle_open(req)

        trades = queries.get_trades_by_run("r7")
        assert len(trades) == 1


# ===========================================================================
# _handle_exit tests
# ===========================================================================


class TestHandleExit:
    async def test_successful_exit_closes_position(
        self,
        service: TradingService,
        mock_clob: MagicMock,
        db_path: str,
    ) -> None:
        _seed_position(db_path, position_id=10, trade_id="t-exit-1", current_price=0.55)

        req = ExitRequest(position_id=10, token_id="tok1", exit_price=0.60)
        await service._handle_exit(req)

        row = queries.get_position_with_trade(10)
        assert row is not None
        assert row["status"] == "closed"

        call = mock_clob.place_limit_order.call_args
        assert call is not None
        args = call.args if hasattr(call, "args") else call[0]
        assert "BUY_NO" in args

    async def test_exit_nonexistent_position_skipped(
        self, service: TradingService, mock_clob: MagicMock
    ) -> None:
        req = ExitRequest(position_id=9999, token_id="tok1", exit_price=0.60)
        await service._handle_exit(req)
        mock_clob.place_limit_order.assert_not_called()

    async def test_exit_already_closed_position_skipped(
        self,
        service: TradingService,
        mock_clob: MagicMock,
        db_path: str,
    ) -> None:
        _seed_position(db_path, position_id=20, trade_id="t-exit-2", current_price=0.55)
        queries.close_position(20, 0.55)

        req = ExitRequest(position_id=20, token_id="tok1", exit_price=0.60)
        await service._handle_exit(req)
        mock_clob.place_limit_order.assert_not_called()

    async def test_exit_clob_failure_leaves_position_open(
        self,
        service: TradingService,
        mock_clob: MagicMock,
        db_path: str,
    ) -> None:
        _seed_position(db_path, position_id=30, trade_id="t-exit-3", current_price=0.55)
        mock_clob.place_limit_order.side_effect = RuntimeError("CLOB down")

        req = ExitRequest(position_id=30, token_id="tok1", exit_price=0.60)
        await service._handle_exit(req)

        row = queries.get_position_with_trade(30)
        assert row is not None
        assert row["status"] == "open"


# ===========================================================================
# _handle_close tests (manual close)
# ===========================================================================


class TestHandleClose:
    async def test_successful_close_uses_midpoint(
        self,
        service: TradingService,
        mock_clob: MagicMock,
        db_path: str,
    ) -> None:
        _seed_position(db_path, position_id=40, trade_id="t-close-1", current_price=0.50)
        mock_clob.get_midpoint_price.return_value = 0.55

        req = CloseRequest(position_id=40)
        await service._handle_close(req)

        row = queries.get_position_with_trade(40)
        assert row is not None
        assert row["status"] == "closed"

        call = mock_clob.place_limit_order.call_args
        args = call.args if hasattr(call, "args") else call[0]
        assert args[1] == 0.55

    async def test_close_falls_back_to_cached_price(
        self,
        service: TradingService,
        mock_clob: MagicMock,
        db_path: str,
    ) -> None:
        _seed_position(db_path, position_id=50, trade_id="t-close-2", current_price=0.45)
        mock_clob.get_midpoint_price.side_effect = RuntimeError("midpoint down")

        req = CloseRequest(position_id=50)
        await service._handle_close(req)

        row = queries.get_position_with_trade(50)
        assert row is not None
        assert row["status"] == "closed"

        call = mock_clob.place_limit_order.call_args
        args = call.args if hasattr(call, "args") else call[0]
        assert args[1] == 0.45

    async def test_close_no_price_returns_early(
        self,
        service: TradingService,
        mock_clob: MagicMock,
        db_path: str,
    ) -> None:
        _seed_position(db_path, position_id=60, trade_id="t-close-3", current_price=None)
        mock_clob.get_midpoint_price.side_effect = RuntimeError("midpoint down")

        req = CloseRequest(position_id=60)
        await service._handle_close(req)

        mock_clob.place_limit_order.assert_not_called()

    async def test_close_nonexistent_position_skipped(
        self, service: TradingService, mock_clob: MagicMock
    ) -> None:
        req = CloseRequest(position_id=9999)
        await service._handle_close(req)
        mock_clob.place_limit_order.assert_not_called()

    async def test_close_rejected_order_leaves_position_open(
        self,
        service: TradingService,
        mock_clob: MagicMock,
        db_path: str,
    ) -> None:
        _seed_position(db_path, position_id=70, trade_id="t-close-4", current_price=0.50)
        mock_clob.place_limit_order.return_value = OrderResult(
            order_id="", status="rejected", filled_amount=0.0, price=0.50, size=1.0
        )

        req = CloseRequest(position_id=70)
        await service._handle_close(req)

        row = queries.get_position_with_trade(70)
        assert row is not None
        assert row["status"] == "open"


# ===========================================================================
# Event emission tests (T-052)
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
        conn = connection.get_connection(db_path)
        try:
            _seed_run(conn, "r-open-emit")
        finally:
            conn.close()

        req = OpenRequest(
            run_id="r-open-emit",
            condition_id="c-open-emit",
            token_id="tok-open-emit",
            side="BUY_YES",
            price=0.50,
            forecast_prob=0.60,
            market_price=0.40,
            kelly_fraction=0.10,
        )
        await service._handle_open(req)
        self._handler.assert_called_once()
        payload = self._handler.call_args[0][0]
        assert payload["token_id"] == "tok-open-emit"
        assert payload["direction"] == "BUY_YES"
        assert payload["target_delta"] == 0.20
        assert payload["stop_loss_delta"] == 0.20

    async def test_does_not_emit_on_idempotent_skip(
        self,
        service: TradingService,
        db_path: str,
    ) -> None:
        _seed_position(db_path, condition_id="c-idem", token_id="tok-idem")

        req = OpenRequest(
            run_id="r-idem",
            condition_id="c-idem",
            token_id="tok-idem",
            side="BUY_YES",
            price=0.50,
            forecast_prob=0.60,
            market_price=0.40,
            kelly_fraction=0.10,
        )
        await service._handle_open(req)
        self._handler.assert_not_called()

    async def test_does_not_emit_on_clob_failure(
        self,
        service: TradingService,
        mock_clob: MagicMock,
    ) -> None:
        mock_clob.place_limit_order.side_effect = RuntimeError("CLOB down")

        req = OpenRequest(
            run_id="r-fail",
            condition_id="c-fail",
            token_id="tok-fail",
            side="BUY_YES",
            price=0.50,
            forecast_prob=0.60,
            market_price=0.40,
            kelly_fraction=0.10,
        )
        await service._handle_open(req)
        self._handler.assert_not_called()

    async def test_does_not_emit_on_kelly_zero(
        self,
        service: TradingService,
        mock_clob: MagicMock,
    ) -> None:
        """No event emitted when kelly_fraction <= 0 (no edge)."""
        req = OpenRequest(
            run_id="r-noedge",
            condition_id="c-noedge",
            token_id="tok-noedge",
            side="BUY_YES",
            price=0.50,
            forecast_prob=0.30,
            market_price=0.40,
            kelly_fraction=0.0,
        )
        await service._handle_open(req)
        self._handler.assert_not_called()


class TestPositionClosedEmission:
    """``_record_close`` emits ``position_closed`` on the bus."""

    @pytest.fixture(autouse=True)
    def _setup_bus(self, service: TradingService) -> None:
        self._handler = MagicMock()
        service._bus.on("position_closed", self._handler)

    async def test_emits_on_exit(
        self,
        service: TradingService,
        mock_clob: MagicMock,
        db_path: str,
    ) -> None:
        _seed_position(db_path, position_id=901, trade_id="t-exit-emit", token_id="tok-exit-e")

        req = ExitRequest(position_id=901, token_id="tok-exit-e", exit_price=0.60)
        await service._handle_exit(req)

        self._handler.assert_called_once()
        payload = self._handler.call_args[0][0]
        assert payload["position_id"] == 901
        assert payload["token_id"] == "tok-exit-e"
        assert payload["condition_id"] is not None

    async def test_does_not_emit_on_nonexistent_position(
        self,
        service: TradingService,
        mock_clob: MagicMock,
    ) -> None:
        req = ExitRequest(position_id=9999, token_id="tok-xxx", exit_price=0.60)
        await service._handle_exit(req)
        self._handler.assert_not_called()

    async def test_emits_on_manual_close(
        self,
        service: TradingService,
        mock_clob: MagicMock,
        db_path: str,
    ) -> None:
        _seed_position(db_path, position_id=902, trade_id="t-close-emit", token_id="tok-close-e")
        mock_clob.get_midpoint_price.return_value = 0.55

        req = CloseRequest(position_id=902)
        await service._handle_close(req)

        self._handler.assert_called_once()
        payload = self._handler.call_args[0][0]
        assert payload["position_id"] == 902
        assert payload["token_id"] == "tok-close-e"

    async def test_does_not_emit_on_clob_failure(
        self,
        service: TradingService,
        mock_clob: MagicMock,
        db_path: str,
    ) -> None:
        _seed_position(db_path, position_id=903, trade_id="t-close-fail", token_id="tok-close-f")
        mock_clob.place_limit_order.side_effect = RuntimeError("CLOB down")

        req = ExitRequest(position_id=903, token_id="tok-close-f", exit_price=0.60)
        await service._handle_exit(req)
        self._handler.assert_not_called()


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
        assert len(service._bus.subscribers("position_exit")) == 1
        assert len(service._bus.subscribers("position_close_request")) == 1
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
