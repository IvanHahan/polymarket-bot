"""Unit tests for the async query layer.

Runs against the in-memory async sqlite backend. Cross-driver behaviour
on the postgres path is verified end-to-end by the T-036 compose smoke
test; per the dual-dialect policy in ``migrations/README.md`` and the
T-029 audit, the SQL is kept identical in shape and the translation
helper is shared, so testing one driver is sufficient for the
placeholder-translation contract.
"""

from __future__ import annotations

import os
from typing import Any

import pytest

# Fail-fast validation must be skipped before importing the project
# modules (which read settings / cities on import).
os.environ["_WEATHER_BOT_SKIP_IMPORT_VALIDATION"] = "1"

from weather_forecast.db import async_connection, queries_async
from weather_forecast.db.sqlite_async_backend import AsyncSqliteConnection

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
async def conn() -> Any:
    """Yield a fresh in-memory async sqlite connection per test.

    The migration is applied by ``connect()``; tests insert their own
    rows.
    """
    c = await async_connection.get_async_connection(":memory:")
    assert isinstance(c, AsyncSqliteConnection)
    try:
        yield c
    finally:
        await c.close()


async def _insert_run(conn: Any, run_id: str) -> None:
    await (
        await conn.execute(
            "INSERT INTO runs (id, status) VALUES (?, ?)",
            (run_id, "completed"),
        )
    ).close()


async def _insert_trade(
    conn: Any,
    trade_id: str,
    run_id: str,
    condition_id: str,
    token_id: str,
    side: str = "BUY",
    price: float = 0.50,
    size: float = 1.0,
    fee_rate: float | None = None,
) -> None:
    await (
        await conn.execute(
            """
            INSERT INTO trades
                (id, run_id, condition_id, token_id, side, price, size, status,
                 fee_rate)
            VALUES (?, ?, ?, ?, ?, ?, ?, 'filled', ?)
            """,
            (
                trade_id,
                run_id,
                condition_id,
                token_id,
                side,
                price,
                size,
                fee_rate,
            ),
        )
    ).close()


async def _insert_position(
    conn: Any,
    position_id: int,
    trade_id: str,
    condition_id: str,
    token_id: str,
    entry_price: float = 0.50,
    current_price: float | None = None,
    size: float = 1.0,
    fee_rate: float | None = None,
    fees_paid: float = 0.0,
) -> None:
    if current_price is None:
        await (
            await conn.execute(
                """
                INSERT INTO positions
                    (id, trade_id, condition_id, token_id, entry_price, size, status,
                     fee_rate, fees_paid)
                VALUES (?, ?, ?, ?, ?, ?, 'open', ?, ?)
                """,
                (
                    position_id,
                    trade_id,
                    condition_id,
                    token_id,
                    entry_price,
                    size,
                    fee_rate,
                    fees_paid,
                ),
            )
        ).close()
    else:
        await (
            await conn.execute(
                """
                INSERT INTO positions
                    (id, trade_id, condition_id, token_id, entry_price, current_price, size, status,
                     fee_rate, fees_paid)
                VALUES (?, ?, ?, ?, ?, ?, ?, 'open', ?, ?)
                """,
                (
                    position_id,
                    trade_id,
                    condition_id,
                    token_id,
                    entry_price,
                    current_price,
                    size,
                    fee_rate,
                    fees_paid,
                ),
            )
        ).close()


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


class TestGetOpenPositionsWithMetadata:
    """get_open_positions_with_metadata joins positions + trades + markets."""

    async def test_empty(self, conn: Any) -> None:
        """No positions -> empty list."""
        rows = await queries_async.get_open_positions_with_metadata(conn)
        assert rows == []

    async def test_single_position(self, conn: Any) -> None:
        """A single open position round-trips with its side + market."""
        await _insert_run(conn, "r1")
        await _insert_trade(conn, "t1", "r1", "c1", "tok1", side="BUY")
        await _insert_position(conn, 1, "t1", "c1", "tok1")
        # Markets is left-joined; the question is None when not cached.
        rows = await queries_async.get_open_positions_with_metadata(conn)
        assert len(rows) == 1
        row = rows[0]
        assert row["id"] == 1
        assert row["trade_id"] == "t1"
        assert row["trade_side"] == "BUY"
        assert row["market_question"] is None

    async def test_excludes_closed_positions(self, conn: Any) -> None:
        """A position with status='closed' is not returned."""
        await _insert_run(conn, "r1")
        await _insert_trade(conn, "t1", "r1", "c1", "tok1")
        await _insert_position(conn, 1, "t1", "c1", "tok1")
        # Close it.
        await (
            await conn.execute(
                "UPDATE positions SET status='closed', closed_at=CURRENT_TIMESTAMP WHERE id=?",
                (1,),
            )
        ).close()
        rows = await queries_async.get_open_positions_with_metadata(conn)
        assert rows == []

    async def test_market_question_joined(self, conn: Any) -> None:
        """A cached market question is surfaced in the join result."""
        await _insert_run(conn, "r1")
        await _insert_trade(conn, "t1", "r1", "c1", "tok1")
        await _insert_position(conn, 1, "t1", "c1", "tok1")
        await (
            await conn.execute(
                """
                INSERT INTO markets (condition_id, question, city, bucket_temp, token_ids_json)
                VALUES (?, ?, ?, ?, ?)
                """,
                ("c1", "Will the temperature in London be 22C?", "London", 22.0, "[]"),
            )
        ).close()

        rows = await queries_async.get_open_positions_with_metadata(conn)
        assert rows[0]["market_question"] == "Will the temperature in London be 22C?"

    async def test_sell_side_position(self, conn: Any) -> None:
        """A position opened by a SELL-side trade surfaces side='SELL'."""
        await _insert_run(conn, "r1")
        await _insert_trade(conn, "t1", "r1", "c1", "tok1", side="SELL")
        await _insert_position(conn, 1, "t1", "c1", "tok1")
        rows = await queries_async.get_open_positions_with_metadata(conn)
        assert rows[0]["trade_side"] == "SELL"


class TestGetClosedPositionsWithMetadata:
    """get_closed_positions_with_metadata mirrors the open variant for status='closed'."""

    async def _insert_closed(
        self,
        conn: Any,
        position_id: int,
        trade_id: str,
        run_id: str,
        condition_id: str,
        token_id: str,
        side: str,
        entry_price: float,
        current_price: float | None,
        size: float,
    ) -> None:
        await (
            await conn.execute(
                """
                INSERT INTO positions
                    (id, trade_id, condition_id, token_id, entry_price,
                     current_price, size, status, opened_at, closed_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, 'closed', '2026-07-01 12:00:00', '2026-07-02 12:00:00')
                """,
                (
                    position_id,
                    trade_id,
                    condition_id,
                    token_id,
                    entry_price,
                    current_price,
                    size,
                ),
            )
        ).close()

    async def test_empty(self, conn: Any) -> None:
        """No positions at all -> empty list."""
        assert await queries_async.get_closed_positions_with_metadata(conn) == []

    async def test_excludes_open_positions(self, conn: Any) -> None:
        """An open position is not returned by the closed query."""
        await _insert_run(conn, "r1")
        await _insert_trade(conn, "t1", "r1", "c1", "tok1")
        await _insert_position(conn, 1, "t1", "c1", "tok1", current_price=0.50)
        assert await queries_async.get_closed_positions_with_metadata(conn) == []

    async def test_returns_closed_position_with_exit_price(self, conn: Any) -> None:
        """A closed position surfaces with the recorded current_price as exit price."""
        await _insert_run(conn, "r1")
        await _insert_trade(conn, "t1", "r1", "c1", "tok1", side="BUY")
        await self._insert_closed(
            conn,
            position_id=1,
            trade_id="t1",
            run_id="r1",
            condition_id="c1",
            token_id="tok1",
            side="BUY",
            entry_price=0.50,
            current_price=0.75,
            size=2.0,
        )
        rows = await queries_async.get_closed_positions_with_metadata(conn)
        assert len(rows) == 1
        row = rows[0]
        assert row["id"] == 1
        assert row["trade_side"] == "BUY"
        assert row["current_price"] == pytest.approx(0.75)
        assert row["closed_at"] is not None
        assert row["market_question"] is None  # left join; no market cached

    async def test_sell_side_position(self, conn: Any) -> None:
        """A SELL-side closed position surfaces with side='SELL'."""
        await _insert_run(conn, "r1")
        await _insert_trade(conn, "t1", "r1", "c1", "tok1", side="SELL")
        await self._insert_closed(
            conn,
            position_id=1,
            trade_id="t1",
            run_id="r1",
            condition_id="c1",
            token_id="tok1",
            side="SELL",
            entry_price=0.50,
            current_price=0.30,
            size=1.0,
        )
        rows = await queries_async.get_closed_positions_with_metadata(conn)
        assert rows[0]["trade_side"] == "SELL"


class TestGetTradeSide:
    """get_trade_side is a single-row lookup by trade_id."""

    async def test_returns_side(self, conn: Any) -> None:
        await _insert_run(conn, "r1")
        await _insert_trade(conn, "t1", "r1", "c1", "tok1", side="SELL")
        assert await queries_async.get_trade_side(conn, "t1") == "SELL"

    async def test_missing_returns_none(self, conn: Any) -> None:
        """A trade that doesn't exist returns None (not an error)."""
        assert await queries_async.get_trade_side(conn, "missing") is None


class TestGetMarketQuestion:
    """get_market_question is a single-row lookup by condition_id."""

    async def test_returns_question(self, conn: Any) -> None:
        await (
            await conn.execute(
                """
                INSERT INTO markets (condition_id, question, city, bucket_temp, token_ids_json)
                VALUES (?, ?, ?, ?, ?)
                """,
                ("c1", "Q?", "London", 22.0, "[]"),
            )
        ).close()
        assert await queries_async.get_market_question(conn, "c1") == "Q?"

    async def test_missing_returns_none(self, conn: Any) -> None:
        assert await queries_async.get_market_question(conn, "missing") is None


class TestUpdatePositionCurrentPrice:
    """update_position_current_price caches the latest CLOB midpoint."""

    async def test_updates_row(self, conn: Any) -> None:
        await _insert_run(conn, "r1")
        await _insert_trade(conn, "t1", "r1", "c1", "tok1")
        await _insert_position(conn, 1, "t1", "c1", "tok1", current_price=0.40)
        await queries_async.update_position_current_price(conn, 1, 0.55)
        cursor = await conn.execute("SELECT current_price FROM positions WHERE id = 1")
        row = await cursor.fetchone()
        assert row["current_price"] == pytest.approx(0.55)


class TestClosePositionAsync:
    """close_position_async mirrors the sync version."""

    async def test_marks_closed_with_price(self, conn: Any) -> None:
        await _insert_run(conn, "r1")
        await _insert_trade(conn, "t1", "r1", "c1", "tok1")
        await _insert_position(conn, 1, "t1", "c1", "tok1")
        await queries_async.close_position_async(conn, 1, current_price=0.75)
        cursor = await conn.execute("SELECT status, current_price FROM positions WHERE id = 1")
        row = await cursor.fetchone()
        assert row["status"] == "closed"
        assert row["current_price"] == pytest.approx(0.75)

    async def test_marks_closed_without_price(self, conn: Any) -> None:
        await _insert_run(conn, "r1")
        await _insert_trade(conn, "t1", "r1", "c1", "tok1")
        await _insert_position(conn, 1, "t1", "c1", "tok1")
        await queries_async.close_position_async(conn, 1)
        cursor = await conn.execute("SELECT status, current_price FROM positions WHERE id = 1")
        row = await cursor.fetchone()
        assert row["status"] == "closed"
        assert row["current_price"] is None

    async def test_idempotent_on_already_closed(self, conn: Any) -> None:
        """Closing an already-closed position is a no-op (no error)."""
        await _insert_run(conn, "r1")
        await _insert_trade(conn, "t1", "r1", "c1", "tok1")
        await _insert_position(conn, 1, "t1", "c1", "tok1")
        await queries_async.close_position_async(conn, 1, current_price=0.75)
        # Second call should not raise.
        await queries_async.close_position_async(conn, 1, current_price=0.80)
        cursor = await conn.execute("SELECT status FROM positions WHERE id = 1")
        row = await cursor.fetchone()
        assert row["status"] == "closed"


# ---------------------------------------------------------------------------
# Fee columns (trades.fee_rate, trades.fee_amount)
# ---------------------------------------------------------------------------


class TestPositionFeeColumns:
    """Fee data is round-tripped via the position row (open + close legs)."""

    async def test_open_position_surfaces_fee_columns(self, conn: Any) -> None:
        """``get_open_positions_with_metadata`` exposes ``fee_rate`` and ``fees_paid``."""
        await _insert_run(conn, "r1")
        await _insert_trade(
            conn,
            "t1",
            "r1",
            "c1",
            "tok1",
            side="BUY",
            price=0.50,
            size=100.0,
            fee_rate=0.05,
        )
        await _insert_position(
            conn,
            1,
            "t1",
            "c1",
            "tok1",
            entry_price=0.50,
            size=100.0,
            fee_rate=0.05,
            fees_paid=1.25,  # 100 * 0.05 * 0.5 * 0.5
        )
        rows = await queries_async.get_open_positions_with_metadata(conn)
        assert len(rows) == 1
        assert rows[0]["fee_rate"] == pytest.approx(0.05)
        assert rows[0]["fees_paid"] == pytest.approx(1.25)

    async def test_closed_position_surfaces_fee_columns(self, conn: Any) -> None:
        """``get_closed_positions_with_metadata`` also exposes the fee columns."""
        await _insert_run(conn, "r1")
        await _insert_trade(
            conn,
            "t1",
            "r1",
            "c1",
            "tok1",
            side="BUY",
            fee_rate=0.05,
        )
        await _insert_position(
            conn,
            1,
            "t1",
            "c1",
            "tok1",
            entry_price=0.50,
            current_price=0.60,
            size=1.0,
            fee_rate=0.05,
            fees_paid=0.0205,  # 0.0125 open + 0.008 close
        )
        await queries_async.close_position_async(conn, 1, current_price=0.60)
        rows = await queries_async.get_closed_positions_with_metadata(conn)
        assert len(rows) == 1
        assert rows[0]["fee_rate"] == pytest.approx(0.05)
        assert rows[0]["fees_paid"] == pytest.approx(0.0205)

    async def test_pre_fee_tracking_position_has_null_fee_rate_zero_fees(self, conn: Any) -> None:
        """A position with no fee data has NULL ``fee_rate`` and 0.0 ``fees_paid``."""
        await _insert_run(conn, "r1")
        await _insert_trade(conn, "t1", "r1", "c1", "tok1")  # no fee_rate
        await _insert_position(conn, 1, "t1", "c1", "tok1")  # fees default
        rows = await queries_async.get_open_positions_with_metadata(conn)
        assert len(rows) == 1
        assert rows[0]["fee_rate"] is None
        assert rows[0]["fees_paid"] == 0.0

    async def test_close_position_adds_additional_fees(self, conn: Any) -> None:
        """``close_position_async`` with ``additional_fees`` increments ``fees_paid``."""
        await _insert_run(conn, "r1")
        await _insert_trade(conn, "t1", "r1", "c1", "tok1", fee_rate=0.05)
        await _insert_position(conn, 1, "t1", "c1", "tok1", fee_rate=0.05, fees_paid=0.0125)
        await queries_async.close_position_async(conn, 1, current_price=0.60, additional_fees=0.008)
        cursor = await conn.execute("SELECT fees_paid, status FROM positions WHERE id = 1")
        row = await cursor.fetchone()
        assert row["fees_paid"] == pytest.approx(0.0205)
        assert row["status"] == "closed"


# ---------------------------------------------------------------------------
# psycopg dispatch path (mocked; live postgres is verified by T-036)
# ---------------------------------------------------------------------------


class TestExecuteAsyncDispatch:
    """``_execute_async`` dispatches by connection type and applies the
    translation helper for psycopg. The sqlite path is exercised by
    every other test in this file; here we cover the psycopg branch
    via a mock that emulates the ``AsyncConnection`` interface.
    """

    async def test_psycopg_branch_translates_qmark_to_pyformat(self) -> None:
        """A psycopg-flavored conn receives ``%s`` in place of ``?``."""
        from unittest.mock import AsyncMock

        from weather_forecast.db import queries_async as qa

        class _FakePgConn:
            pass

        fake_conn = _FakePgConn()
        # Mock the conn.execute to record the SQL it received.
        fake_conn.execute = AsyncMock(return_value=AsyncMock())

        await qa._execute_async(
            fake_conn,
            "SELECT * FROM runs WHERE id = ?",
            ("r1",),
        )
        # The SQL passed to psycopg.execute must be translated.
        call = fake_conn.execute.call_args
        assert call.args[0] == "SELECT * FROM runs WHERE id = %s"

    async def test_psycopg_branch_escapes_literal_percent(self) -> None:
        """A literal ``%`` in SQL is escaped to ``%%`` for psycopg (T-036 lesson)."""
        from unittest.mock import AsyncMock

        from weather_forecast.db import queries_async as qa

        class _FakePgConn:
            pass

        fake_conn = _FakePgConn()
        fake_conn.execute = AsyncMock(return_value=AsyncMock())

        await qa._execute_async(
            fake_conn,
            "SELECT * FROM trades WHERE status LIKE 'failed%'",
            (),
        )
        call = fake_conn.execute.call_args
        # Literal ``%`` doubled; ``?`` translated to ``%s`` (none here).
        assert call.args[0] == "SELECT * FROM trades WHERE status LIKE 'failed%%'"

    async def test_psycopg_branch_no_params_skips_percent_escape(self) -> None:
        """Without params, literal ``%`` is left alone (psycopg optimization)."""
        from unittest.mock import AsyncMock

        from weather_forecast.db import queries_async as qa

        class _FakePgConn:
            pass

        fake_conn = _FakePgConn()
        fake_conn.execute = AsyncMock(return_value=AsyncMock())

        await qa._execute_async(
            fake_conn,
            "SELECT * FROM trades WHERE status LIKE 'failed%'",
            None,
        )
        call = fake_conn.execute.call_args
        # Literal ``%`` NOT doubled; ``?`` translated (none here).
        assert call.args[0] == "SELECT * FROM trades WHERE status LIKE 'failed%'"

    async def test_psycopg_branch_dict_row_extraction(self) -> None:
        """get_trade_side uses dict access on a psycopg dict_row cursor."""
        from unittest.mock import AsyncMock

        from weather_forecast.db import queries_async as qa

        class _FakePgConn:
            pass

        # A psycopg dict_row returns a real dict, so ``row.get("side")``
        # is taken via the dict branch in get_trade_side.
        fake_cursor = AsyncMock()
        fake_cursor.fetchone = AsyncMock(return_value={"side": "SELL"})
        fake_conn = _FakePgConn()
        fake_conn.execute = AsyncMock(return_value=fake_cursor)

        result = await qa.get_trade_side(fake_conn, "t1")
        assert result == "SELL"

    async def test_psycopg_branch_dict_row_for_question(self) -> None:
        """get_market_question uses dict access on a psycopg dict_row cursor."""
        from unittest.mock import AsyncMock

        from weather_forecast.db import queries_async as qa

        class _FakePgConn:
            pass

        fake_cursor = AsyncMock()
        fake_cursor.fetchone = AsyncMock(return_value={"question": "Q?"})
        fake_conn = _FakePgConn()
        fake_conn.execute = AsyncMock(return_value=fake_cursor)

        result = await qa.get_market_question(fake_conn, "c1")
        assert result == "Q?"
