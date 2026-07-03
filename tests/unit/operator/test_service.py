"""Unit tests for OperatorService.

Tests run against a temp-file sqlite via the async sqlite backend. The
production DB layer is the same code, just with psycopg as the
underlying driver; cross-driver behaviour is verified by the T-036
compose smoke test.

The CLOB client is mocked to control success/failure paths without
touching the network. The mocks emulate the sync interface; the
service wraps them in ``asyncio.to_thread``.
"""

from __future__ import annotations

import os
from typing import Any
from unittest.mock import MagicMock

import pytest

os.environ["_WEATHER_BOT_SKIP_IMPORT_VALIDATION"] = "1"

from weather_forecast.config import Settings, get_settings
from weather_forecast.db import async_connection
from weather_forecast.db.sqlite_async_backend import AsyncSqliteConnection
from weather_forecast.models.trade import OrderResult
from weather_forecast.operator import OperatorService
from weather_forecast.operator.models import (
    CloseResult,
    CloseResults,
    PositionView,
)

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def settings() -> Settings:
    """Real settings with ``dry_run=True`` (no wallet key needed)."""
    s = get_settings()
    return s.model_copy(update={"dry_run": True})


@pytest.fixture
def mock_clob() -> MagicMock:
    """MagicMock standing in for ClobClientWrapper."""
    clob = MagicMock()
    clob.get_midpoint_price.return_value = 0.50
    clob.place_limit_order.return_value = OrderResult(
        order_id="",
        status="dry_run",
        filled_amount=0.0,
        price=0.50,
        size=1.0,
    )
    return clob


@pytest.fixture
async def db_conn() -> Any:
    """Fresh in-memory async sqlite connection per test."""
    c = await async_connection.get_async_connection(":memory:")
    assert isinstance(c, AsyncSqliteConnection)
    try:
        yield c
    finally:
        await c.close()


async def _seed_open_position(
    conn: Any,
    *,
    position_id: int = 1,
    trade_id: str = "t1",
    run_id: str | None = None,
    condition_id: str = "c1",
    token_id: str = "tok1",
    side: str = "BUY",
    entry_price: float = 0.50,
    current_price: float | None = None,
    size: float = 1.0,
    market_question: str | None = None,
) -> None:
    """Insert a run + trade + position (and optional market) for testing.

    ``run_id`` defaults to ``"r{position_id}"`` so multiple seeds in the
    same DB don't collide on the runs primary key.
    """
    if run_id is None:
        run_id = f"r{position_id}"
    await (
        await conn.execute("INSERT INTO runs (id, status) VALUES (?, 'completed')", (run_id,))
    ).close()
    await (
        await conn.execute(
            """
        INSERT INTO trades
            (id, run_id, condition_id, token_id, side, price, size, status)
        VALUES (?, ?, ?, ?, ?, ?, ?, 'filled')
        """,
            (trade_id, run_id, condition_id, token_id, side, entry_price, size),
        )
    ).close()
    if current_price is None:
        await (
            await conn.execute(
                """
            INSERT INTO positions
                (id, trade_id, condition_id, token_id, entry_price, size, status)
            VALUES (?, ?, ?, ?, ?, ?, 'open')
            """,
                (position_id, trade_id, condition_id, token_id, entry_price, size),
            )
        ).close()
    else:
        await (
            await conn.execute(
                """
            INSERT INTO positions
                (id, trade_id, condition_id, token_id, entry_price, current_price, size, status)
            VALUES (?, ?, ?, ?, ?, ?, ?, 'open')
            """,
                (position_id, trade_id, condition_id, token_id, entry_price, current_price, size),
            )
        ).close()
    if market_question is not None:
        await (
            await conn.execute(
                """
            INSERT INTO markets (condition_id, question, city, bucket_temp, token_ids_json)
            VALUES (?, ?, 'London', 22.0, '[]')
            """,
                (condition_id, market_question),
            )
        ).close()


# ---------------------------------------------------------------------------
# PositionView.is_profitable
# ---------------------------------------------------------------------------


class TestIsProfitable:
    """PositionView.is_profitable is the threshold-driven filter."""

    def test_buy_profitable_when_current_above_entry_plus_threshold(self) -> None:
        v = PositionView(
            id=1,
            trade_id="t",
            condition_id="c",
            token_id="tok",
            side="BUY",
            entry_price=0.50,
            current_price=0.60,
            size=1.0,
            opened_at="2026-07-03 12:00:00",
        )
        assert v.is_profitable(0.05) is True
        assert v.is_profitable(0.10) is True
        assert v.is_profitable(0.20) is False  # 0.60 < 0.50 + 0.20

    def test_sell_profitable_when_current_below_entry_minus_threshold(self) -> None:
        v = PositionView(
            id=1,
            trade_id="t",
            condition_id="c",
            token_id="tok",
            side="SELL",
            entry_price=0.50,
            current_price=0.40,
            size=1.0,
            opened_at="2026-07-03 12:00:00",
        )
        assert v.is_profitable(0.05) is True
        assert v.is_profitable(0.10) is True
        assert v.is_profitable(0.20) is False  # 0.40 > 0.50 - 0.20

    def test_no_current_price_never_profitable(self) -> None:
        v = PositionView(
            id=1,
            trade_id="t",
            condition_id="c",
            token_id="tok",
            side="BUY",
            entry_price=0.50,
            current_price=None,
            size=1.0,
            opened_at="2026-07-03 12:00:00",
        )
        assert v.is_profitable(0.0) is False
        assert v.is_profitable(0.50) is False

    def test_exact_threshold_does_count(self) -> None:
        """``>=`` boundary: current == entry + threshold IS profitable."""
        v = PositionView(
            id=1,
            trade_id="t",
            condition_id="c",
            token_id="tok",
            side="BUY",
            entry_price=0.50,
            current_price=0.55,
            size=1.0,
            opened_at="2026-07-03 12:00:00",
        )
        # current 0.55, entry 0.50, threshold 0.05 -> 0.55 >= 0.55 -> True
        assert v.is_profitable(0.05) is True
        # current 0.55, entry 0.50, threshold 0.06 -> 0.55 < 0.56 -> False
        assert v.is_profitable(0.06) is False


# ---------------------------------------------------------------------------
# CloseResults aggregate
# ---------------------------------------------------------------------------


class TestCloseResults:
    """CloseResults aggregates per-position outcomes."""

    def test_succeeded_total(self) -> None:
        results = CloseResults(
            results=[
                CloseResult(position_id=1, success=True, status="dry_run"),
                CloseResult(position_id=2, success=False, error_message="boom"),
                CloseResult(position_id=3, success=True, status="filled"),
            ]
        )
        assert results.succeeded == 2
        assert results.total == 3
        assert results.all_succeeded is False

    def test_all_succeeded(self) -> None:
        results = CloseResults(
            results=[
                CloseResult(position_id=1, success=True),
                CloseResult(position_id=2, success=True),
            ]
        )
        assert results.all_succeeded is True

    def test_empty_results(self) -> None:
        results = CloseResults(results=[])
        assert results.succeeded == 0
        assert results.total == 0
        assert results.all_succeeded is False  # explicitly False for empty


# ---------------------------------------------------------------------------
# Service-level "not found" / "no write" paths
# ---------------------------------------------------------------------------


class TestServiceNotFoundPaths:
    """Early-return paths: no DB row means no CLOB call, no DB write."""

    async def test_close_unknown_position_returns_failure(
        self, settings: Settings, mock_clob: MagicMock
    ) -> None:
        """A non-existent position id returns a failure result (not an exception)."""
        s = settings.model_copy(update={"database_url": "sqlite:///:memory:"})
        service = OperatorService(settings=s, clob=mock_clob)
        result = await service.close_position_manual(9999)
        assert result.success is False
        assert "not found" in (result.error_message or "").lower()
        # CLOB must NOT be called when the position doesn't exist.
        assert mock_clob.place_limit_order.call_count == 0

    async def test_list_open_on_empty_db_returns_empty(
        self, settings: Settings, mock_clob: MagicMock
    ) -> None:
        s = settings.model_copy(update={"database_url": "sqlite:///:memory:"})
        service = OperatorService(settings=s, clob=mock_clob)
        assert await service.list_open_positions() == []


# ---------------------------------------------------------------------------
# End-to-end: shared temp-file DB across the service
# ---------------------------------------------------------------------------
#
# The above tests use a per-call in-memory DB (each ``":memory:"``
# opens a fresh private DB). To exercise the *full* close flow we need
# a DB the service can see, hence a temp file. The test patches
# ``get_async_connection`` to point at the same file for every call
# the service makes.


def _make_patched_get_async_connection(db_path: str, ac_module: Any) -> Any:
    """Build a coroutine that returns a fresh connection to *db_path* each call.

    The service closes the connection after each operation; a fresh
    connection per call is the desired production pattern, and a
    fresh connection per call to the same file works fine for sqlite.
    """

    async def _patched(database: str | None = None) -> Any:
        return await ac_module._connect_by_url(f"sqlite:///{db_path}")

    return _patched


class TestCloseWithSharedDb:
    """End-to-end close flow with a shared temp-file DB across the service."""

    @pytest.fixture
    def temp_db(self, tmp_path: Any) -> str:
        return str(tmp_path / "operator_test.db")

    async def test_dry_run_close_marks_position_closed(
        self,
        settings: Settings,
        mock_clob: MagicMock,
        monkeypatch: pytest.MonkeyPatch,
        temp_db: str,
    ) -> None:
        """Full flow: position exists, midpoint fetched, order submitted in dry-run, position marked closed."""
        seed = await async_connection.get_async_connection(temp_db)
        await _seed_open_position(seed, position_id=1, current_price=0.50)
        await seed.close()

        from weather_forecast.db import async_connection as ac

        monkeypatch.setattr(
            ac,
            "get_async_connection",
            _make_patched_get_async_connection(temp_db, ac),
        )
        s = settings.model_copy(update={"database_url": f"sqlite:///{temp_db}"})
        service = OperatorService(settings=s, clob=mock_clob)

        result = await service.close_position_manual(1)
        assert result.success is True
        assert result.status == "dry_run"
        assert result.exit_price == 0.50

        verify = await async_connection.get_async_connection(temp_db)
        try:
            rows = await (
                await verify.execute("SELECT status, current_price FROM positions WHERE id = 1")
            ).fetchall()
            assert rows[0]["status"] == "closed"
            assert rows[0]["current_price"] == 0.50
        finally:
            await verify.close()

        call = mock_clob.place_limit_order.call_args
        # Service calls place_limit_order positionally: (token_id, price, size, side).
        assert call.args[0] == "tok1"
        assert call.args[1] == 0.50
        assert call.args[2] == 1.0
        assert call.args[3] == "BUY_NO"

    async def test_order_failure_leaves_position_open(
        self,
        settings: Settings,
        mock_clob: MagicMock,
        monkeypatch: pytest.MonkeyPatch,
        temp_db: str,
    ) -> None:
        """If the CLOB order fails, the position stays open."""
        mock_clob.place_limit_order.return_value = OrderResult(
            order_id="ord-123",
            status="failed",
            filled_amount=0.0,
            price=0.50,
            size=1.0,
        )
        seed = await async_connection.get_async_connection(temp_db)
        await _seed_open_position(seed, position_id=2, current_price=0.50)
        await seed.close()

        from weather_forecast.db import async_connection as ac

        monkeypatch.setattr(
            ac,
            "get_async_connection",
            _make_patched_get_async_connection(temp_db, ac),
        )
        s = settings.model_copy(update={"database_url": f"sqlite:///{temp_db}"})
        service = OperatorService(settings=s, clob=mock_clob)

        result = await service.close_position_manual(2)
        assert result.success is False
        assert result.status == "failed"
        assert result.order_id == "ord-123"

        verify = await async_connection.get_async_connection(temp_db)
        try:
            rows = await (
                await verify.execute("SELECT status FROM positions WHERE id = 2")
            ).fetchall()
            assert rows[0]["status"] == "open"
        finally:
            await verify.close()

    async def test_midpoint_out_of_bounds_uses_cached_price(
        self,
        settings: Settings,
        mock_clob: MagicMock,
        monkeypatch: pytest.MonkeyPatch,
        temp_db: str,
    ) -> None:
        """Live midpoint out of bounds -> fall back to the cached current_price."""
        mock_clob.get_midpoint_price.return_value = 1.5  # out of [0.01, 0.99]
        seed = await async_connection.get_async_connection(temp_db)
        await _seed_open_position(seed, position_id=3, current_price=0.65)
        await seed.close()

        from weather_forecast.db import async_connection as ac

        monkeypatch.setattr(
            ac,
            "get_async_connection",
            _make_patched_get_async_connection(temp_db, ac),
        )
        s = settings.model_copy(update={"database_url": f"sqlite:///{temp_db}"})
        service = OperatorService(settings=s, clob=mock_clob)

        result = await service.close_position_manual(3)
        assert result.success is True
        call = mock_clob.place_limit_order.call_args
        # (token_id, price, size, side) — price should be the cached 0.65.
        assert call.args[1] == 0.65

    async def test_close_all_continues_on_failure(
        self,
        settings: Settings,
        mock_clob: MagicMock,
        monkeypatch: pytest.MonkeyPatch,
        temp_db: str,
    ) -> None:
        """A failure in one position does not abort the batch."""
        seed = await async_connection.get_async_connection(temp_db)
        await _seed_open_position(seed, position_id=10, current_price=0.50)
        await _seed_open_position(
            seed,
            position_id=11,
            trade_id="t11",
            token_id="tok11",
            current_price=0.50,
        )
        await _seed_open_position(
            seed,
            position_id=12,
            trade_id="t12",
            token_id="tok12",
            current_price=0.50,
        )
        await seed.close()

        from weather_forecast.db import async_connection as ac

        monkeypatch.setattr(
            ac,
            "get_async_connection",
            _make_patched_get_async_connection(temp_db, ac),
        )

        def _side_effect(*args: Any, **kwargs: Any) -> OrderResult:
            # place_limit_order is called positionally: (token_id, price, size, side)
            if args and args[0] == "tok11":
                raise ConnectionError("CLOB temporary failure")
            return OrderResult(
                order_id="",
                status="dry_run",
                filled_amount=0.0,
                price=(args[1] if len(args) > 1 else 0.50),
                size=(args[2] if len(args) > 2 else 1.0),
            )

        mock_clob.place_limit_order.side_effect = _side_effect

        s = settings.model_copy(update={"database_url": f"sqlite:///{temp_db}"})
        service = OperatorService(settings=s, clob=mock_clob)

        batch = await service.close_all_positions()
        assert batch.total == 3
        assert batch.succeeded == 2
        assert batch.all_succeeded is False

        verify = await async_connection.get_async_connection(temp_db)
        try:
            for pid, expected in [(10, "closed"), (11, "open"), (12, "closed")]:
                rows = await (
                    await verify.execute("SELECT status FROM positions WHERE id = ?", (pid,))
                ).fetchall()
                assert rows[0]["status"] == expected, f"position {pid} expected {expected}"
        finally:
            await verify.close()

    async def test_close_profitable_filters_by_threshold(
        self,
        settings: Settings,
        mock_clob: MagicMock,
        monkeypatch: pytest.MonkeyPatch,
        temp_db: str,
    ) -> None:
        """close_profitable only closes positions meeting the threshold."""
        seed = await async_connection.get_async_connection(temp_db)
        await _seed_open_position(
            seed,
            position_id=20,
            current_price=0.80,
            entry_price=0.50,
        )
        await _seed_open_position(
            seed,
            position_id=21,
            trade_id="t21",
            token_id="tok21",
            current_price=0.55,
            entry_price=0.50,
        )
        await _seed_open_position(
            seed,
            position_id=22,
            trade_id="t22",
            token_id="tok22",
            current_price=0.71,
            entry_price=0.50,
        )
        await seed.close()

        from weather_forecast.db import async_connection as ac

        monkeypatch.setattr(
            ac,
            "get_async_connection",
            _make_patched_get_async_connection(temp_db, ac),
        )
        s = settings.model_copy(update={"database_url": f"sqlite:///{temp_db}"})
        service = OperatorService(settings=s, clob=mock_clob)

        batch = await service.close_profitable_positions()
        # Only 20 and 22 are profitable (default threshold 0.20).
        assert batch.total == 2
        assert {r.position_id for r in batch.results} == {20, 22}
        assert all(r.success for r in batch.results)

        verify = await async_connection.get_async_connection(temp_db)
        try:
            for pid, expected in [(20, "closed"), (21, "open"), (22, "closed")]:
                rows = await (
                    await verify.execute("SELECT status FROM positions WHERE id = ?", (pid,))
                ).fetchall()
                assert rows[0]["status"] == expected, f"position {pid} expected {expected}"
        finally:
            await verify.close()
