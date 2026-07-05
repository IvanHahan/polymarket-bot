"""Unit tests for the async database query layer (T-059).

All tests use an in-memory SQLite database via the async sqlite
backend. The production DB layer is the same code, just with psycopg
as the underlying driver; cross-driver behaviour is verified by the
T-036 compose smoke test.

T-059: the trade concept is gone — orders are transient events in
memory. The persisted state is the position aggregate plus its
position_legs. Tests for the deleted ``trades`` table have been
removed; positions and legs are tested below.
"""

from __future__ import annotations

from typing import Any

import pytest

from weather_forecast.db import async_connection, queries_async
from weather_forecast.db.sqlite_async_backend import AsyncSqliteConnection


@pytest.fixture
async def conn() -> Any:
    """Fresh in-memory async sqlite connection per test.

    Each test gets its own connection so the schema is fresh; tests
    that need to seed + read in the same test should reuse ``conn``
    for both operations.
    """
    c = await async_connection.get_async_connection(":memory:")
    assert isinstance(c, AsyncSqliteConnection)
    try:
        yield c
    finally:
        await c.close()


async def _seed_run(conn: Any, run_id: str = "r1") -> None:
    """Helper: insert a run row."""
    await conn.execute("INSERT INTO runs (id, status) VALUES (?, 'completed')", (run_id,))


# ---------------------------------------------------------------------------
# _execute_async dispatch
# ---------------------------------------------------------------------------


class TestExecuteAsyncDispatch:
    async def test_psycopg_branch_dict_row_extraction(self) -> None:
        from unittest.mock import AsyncMock, MagicMock

        # Build a fake async connection that returns dict-shaped rows.
        captured_sql: list[str] = []

        class _FakeAsyncConn:
            async def execute(self, sql: str, params: Any = None) -> Any:  # noqa: ARG002
                captured_sql.append(sql)
                cur = MagicMock()
                cur.fetchone = AsyncMock(return_value={"id": 1, "name": "London"})
                return cur

        fake = _FakeAsyncConn()
        result = await queries_async._execute_async(fake, "SELECT * FROM t WHERE id = ?", (1,))
        row = await result.fetchone()
        assert row["id"] == 1
        assert "%s" in captured_sql[0]
        assert "?" not in captured_sql[0]


# ---------------------------------------------------------------------------
# Position + leg CRUD (async)
# ---------------------------------------------------------------------------


class TestInsertPositionAsync:
    async def test_minimal(self, conn: Any) -> None:
        await _seed_run(conn)
        pos_id = await queries_async.insert_position_async(conn, {"run_id": "r1"})
        assert isinstance(pos_id, int)
        cur = await conn.execute("SELECT status, run_id FROM positions WHERE id = ?", (pos_id,))
        row = await cur.fetchone()
        assert row["status"] == "open"
        assert row["run_id"] == "r1"


class TestInsertPositionLegAsync:
    async def test_with_fees(self, conn: Any) -> None:
        await _seed_run(conn)
        pos_id = await queries_async.insert_position_async(conn, {"run_id": "r1"})
        leg_id = await queries_async.insert_position_leg_async(
            conn,
            {
                "position_id": pos_id,
                "condition_id": "c1",
                "token_id": "tok1",
                "direction": "YES",
                "entry_price": 0.50,
                "current_price": 0.55,
                "size": 100.0,
                "fee_rate": 0.05,
                "fees_paid": 1.25,
                "order_id": "order-1",
            },
        )
        assert isinstance(leg_id, int)
        cur = await conn.execute(
            "SELECT fee_rate, fees_paid FROM position_legs WHERE id = ?", (leg_id,)
        )
        row = await cur.fetchone()
        assert row["fee_rate"] == 0.05
        assert row["fees_paid"] == 1.25


class TestGetOpenPositionsWithLegs:
    async def test_empty(self, conn: Any) -> None:
        rows = await queries_async.get_open_positions_with_legs(conn)
        assert rows == []

    async def test_single_position(self, conn: Any) -> None:
        await _seed_run(conn)
        pos_id = await queries_async.insert_position_async(conn, {"run_id": "r1"})
        await queries_async.insert_position_leg_async(
            conn,
            {
                "position_id": pos_id,
                "condition_id": "c1",
                "token_id": "tok1",
                "direction": "YES",
                "entry_price": 0.50,
                "current_price": 0.55,
                "size": 1.0,
                "order_id": "order-1",
            },
        )
        rows = await queries_async.get_open_positions_with_legs(conn)
        assert len(rows) == 1
        assert rows[0]["position"]["id"] == pos_id
        assert len(rows[0]["legs"]) == 1


class TestGetClosedPositionsWithLegs:
    async def test_empty(self, conn: Any) -> None:
        rows = await queries_async.get_closed_positions_with_legs(conn)
        assert rows == []

    async def test_with_closed_position(self, conn: Any) -> None:
        await _seed_run(conn)
        pos_id = await queries_async.insert_position_async(
            conn, {"run_id": "r1", "status": "closed"}
        )
        await queries_async.insert_position_leg_async(
            conn,
            {
                "position_id": pos_id,
                "condition_id": "c1",
                "token_id": "tok1",
                "direction": "YES",
                "entry_price": 0.50,
                "exit_price": 0.55,
                "size": 1.0,
                "status": "closed",
                "order_id": "order-1",
            },
        )
        rows = await queries_async.get_closed_positions_with_legs(conn)
        assert len(rows) == 1
        assert rows[0]["position"]["id"] == pos_id


class TestCountOpenPositionsAsync:
    async def test_zero_in_empty_db(self, conn: Any) -> None:
        assert await queries_async.count_open_positions_async(conn) == 0


class TestGetOpenPositionForMarketAsync:
    async def test_no_match(self, conn: Any) -> None:
        result = await queries_async.get_open_position_for_market_async(conn, "c1", "tok1")
        assert result is None


class TestCloseLegAsync:
    async def test_marks_leg_closed(self, conn: Any) -> None:
        await _seed_run(conn)
        pos_id = await queries_async.insert_position_async(conn, {"run_id": "r1"})
        leg_id = await queries_async.insert_position_leg_async(
            conn,
            {
                "position_id": pos_id,
                "condition_id": "c1",
                "token_id": "tok1",
                "direction": "YES",
                "entry_price": 0.50,
                "size": 1.0,
                "order_id": "order-1",
            },
        )
        await queries_async.close_leg_async(conn, leg_id, exit_price=0.55)
        cur = await conn.execute(
            "SELECT status, exit_price FROM position_legs WHERE id = ?", (leg_id,)
        )
        row = await cur.fetchone()
        assert row["status"] == "closed"
        assert row["exit_price"] == 0.55


class TestMaybeClosePositionAsync:
    async def test_stays_open_when_leg_open(self, conn: Any) -> None:
        await _seed_run(conn)
        pos_id = await queries_async.insert_position_async(conn, {"run_id": "r1"})
        await queries_async.insert_position_leg_async(
            conn,
            {
                "position_id": pos_id,
                "condition_id": "c1",
                "token_id": "tok1",
                "direction": "YES",
                "entry_price": 0.50,
                "size": 1.0,
                "order_id": "order-1",
            },
        )
        await queries_async.maybe_close_position_async(conn, pos_id)
        cur = await conn.execute("SELECT status FROM positions WHERE id = ?", (pos_id,))
        row = await cur.fetchone()
        assert row["status"] == "open"


class TestUpdateLegCurrentPrice:
    async def test_updates_row(self, conn: Any) -> None:
        await _seed_run(conn)
        pos_id = await queries_async.insert_position_async(conn, {"run_id": "r1"})
        leg_id = await queries_async.insert_position_leg_async(
            conn,
            {
                "position_id": pos_id,
                "condition_id": "c1",
                "token_id": "tok1",
                "direction": "YES",
                "entry_price": 0.50,
                "size": 1.0,
                "order_id": "order-1",
            },
        )
        await queries_async.update_leg_current_price(conn, leg_id, 0.65)
        cur = await conn.execute("SELECT current_price FROM position_legs WHERE id = ?", (leg_id,))
        row = await cur.fetchone()
        assert row["current_price"] == 0.65


class TestGetMarketQuestion:
    async def test_no_market_returns_none(self, conn: Any) -> None:
        result = await queries_async.get_market_question(conn, "no-such-condition")
        assert result is None
