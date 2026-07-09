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
from unittest.mock import MagicMock, patch

import pytest

os.environ["_WEATHER_BOT_SKIP_IMPORT_VALIDATION"] = "1"

from weather_forecast.config import Settings, get_settings
from weather_forecast.db import async_connection
from weather_forecast.db.sqlite_async_backend import AsyncSqliteConnection
from weather_forecast.models.position import Position, PositionLeg
from weather_forecast.models.trade import OrderResult
from weather_forecast.operator import OperatorService
from weather_forecast.operator.models import (
    CloseResult,
    CloseResults,
    StatisticsView,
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
    clob.place_market_order.return_value = OrderResult(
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
    leg_id: int | None = None,
    run_id: str | None = None,
    condition_id: str = "c1",
    token_id: str = "tok1",
    direction: str = "YES",
    entry_price: float = 0.50,
    current_price: float | None = None,
    exit_price: float | None = None,
    cost_usdc: float = 1.0,
    shares: float = 1.0,
    fee_rate: float | None = None,
    fees_paid: float = 0.0,
) -> None:
    """Insert a position + leg for testing.

    T-059: the trade concept is gone; the position row is the
    aggregate, the leg row is the atomic exposure.

    T-060a: no ``runs`` or ``markets`` table to seed. ``run_id`` is a
    free-form string; default ``"r{position_id}"`` keeps multiple
    seeds in the same DB unique.
    """
    if leg_id is None:
        leg_id = position_id  # default: vary by position to avoid UNIQUE conflicts
    if run_id is None:
        run_id = f"r{position_id}"
    await (
        await conn.execute(
            """
            INSERT INTO positions
                (id, run_id, status, target_delta, stop_loss_delta)
            VALUES (?, ?, 'open', 0.20, 0.20)
            """,
            (position_id, run_id),
        )
    ).close()
    if current_price is None:
        await (
            await conn.execute(
                """
            INSERT INTO position_legs
                (id, position_id, condition_id, token_id, direction,
                 entry_price, cost_usdc, shares, status, fee_rate, fees_paid, order_id)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'open', ?, ?, 'order-1')
            """,
                (
                    leg_id,
                    position_id,
                    condition_id,
                    token_id,
                    direction,
                    entry_price,
                    cost_usdc,
                    shares,
                    fee_rate,
                    fees_paid,
                ),
            )
        ).close()
    else:
        await (
            await conn.execute(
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
        ).close()


async def _seed_closed_position(
    conn: Any,
    *,
    position_id: int = 1,
    leg_id: int = 1,
    run_id: str | None = None,
    condition_id: str = "c1",
    token_id: str = "tok1",
    direction: str = "YES",
    entry_price: float = 0.50,
    exit_price: float = 0.55,
    cost_usdc: float = 1.0,
    shares: float = 1.0,
    fee_rate: float | None = None,
    fees_paid: float = 0.0,
) -> None:
    """Insert a closed position + closed leg (T-059 / T-060a).

    T-060a: no ``runs`` table to seed. ``run_id`` is a free-form string.
    """
    if run_id is None:
        run_id = f"r{position_id}"
    await (
        await conn.execute(
            """
            INSERT INTO positions
                (id, run_id, status, opened_at, closed_at, target_delta, stop_loss_delta)
            VALUES (?, ?, 'closed', '2026-07-03 00:00:00', '2026-07-03 12:00:00', 0.20, 0.20)
            """,
            (position_id, run_id),
        )
    ).close()
    await (
        await conn.execute(
            """
            INSERT INTO position_legs
                (id, position_id, condition_id, token_id, direction,
                 entry_price, exit_price, cost_usdc, shares, status, fee_rate, fees_paid,
                 opened_at, closed_at, order_id)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'closed', ?, ?,
                    '2026-07-03 00:00:00', '2026-07-03 12:00:00', 'order-1')
            """,
            (
                leg_id,
                position_id,
                condition_id,
                token_id,
                direction,
                entry_price,
                exit_price,
                cost_usdc,
                shares,
                fee_rate,
                fees_paid,
            ),
        )
    ).close()


# ---------------------------------------------------------------------------
# Position.is_leg_profitable
# ---------------------------------------------------------------------------


class TestIsLegProfitable:
    """Position.is_leg_profitable delegates to PositionLeg.net_pnl > 0 (fee-aware)."""

    def test_yes_leg_profitable_when_price_rose(self) -> None:
        leg = PositionLeg(
            id=1,
            position_id=1,
            condition_id="c",
            token_id="tok",
            direction="YES",
            entry_price=0.50,
            current_price=0.60,
            cost_usdc=1.0,
            shares=2.0,
            opened_at="2026-07-03 12:00:00",
        )
        p = Position(id=1, run_id="r1", opened_at="2026-07-03 12:00:00", legs=[leg])
        assert p.is_leg_profitable(leg) is True

    def test_no_leg_profitable_when_its_own_price_rose(self) -> None:
        """A NO leg is profitable when its own price *rises*, same direction as YES.

        ``entry_price``/``current_price`` are always the traded token's
        own price, so "worth more now" is the profitable direction
        regardless of side (see the 2026-07-09 P&L sign fix).
        """
        leg = PositionLeg(
            id=1,
            position_id=1,
            condition_id="c",
            token_id="tok",
            direction="NO",
            entry_price=0.50,
            current_price=0.60,
            cost_usdc=1.0,
            shares=2.0,
            opened_at="2026-07-03 12:00:00",
        )
        p = Position(id=1, run_id="r1", opened_at="2026-07-03 12:00:00", legs=[leg])
        assert p.is_leg_profitable(leg) is True

    def test_no_leg_not_profitable_when_price_falls(self) -> None:
        """A falling NO price is a *loss* (the old, inverted assumption), not profit."""
        leg = PositionLeg(
            id=1,
            position_id=1,
            condition_id="c",
            token_id="tok",
            direction="NO",
            entry_price=0.50,
            current_price=0.40,
            cost_usdc=1.0,
            shares=2.0,
            opened_at="2026-07-03 12:00:00",
        )
        p = Position(id=1, run_id="r1", opened_at="2026-07-03 12:00:00", legs=[leg])
        assert p.is_leg_profitable(leg) is False

    def test_no_current_price_never_profitable(self) -> None:
        leg = PositionLeg(
            id=1,
            position_id=1,
            condition_id="c",
            token_id="tok",
            direction="YES",
            entry_price=0.50,
            current_price=None,
            cost_usdc=1.0,
            shares=2.0,
            opened_at="2026-07-03 12:00:00",
        )
        p = Position(id=1, run_id="r1", opened_at="2026-07-03 12:00:00", legs=[leg])
        assert p.is_leg_profitable(leg) is False

    def test_breakeven_is_not_profitable(self) -> None:
        """current == entry (zero gross P&L) does not count as profitable."""
        leg = PositionLeg(
            id=1,
            position_id=1,
            condition_id="c",
            token_id="tok",
            direction="YES",
            entry_price=0.50,
            current_price=0.50,
            cost_usdc=1.0,
            shares=2.0,
            opened_at="2026-07-03 12:00:00",
        )
        p = Position(id=1, run_id="r1", opened_at="2026-07-03 12:00:00", legs=[leg])
        assert p.is_leg_profitable(leg) is False

    def test_open_leg_not_profitable_if_projected_close_fee_flips_net_negative(self) -> None:
        """A small positive gross move can still be a net loss once the pending
        close-order taker fee (not yet paid — the leg is still open) is
        counted; ``is_leg_profitable`` must reflect that, not just the
        gross price move.
        """
        leg = PositionLeg(
            id=1,
            position_id=1,
            condition_id="c",
            token_id="tok",
            direction="YES",
            entry_price=0.50,
            current_price=0.52,
            cost_usdc=100.0,
            shares=200.0,
            fee_rate=0.5,
            fees_paid=1.0,  # entry fee already paid
            opened_at="2026-07-03 12:00:00",
        )
        # gross = 100*(0.52/0.50 - 1) = 4.0; projected close fee =
        # 200*0.5*0.52*0.48 = 24.96 -> net = 4.0 - 1.0 - 24.96 < 0.
        assert leg.net_pnl == pytest.approx(-21.96, abs=0.001)
        p = Position(id=1, run_id="r1", opened_at="2026-07-03 12:00:00", legs=[leg])
        assert p.is_leg_profitable(leg) is False

    def test_closed_leg_uses_actual_fees_only_no_double_counted_close_fee(self) -> None:
        """A closed leg's ``fees_paid`` already includes the real close fee, so
        no projected fee should be subtracted a second time."""
        leg = PositionLeg(
            id=1,
            position_id=1,
            condition_id="c",
            token_id="tok",
            direction="YES",
            entry_price=0.50,
            exit_price=0.60,
            cost_usdc=1.0,
            shares=2.0,
            fee_rate=0.05,
            fees_paid=0.02,
            status="closed",
            opened_at="2026-07-03 12:00:00",
        )
        # gross = 1.0*(0.60/0.50 - 1) = 0.2; net = 0.2 - 0.02 (no extra
        # close-fee subtraction — it's already inside fees_paid).
        assert leg.net_pnl == pytest.approx(0.18, abs=0.001)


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


class TestStatisticsView:
    """StatisticsView sign convention and additive checks."""

    def test_realized_pnl_sums_profit_and_loss(self) -> None:
        v = StatisticsView(
            pnl=0.0,
            unrealized_pnl=0.0,
            realized_profit=10.0,
            realized_loss=-3.0,
            open_count=0,
            closed_count=2,
        )
        assert v.realized_pnl == pytest.approx(7.0)

    def test_realized_pnl_zero_when_empty(self) -> None:
        v = StatisticsView(
            pnl=0.0,
            unrealized_pnl=0.0,
            realized_profit=0.0,
            realized_loss=0.0,
            open_count=0,
            closed_count=0,
        )
        assert v.realized_pnl == 0.0

    def test_frozen(self) -> None:
        """Pydantic model is frozen; mutation is rejected."""
        from pydantic import ValidationError

        v = StatisticsView(
            pnl=0.0,
            unrealized_pnl=0.0,
            realized_profit=0.0,
            realized_loss=0.0,
            open_count=0,
            closed_count=0,
        )
        with pytest.raises(ValidationError):
            v.pnl = 1.0  # type: ignore[misc]


# ---------------------------------------------------------------------------
# Service-level "not found" / "no write" paths
# ---------------------------------------------------------------------------


class TestServiceNotFoundPaths:
    """Early-return paths: no DB row means no CLOB call, no DB write."""

    async def test_close_unknown_position_returns_failure(self, mock_clob: MagicMock) -> None:
        """A non-existent position id returns a failure result (not an exception)."""
        service = OperatorService(clob=mock_clob)
        result = await service.close_position_manual(9999)
        assert result.success is False
        assert "not found" in (result.error_message or "").lower()
        # CLOB must NOT be called when the position doesn't exist.
        assert mock_clob.place_market_order.call_count == 0

    async def test_list_open_on_empty_db_returns_empty(
        self, mock_clob: MagicMock, monkeypatch: pytest.MonkeyPatch, tmp_path: Any
    ) -> None:
        temp_db = str(tmp_path / "empty.db")
        # Bootstrap an empty schema and point the service at it; without
        # the monkey-patch the service would hit the test environment's
        # default DB and see rows from other tests.
        seed = await async_connection.get_async_connection(temp_db)
        await seed.close()

        from weather_forecast.db import async_connection as ac

        monkeypatch.setattr(
            ac,
            "get_async_connection",
            _make_patched_get_async_connection(temp_db, ac),
        )
        service = OperatorService(clob=mock_clob)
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
        service = OperatorService(clob=mock_clob)

        result = await service.close_position_manual(1)
        assert result.success is True
        assert result.status == "dry_run"
        assert result.exit_price == 0.50

        verify = await async_connection.get_async_connection(temp_db)
        try:
            pos_rows = await (
                await verify.execute("SELECT status FROM positions WHERE id = 1")
            ).fetchall()
            assert pos_rows[0]["status"] == "closed"
            leg_rows = await (
                await verify.execute("SELECT exit_price FROM position_legs WHERE position_id = 1")
            ).fetchall()
            assert leg_rows[0]["exit_price"] == 0.50
        finally:
            await verify.close()

        call = mock_clob.place_market_order.call_args
        # Service calls place_market_order as (token_id, amount, side, *, price=...)
        assert call.args[0] == "tok1"
        assert call.args[1] == 1.0  # amount = leg.size (shares)
        assert call.args[2] == "SELL"  # close = sell held shares
        assert call.kwargs["price"] == 0.50

    async def test_order_failure_leaves_position_open(
        self,
        mock_clob: MagicMock,
        monkeypatch: pytest.MonkeyPatch,
        temp_db: str,
    ) -> None:
        """If the CLOB order fails, the position stays open."""
        mock_clob.place_market_order.return_value = OrderResult(
            order_id="ord-123",
            status="failed",
            filled_amount=0.0,
            price=0.50,
            cost_usdc=1.0,
            shares=2.0,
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
        service = OperatorService(clob=mock_clob)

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
        service = OperatorService(clob=mock_clob)

        result = await service.close_position_manual(3)
        assert result.success is True
        call = mock_clob.place_market_order.call_args
        # (token_id, amount, side, *, price=...) — price should be the cached 0.65.
        assert call.args[1] == 1.0  # amount = leg.size
        assert call.kwargs["price"] == 0.65

    async def test_close_all_continues_on_failure(
        self,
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
            token_id="tok11",
            exit_price=0.50,
        )
        await _seed_open_position(
            seed,
            position_id=12,
            token_id="tok12",
            exit_price=0.50,
        )
        await seed.close()

        from weather_forecast.db import async_connection as ac

        monkeypatch.setattr(
            ac,
            "get_async_connection",
            _make_patched_get_async_connection(temp_db, ac),
        )

        def _side_effect(token_id: str, amount: float, side: str, **kwargs: Any) -> OrderResult:
            # place_market_order is called as (token_id, amount, side, *, price=...)
            if token_id == "tok11":
                raise ConnectionError("CLOB temporary failure")
            return OrderResult(
                order_id="",
                status="dry_run",
                filled_amount=0.0,
                price=kwargs.get("price", 0.50),
                size=amount,
            )

        mock_clob.place_market_order.side_effect = _side_effect

        service = OperatorService(clob=mock_clob)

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

    async def test_close_profitable_filters_by_net_pnl(
        self,
        mock_clob: MagicMock,
        monkeypatch: pytest.MonkeyPatch,
        temp_db: str,
    ) -> None:
        """close_profitable only closes positions with a positive net P&L."""
        seed = await async_connection.get_async_connection(temp_db)
        # position 20: YES, current 0.80 (price rose) -> profitable
        await _seed_open_position(
            seed,
            position_id=20,
            current_price=0.80,
            entry_price=0.50,
        )
        # position 21: YES, current 0.40 (price fell) -> not profitable
        await _seed_open_position(
            seed,
            position_id=21,
            token_id="tok21",
            current_price=0.40,
            entry_price=0.50,
        )
        # position 22: NO, current 0.65 (its own price rose -> profitable,
        # same direction-agnostic rule as YES; see 2026-07-09 P&L sign fix)
        await _seed_open_position(
            seed,
            position_id=22,
            token_id="tok22",
            direction="NO",
            current_price=0.65,
            entry_price=0.50,
        )
        await seed.close()

        from weather_forecast.db import async_connection as ac

        monkeypatch.setattr(
            ac,
            "get_async_connection",
            _make_patched_get_async_connection(temp_db, ac),
        )
        service = OperatorService(clob=mock_clob)

        batch = await service.close_profitable_positions()
        # Only 20 and 22 have positive net P&L; 21 (price fell) is skipped.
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


# ---------------------------------------------------------------------------
# compute_statistics
# ---------------------------------------------------------------------------


async def _seed_closed_position(
    conn: Any,
    *,
    position_id: int,
    leg_id: int | None = None,
    run_id: str | None = None,
    condition_id: str = "c1",
    token_id: str = "tok1",
    direction: str = "YES",
    entry_price: float,
    exit_price: float,
    cost_usdc: float = 1.0,
    shares: float = 1.0,
    fee_rate: float | None = None,
    fees_paid: float = 0.0,
) -> None:
    """Seed a closed position + closed leg (T-059 / T-060a).

    T-060a: no ``runs`` table to seed; ``run_id`` is a free-form string.
    """
    if leg_id is None:
        leg_id = position_id
    if run_id is None:
        run_id = f"r{position_id}"
    await (
        await conn.execute(
            """
            INSERT INTO positions
                (id, run_id, status, opened_at, closed_at, target_delta, stop_loss_delta)
            VALUES (?, ?, 'closed',
                    '2026-07-01 12:00:00', '2026-07-02 12:00:00',
                    0.20, 0.20)
            """,
            (position_id, run_id),
        )
    ).close()
    await (
        await conn.execute(
            """
            INSERT INTO position_legs
                (id, position_id, condition_id, token_id, direction,
                 entry_price, exit_price, cost_usdc, shares, status, fee_rate, fees_paid,
                 opened_at, closed_at, order_id)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'closed', ?, ?,
                    '2026-07-01 12:00:00', '2026-07-02 12:00:00', 'order-1')
            """,
            (
                leg_id,
                position_id,
                condition_id,
                token_id,
                direction,
                entry_price,
                exit_price,
                cost_usdc,
                shares,
                fee_rate,
                fees_paid,
            ),
        )
    ).close()


class TestComputeStatistics:
    """OperatorService.compute_statistics aggregates P&L across open + closed positions."""

    async def test_empty_db_returns_zero_view(
        self, mock_clob: MagicMock, monkeypatch: pytest.MonkeyPatch, tmp_path: Any
    ) -> None:
        temp_db = str(tmp_path / "empty.db")
        # Bootstrap an empty schema (no seeded rows) and point the
        # service at it; without the monkey-patch the service would
        # hit the test environment's default DB and see rows from
        # other tests.
        seed = await async_connection.get_async_connection(temp_db)
        await seed.close()

        from weather_forecast.db import async_connection as ac

        monkeypatch.setattr(
            ac,
            "get_async_connection",
            _make_patched_get_async_connection(temp_db, ac),
        )
        service = OperatorService(clob=mock_clob)
        view = await service.compute_statistics()
        assert view.pnl == 0.0
        assert view.unrealized_pnl == 0.0
        assert view.realized_profit == 0.0
        assert view.realized_loss == 0.0
        assert view.fees_paid == 0.0
        assert view.open_count == 0
        assert view.closed_count == 0

    async def test_open_buy_in_profit_adds_to_unrealized(
        self, mock_clob: MagicMock, monkeypatch: pytest.MonkeyPatch, tmp_path: Any
    ) -> None:
        temp_db = str(tmp_path / "stats.db")
        seed = await async_connection.get_async_connection(temp_db)
        # YES cost 2.0, entry 0.50, current 0.70 -> profit = 2.0 * (0.70/0.50 - 1) = 0.80
        await _seed_open_position(
            seed, position_id=1, current_price=0.70, entry_price=0.50, cost_usdc=2.0
        )
        await seed.close()

        from weather_forecast.db import async_connection as ac

        monkeypatch.setattr(
            ac,
            "get_async_connection",
            _make_patched_get_async_connection(temp_db, ac),
        )
        service = OperatorService(clob=mock_clob)
        view = await service.compute_statistics()
        assert view.unrealized_pnl == pytest.approx(0.80)
        assert view.pnl == pytest.approx(0.80)
        assert view.open_count == 1
        assert view.closed_count == 0

    async def test_open_sell_in_profit_adds_to_unrealized(
        self, mock_clob: MagicMock, monkeypatch: pytest.MonkeyPatch, tmp_path: Any
    ) -> None:
        temp_db = str(tmp_path / "stats.db")
        seed = await async_connection.get_async_connection(temp_db)
        # NO cost 1.0, entry 0.50, current 0.70 -> profit = 1.0 * (0.70/0.50 - 1) = 0.40.
        # A NO leg's own price *rising* is the profitable direction, same as
        # YES — entry_price/current_price are always the traded (NO) token's
        # own price (see the 2026-07-09 P&L sign fix).
        await _seed_open_position(
            seed,
            position_id=2,
            token_id="tok2",
            direction="NO",
            current_price=0.70,
            entry_price=0.50,
        )
        await seed.close()

        from weather_forecast.db import async_connection as ac

        monkeypatch.setattr(
            ac,
            "get_async_connection",
            _make_patched_get_async_connection(temp_db, ac),
        )
        service = OperatorService(clob=mock_clob)
        view = await service.compute_statistics()
        assert view.unrealized_pnl == pytest.approx(0.40)
        assert view.pnl == pytest.approx(0.40)

    async def test_open_position_without_current_price_excluded(
        self, mock_clob: MagicMock, monkeypatch: pytest.MonkeyPatch, tmp_path: Any
    ) -> None:
        """A position with exit_price=NULL doesn't contribute to unrealized P&L."""
        temp_db = str(tmp_path / "stats.db")
        seed = await async_connection.get_async_connection(temp_db)
        await _seed_open_position(seed, position_id=3, current_price=None, entry_price=0.50)
        await seed.close()

        from weather_forecast.db import async_connection as ac

        monkeypatch.setattr(
            ac,
            "get_async_connection",
            _make_patched_get_async_connection(temp_db, ac),
        )
        service = OperatorService(clob=mock_clob)
        view = await service.compute_statistics()
        assert view.unrealized_pnl == 0.0
        assert view.open_count == 1  # still counted

    async def test_closed_buy_profit_goes_to_realized_profit(
        self, mock_clob: MagicMock, monkeypatch: pytest.MonkeyPatch, tmp_path: Any
    ) -> None:
        temp_db = str(tmp_path / "stats.db")
        seed = await async_connection.get_async_connection(temp_db)
        # BUY cost 2.0, entry 0.50, exit 0.80 -> profit = 2.0 * (0.80/0.50 - 1) = 1.20
        await _seed_closed_position(
            seed,
            position_id=10,
            run_id="r10",
            direction="YES",
            entry_price=0.50,
            exit_price=0.80,
            cost_usdc=2.0,
        )
        await seed.close()

        from weather_forecast.db import async_connection as ac

        monkeypatch.setattr(
            ac,
            "get_async_connection",
            _make_patched_get_async_connection(temp_db, ac),
        )
        service = OperatorService(clob=mock_clob)
        view = await service.compute_statistics()
        assert view.realized_profit == pytest.approx(1.20)
        assert view.realized_loss == 0.0
        assert view.pnl == pytest.approx(1.20)
        assert view.closed_count == 1

    async def test_closed_buy_loss_goes_to_realized_loss_negative(
        self, mock_clob: MagicMock, monkeypatch: pytest.MonkeyPatch, tmp_path: Any
    ) -> None:
        temp_db = str(tmp_path / "stats.db")
        seed = await async_connection.get_async_connection(temp_db)
        # BUY cost 2.0, entry 0.50, exit 0.30 -> loss = 2.0 * (0.30/0.50 - 1) = -0.80
        await _seed_closed_position(
            seed,
            position_id=11,
            run_id="r11",
            direction="YES",
            entry_price=0.50,
            exit_price=0.30,
            cost_usdc=2.0,
        )
        await seed.close()

        from weather_forecast.db import async_connection as ac

        monkeypatch.setattr(
            ac,
            "get_async_connection",
            _make_patched_get_async_connection(temp_db, ac),
        )
        service = OperatorService(clob=mock_clob)
        view = await service.compute_statistics()
        assert view.realized_profit == 0.0
        assert view.realized_loss == pytest.approx(-0.80)
        assert view.pnl == pytest.approx(-0.80)

    async def test_closed_no_leg_profit_uses_same_formula_as_yes(
        self, mock_clob: MagicMock, monkeypatch: pytest.MonkeyPatch, tmp_path: Any
    ) -> None:
        temp_db = str(tmp_path / "stats.db")
        seed = await async_connection.get_async_connection(temp_db)
        # NO cost 1.0, entry 0.50, exit 0.80 -> profit = 1.0 * (0.80/0.50 - 1) = 0.60.
        # Same formula as YES — a NO leg's own price rising is the
        # profitable direction (2026-07-09 P&L sign fix); the leg used to
        # be scored with an "inverse" formula that treated a *falling*
        # price as the profit-taking direction.
        await _seed_closed_position(
            seed,
            position_id=12,
            run_id="r12",
            direction="NO",
            entry_price=0.50,
            exit_price=0.80,
            cost_usdc=1.0,
            shares=2.0,
        )
        await seed.close()

        from weather_forecast.db import async_connection as ac

        monkeypatch.setattr(
            ac,
            "get_async_connection",
            _make_patched_get_async_connection(temp_db, ac),
        )
        service = OperatorService(clob=mock_clob)
        view = await service.compute_statistics()
        assert view.realized_profit == pytest.approx(0.60)
        assert view.realized_loss == 0.0

    async def test_pnl_equals_sum_of_components(
        self, mock_clob: MagicMock, monkeypatch: pytest.MonkeyPatch, tmp_path: Any
    ) -> None:
        """The headline PnL is unrealized + realized_profit + realized_loss."""
        temp_db = str(tmp_path / "stats.db")
        seed = await async_connection.get_async_connection(temp_db)
        # One open winner, one closed winner, one closed loser.
        await _seed_open_position(seed, position_id=1, current_price=0.80, entry_price=0.50)
        await _seed_closed_position(
            seed,
            position_id=2,
            run_id="r2",
            direction="YES",
            entry_price=0.50,
            exit_price=0.70,
            cost_usdc=2.0,
        )
        await _seed_closed_position(
            seed,
            position_id=3,
            run_id="r3",
            direction="YES",
            entry_price=0.50,
            exit_price=0.40,
            cost_usdc=1.0,
            shares=2.0,
        )
        await seed.close()

        from weather_forecast.db import async_connection as ac

        monkeypatch.setattr(
            ac,
            "get_async_connection",
            _make_patched_get_async_connection(temp_db, ac),
        )
        service = OperatorService(clob=mock_clob)
        view = await service.compute_statistics()
        # unrealized = 1.0 * (0.80/0.50 - 1) = 0.60
        # realized_profit = 2.0 * (0.70/0.50 - 1) = 0.80
        # realized_loss = 1.0 * (0.40/0.50 - 1) = -0.20
        assert view.unrealized_pnl == pytest.approx(0.60)
        assert view.realized_profit == pytest.approx(0.80)
        assert view.realized_loss == pytest.approx(-0.20)
        assert view.pnl == pytest.approx(1.20)
        assert view.pnl == pytest.approx(
            view.unrealized_pnl + view.realized_profit + view.realized_loss
        )

    async def test_realized_pnl_property_sums_profit_and_loss(
        self, mock_clob: MagicMock, monkeypatch: pytest.MonkeyPatch, tmp_path: Any
    ) -> None:
        temp_db = str(tmp_path / "stats.db")
        seed = await async_connection.get_async_connection(temp_db)
        await _seed_closed_position(
            seed,
            position_id=1,
            run_id="r1",
            direction="YES",
            entry_price=0.50,
            exit_price=0.70,
            cost_usdc=1.0,
            shares=2.0,
        )
        await _seed_closed_position(
            seed,
            position_id=2,
            run_id="r2",
            direction="YES",
            entry_price=0.50,
            exit_price=0.30,
            cost_usdc=1.0,
            shares=2.0,
        )
        await seed.close()

        from weather_forecast.db import async_connection as ac

        monkeypatch.setattr(
            ac,
            "get_async_connection",
            _make_patched_get_async_connection(temp_db, ac),
        )
        service = OperatorService(clob=mock_clob)
        view = await service.compute_statistics()
        assert view.realized_pnl == pytest.approx(0.0)
        assert view.realized_pnl == pytest.approx(view.realized_profit + view.realized_loss)


# ---------------------------------------------------------------------------
# compute_statistics with fees
# ---------------------------------------------------------------------------


class TestComputeStatisticsFees:
    """Fees are stored on the position row and subtracted from per-position PnL."""

    async def test_open_position_fees_subtract_from_unrealized(
        self, mock_clob: MagicMock, monkeypatch: pytest.MonkeyPatch, tmp_path: Any
    ) -> None:
        """An open position's unrealized P&L is fee-aware via :attr:`PositionLeg.net_pnl`.

        Subtracts fees already paid *and* the projected close-order fee
        (the leg is still open, so that fee hasn't hit ``fees_paid`` yet).
        """
        temp_db = str(tmp_path / "stats.db")
        seed = await async_connection.get_async_connection(temp_db)
        # unrealized (gross) = 2.0 * (0.60/0.50 - 1) = 0.40
        # open fee (paid) = 2 * 0.05 * 0.5 * 0.5 = 0.025
        # projected close fee = 1 * 0.05 * 0.60 * 0.40 = 0.012  (shares default 1.0)
        # unrealized (net) = 0.40 - 0.025 - 0.012 = 0.363
        await _seed_open_position(
            seed,
            position_id=1,
            current_price=0.60,
            entry_price=0.50,
            cost_usdc=2.0,
            fee_rate=0.05,
            fees_paid=0.025,
        )
        await seed.close()

        from weather_forecast.db import async_connection as ac

        monkeypatch.setattr(
            ac,
            "get_async_connection",
            _make_patched_get_async_connection(temp_db, ac),
        )
        service = OperatorService(clob=mock_clob)
        view = await service.compute_statistics()
        assert view.unrealized_pnl == pytest.approx(0.363)
        assert view.fees_paid == pytest.approx(0.025)
        assert view.pnl == pytest.approx(0.363)

    async def test_closed_position_fees_are_cumulative(
        self, mock_clob: MagicMock, monkeypatch: pytest.MonkeyPatch, tmp_path: Any
    ) -> None:
        """A closed position's ``fees_paid`` is the cumulative open-leg + close-leg."""
        temp_db = str(tmp_path / "stats.db")
        seed = await async_connection.get_async_connection(temp_db)
        # realized (gross) = 1.0 * (0.80/0.50 - 1) = 0.60
        # total fee = 0.0125 + 0.008 = 0.0205
        # realized (net) = 0.60 - 0.0205 = 0.5795
        await _seed_closed_position(
            seed,
            position_id=1,
            run_id="r1",
            direction="YES",
            entry_price=0.50,
            exit_price=0.80,
            cost_usdc=1.0,
            shares=2.0,
            fee_rate=0.05,
            fees_paid=0.0205,
        )
        await seed.close()

        from weather_forecast.db import async_connection as ac

        monkeypatch.setattr(
            ac,
            "get_async_connection",
            _make_patched_get_async_connection(temp_db, ac),
        )
        service = OperatorService(clob=mock_clob)
        view = await service.compute_statistics()
        assert view.fees_paid == pytest.approx(0.0205)
        assert view.realized_profit == pytest.approx(0.5795)
        assert view.pnl == pytest.approx(0.5795)

    async def test_pre_fee_trading_contributes_zero_to_fees_paid(
        self, mock_clob: MagicMock, monkeypatch: pytest.MonkeyPatch, tmp_path: Any
    ) -> None:
        """A position with no fee data (default ``fees_paid=0``) is treated as gross."""
        temp_db = str(tmp_path / "stats.db")
        seed = await async_connection.get_async_connection(temp_db)
        await _seed_closed_position(
            seed,
            position_id=1,
            run_id="r1",
            direction="YES",
            entry_price=0.50,
            exit_price=0.70,
            cost_usdc=1.0,
            shares=2.0,
            # fee_rate / fees_paid default to None / 0
        )
        await seed.close()

        from weather_forecast.db import async_connection as ac

        monkeypatch.setattr(
            ac,
            "get_async_connection",
            _make_patched_get_async_connection(temp_db, ac),
        )
        service = OperatorService(clob=mock_clob)
        view = await service.compute_statistics()
        assert view.fees_paid == 0.0
        # PnL is gross (no fees recorded pre-fee-tracking)
        assert view.realized_profit == pytest.approx(0.40)

    async def test_additive_check_with_fees(
        self, mock_clob: MagicMock, monkeypatch: pytest.MonkeyPatch, tmp_path: Any
    ) -> None:
        """``pnl`` = sum of per-position net P&L components (already net of fees)."""
        temp_db = str(tmp_path / "stats.db")
        seed = await async_connection.get_async_connection(temp_db)
        # Open: BUY 0.50 -> 0.80, cost 1.0, fees_paid 0.0125
        # gross 0.60; projected close fee 2*0.05*0.80*0.20 = 0.016 -> net 0.5715
        await _seed_open_position(
            seed,
            position_id=1,
            current_price=0.80,
            entry_price=0.50,
            cost_usdc=1.0,
            shares=2.0,
            fee_rate=0.05,
            fees_paid=0.0125,
        )
        # Closed winner: BUY 0.50 -> 0.70, cost 2.0, total fees 0.046 -> net 0.80-0.046 = 0.754
        await _seed_closed_position(
            seed,
            position_id=2,
            run_id="r2",
            direction="YES",
            entry_price=0.50,
            exit_price=0.70,
            cost_usdc=2.0,
            fee_rate=0.05,
            fees_paid=0.046,  # 0.025 open + 0.021 close
        )
        # Closed loser: BUY 0.50 -> 0.30, cost 1.0, total fees 0.023 -> net -0.40-0.023 = -0.423
        await _seed_closed_position(
            seed,
            position_id=3,
            run_id="r3",
            direction="YES",
            entry_price=0.50,
            exit_price=0.30,
            cost_usdc=1.0,
            shares=2.0,
            fee_rate=0.05,
            fees_paid=0.023,  # 0.0125 open + 0.0105 close
        )
        await seed.close()

        from weather_forecast.db import async_connection as ac

        monkeypatch.setattr(
            ac,
            "get_async_connection",
            _make_patched_get_async_connection(temp_db, ac),
        )
        service = OperatorService(clob=mock_clob)
        view = await service.compute_statistics()
        # Per-position P&L (fee-aware via PositionLeg.net_pnl)
        assert view.unrealized_pnl == pytest.approx(0.5715)
        assert view.realized_profit == pytest.approx(0.754)
        assert view.realized_loss == pytest.approx(-0.423)
        # Total fees across the three positions
        assert view.fees_paid == pytest.approx(0.0125 + 0.046 + 0.023)
        # PnL is the sum of the (already net) components — no
        # double-counting of fees.
        assert view.pnl == pytest.approx(
            view.unrealized_pnl + view.realized_profit + view.realized_loss
        )

    async def test_zero_fees_paid_field_default(self, mock_clob: MagicMock) -> None:
        """An empty DB returns ``fees_paid=0.0`` (the field default)."""
        service = OperatorService(clob=mock_clob)
        view = await service.compute_statistics()
        assert view.fees_paid == 0.0


# ---------------------------------------------------------------------------
# Regression: write paths must COMMIT (PostgreSQL autocommit=False)
# ---------------------------------------------------------------------------


class _CommitTrackingConn:
    """A fake async connection that records ``commit`` / ``close`` calls.

    Mirrors the production postgres connection shape closely enough for
    the operator write paths: ``execute`` returns a cursor-like object,
    ``commit`` is a separate explicit step, and ``close`` does NOT
    implicitly commit. The operator service must call ``commit``
    explicitly or every write is lost on the postgres path.
    """

    def __init__(self) -> None:
        self.executes: list[tuple[str, Any]] = []
        self.commits: int = 0
        self.closes: int = 0

    async def execute(self, sql: str, params: Any = None) -> Any:
        self.executes.append((sql, params))
        return _FakeCursor([])

    async def commit(self) -> None:
        self.commits += 1

    async def close(self) -> None:
        self.closes += 1


class _FakeCursor:
    """Minimal cursor stub for the commit-tracking tests."""

    def __init__(self, rows: list[dict[str, Any]] | None = None) -> None:
        self._rows = list(rows or [])

    async def fetchall(self) -> list[dict[str, Any]]:
        return list(self._rows)

    async def fetchone(self) -> dict[str, Any] | None:
        return self._rows[0] if self._rows else None


class TestWritePathsCommit:
    """Regression: operator write paths must call ``commit`` before ``close``.

    The PostgreSQL backend ships with ``autocommit=False`` and
    ``conn.close()`` does not commit. The operator service's manual
    close path previously did ``UPDATE`` + ``close`` with no
    ``commit`` in between, so on the live DB every position close
    was rolled back and the operator UI showed stale open positions
    after a manual close.
    """

    async def test_fetch_and_update_current_price_writes_to_redis(
        self, mock_clob: MagicMock
    ) -> None:
        """``_fetch_and_update_current_price`` must publish the midpoint to Redis.

        Replaces the legacy DB-write regression: the live
        midpoint now lives in Redis, not the ``position_legs``
        row. The DB is touched only at open (entry price) and
        close (exit price). The in-memory leg is also patched
        so the caller sees the fresh value without re-reading.
        """
        import fakeredis.aioredis

        from weather_forecast.services.pnl_cache import PnlCache

        fake_redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
        pnl_cache = PnlCache(fake_redis, ttl_seconds=60)
        service = OperatorService(clob=mock_clob, pnl_cache=pnl_cache)
        leg = PositionLeg(
            id=1,
            position_id=1,
            condition_id="c1",
            token_id="tok1",
            direction="YES",
            entry_price=0.50,
            current_price=None,
            exit_price=None,
            cost_usdc=1.0,
            shares=2.0,
            fee_rate=0.05,
            fees_paid=0.0,
            order_id="ord",
            status="open",
            opened_at="2026-07-04T00:00:00",
        )

        result = await service._fetch_and_update_current_price(leg)

        assert result == 0.50  # mock_clob default midpoint
        # The midpoint was published to Redis
        cached = await pnl_cache.read(leg.id)
        assert cached == pytest.approx(0.50)
        # The in-memory leg was patched so the caller sees the fresh value
        assert leg.current_price == pytest.approx(0.50)
        await fake_redis.aclose()

    async def test_close_leg_commits(self, mock_clob: MagicMock) -> None:
        """``_close_leg`` must commit the close write and clear the Redis PnL key.

        Uses a commit-tracking fake connection that mirrors the
        production postgres shape (``close`` does NOT commit). Without
        the explicit ``commit`` call, the UPDATE is rolled back on
        close and the leg stays "open" in the DB.

        ``_close_leg`` makes two writes: ``_fetch_and_update_current_price``
        (publishes midpoint to Redis — no DB commit) and ``close_leg``
        (UPDATE status='closed', exit_price, fees in the DB). Only
        the ``close_leg`` DB write must commit on the postgres path.
        The PnL Redis key is cleared on close so the next refresh
        doesn't show stale data.
        """
        import fakeredis.aioredis

        from weather_forecast.services.pnl_cache import PnlCache

        fake_redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
        pnl_cache = PnlCache(fake_redis, ttl_seconds=60)
        await pnl_cache.write(1, 0.55)  # pre-existing cached price
        service = OperatorService(clob=mock_clob, pnl_cache=pnl_cache)
        leg = PositionLeg(
            id=1,
            position_id=1,
            condition_id="c1",
            token_id="tok1",
            direction="YES",
            entry_price=0.50,
            current_price=0.50,
            exit_price=None,
            cost_usdc=1.0,
            shares=2.0,
            fee_rate=0.05,
            fees_paid=0.0,
            order_id="ord",
            status="open",
            opened_at="2026-07-04T00:00:00",
        )
        fake = _CommitTrackingConn()

        async def fake_get_conn(*_args: Any, **_kwargs: Any) -> _CommitTrackingConn:
            return fake

        from weather_forecast.db import async_connection as ac

        with patch.object(ac, "get_async_connection", fake_get_conn):
            result = await service._close_leg(leg)

        assert result.success is True
        # Exactly one DB commit: the close_leg UPDATE. The midpoint
        # update went to Redis (no DB write).
        assert fake.commits == 1, (
            "expected one commit (close_leg UPDATE) on the postgres path; "
            "without it the position close is rolled back"
        )
        assert fake.closes == 1, "expected one close after the commit"
        # The close UPDATE was issued and sets status='closed'
        assert any("status = 'closed'" in sql for sql, _ in fake.executes), (
            "close_leg must set status='closed'"
        )
        # The Redis PnL key was cleared
        assert await pnl_cache.read(1) is None
        await fake_redis.aclose()


# ===========================================================================
# Enricher integration
# ===========================================================================


class TestEnricherIntegration:
    """When a :class:`PositionEnricher` is injected, the operator service
    uses live Redis PnL prices for every read.

    The enricher is the read-side overlay on top of the DB: the
    DB has the entry price (and ``exit_price`` once the leg is
    closed), Redis has the live midpoint written by the price
    monitor on every WS tick. The service enriches the DB-only
    position with the Redis value before computing PnL.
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
    def service_with_enricher(self, mock_clob: MagicMock, pnl_cache: Any) -> OperatorService:
        from weather_forecast.services.position_enricher import PositionEnricher

        return OperatorService(
            clob=mock_clob,
            pnl_cache=pnl_cache,
            enricher=PositionEnricher(pnl_cache=pnl_cache),
        )

    async def test_list_open_positions_enriched(
        self,
        service_with_enricher: OperatorService,
        mock_clob: MagicMock,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Any,
    ) -> None:
        """``list_open_positions`` patches ``current_price`` from Redis."""
        from weather_forecast.db import async_connection as ac

        temp_db = str(tmp_path / "enricher_list.db")
        seed = await async_connection.get_async_connection(temp_db)
        try:
            await _seed_open_position(
                seed, position_id=1, current_price=0.50, entry_price=0.50, cost_usdc=2.0
            )
        finally:
            await seed.close()
        monkeypatch.setattr(
            ac,
            "get_async_connection",
            _make_patched_get_async_connection(temp_db, ac),
        )

        # Pre-populate the PnL cache with a live price.
        # The leg seeded above has id=1 (default in _seed_open_position).
        await service_with_enricher._pnl_cache.write(1, 0.75)

        positions = await service_with_enricher.list_open_positions()
        assert len(positions) == 1
        assert positions[0].legs[0].current_price == pytest.approx(0.75)

    async def test_compute_statistics_uses_enriched_prices(
        self,
        service_with_enricher: OperatorService,
        mock_clob: MagicMock,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Any,
    ) -> None:
        """``compute_statistics`` reflects the live Redis PnL, not the DB entry price.

        Position: YES leg, entry 0.50, cost 2.0, current DB 0.50.
        Without enrichment, PnL = 2.0 * (0.50/0.50 - 1) = 0.
        With Redis at 0.75, PnL = 2.0 * (0.75/0.50 - 1) = 1.0.
        """
        from weather_forecast.db import async_connection as ac

        temp_db = str(tmp_path / "enricher_stats.db")
        seed = await async_connection.get_async_connection(temp_db)
        try:
            await _seed_open_position(
                seed, position_id=1, current_price=0.50, entry_price=0.50, cost_usdc=2.0
            )
        finally:
            await seed.close()
        monkeypatch.setattr(
            ac,
            "get_async_connection",
            _make_patched_get_async_connection(temp_db, ac),
        )

        # No Redis write → compute_statistics uses the DB value (PnL = 0).
        view_db_only = await service_with_enricher.compute_statistics()
        assert view_db_only.unrealized_pnl == 0.0

        # Add a Redis write → compute_statistics uses the live value (PnL = 1.0).
        await service_with_enricher._pnl_cache.write(1, 0.75)
        view_enriched = await service_with_enricher.compute_statistics()
        assert view_enriched.unrealized_pnl == pytest.approx(1.0)

    async def test_get_position_enriched(
        self,
        service_with_enricher: OperatorService,
        mock_clob: MagicMock,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Any,
    ) -> None:
        """``get_position`` patches ``current_price`` from Redis."""
        from weather_forecast.db import async_connection as ac

        temp_db = str(tmp_path / "enricher_get.db")
        seed = await async_connection.get_async_connection(temp_db)
        try:
            await _seed_open_position(
                seed, position_id=1, current_price=0.50, entry_price=0.50, cost_usdc=2.0
            )
        finally:
            await seed.close()
        monkeypatch.setattr(
            ac,
            "get_async_connection",
            _make_patched_get_async_connection(temp_db, ac),
        )

        await service_with_enricher._pnl_cache.write(1, 0.65)
        pos = await service_with_enricher.get_position(1)
        assert pos is not None
        assert pos.legs[0].current_price == pytest.approx(0.65)
