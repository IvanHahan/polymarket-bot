"""Unit tests for the async database query layer (T-059 / T-060a).

All tests use an in-memory SQLite database via the async sqlite
backend. The production DB layer is the same code, just with psycopg
as the underlying driver; cross-driver behaviour is verified by the
T-036 compose smoke test.

Position CRUD is tested via :class:`PositionCrud` — results are
:class:`~weather_forecast.models.position.Position` model instances.
"""

from __future__ import annotations

from typing import Any

import pytest

from weather_forecast.db import async_connection, queries_async
from weather_forecast.db.position_crud import LegCreate, PositionCrud
from weather_forecast.db.sqlite_async_backend import AsyncSqliteConnection
from weather_forecast.models.position import CloseReason, Position


@pytest.fixture
async def conn() -> Any:
    """Fresh in-memory async sqlite connection per test."""
    c = await async_connection.get_async_connection(":memory:")
    assert isinstance(c, AsyncSqliteConnection)
    try:
        yield c
    finally:
        await c.close()


@pytest.fixture
async def crud(conn: Any) -> PositionCrud:
    """A :class:`PositionCrud` bound to the in-memory connection."""
    return PositionCrud(conn)


def _sample_leg(**overrides: Any) -> LegCreate:
    """Build a minimal :class:`LegCreate` with sensible defaults."""
    kwargs: dict[str, Any] = {
        "condition_id": "c1",
        "token_id": "tok1",
        "direction": "YES",
        "entry_price": 0.50,
        "cost_usdc": 1.0,
        "shares": 2.0,
    }
    kwargs.update(overrides)
    return LegCreate(**kwargs)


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
# PositionCrud.create
# ---------------------------------------------------------------------------


class TestCreate:
    async def test_minimal_position(self, crud: PositionCrud, conn: Any) -> None:
        pos = await crud.create(run_id="r1")
        assert isinstance(pos, Position)
        assert pos.run_id == "r1"
        assert pos.status == "open"
        assert pos.legs == []

        # Verify it actually persisted
        cur = await conn.execute("SELECT status, run_id FROM positions WHERE id = ?", (pos.id,))
        row = await cur.fetchone()
        assert row["status"] == "open"
        assert row["run_id"] == "r1"

    async def test_with_legs(self, crud: PositionCrud) -> None:
        leg = _sample_leg(
            condition_id="c1",
            token_id="tok1",
            direction="YES",
            entry_price=0.50,
            cost_usdc=100.0,
            shares=200.0,
            fee_rate=0.05,
            fees_paid=1.25,
            order_id="order-1",
        )
        pos = await crud.create(run_id="r1", legs=[leg])
        assert len(pos.legs) == 1
        assert pos.legs[0].condition_id == "c1"
        assert pos.legs[0].token_id == "tok1"
        assert pos.legs[0].fee_rate == 0.05
        assert pos.legs[0].fees_paid == 1.25
        assert pos.legs[0].order_id == "order-1"


# ---------------------------------------------------------------------------
# PositionCrud.get_open_positions
# ---------------------------------------------------------------------------


class TestGetOpenPositions:
    async def test_empty(self, crud: PositionCrud) -> None:
        assert await crud.get_open_positions() == []

    async def test_single_position(self, crud: PositionCrud) -> None:
        pos = await crud.create(run_id="r1", legs=[_sample_leg()])
        positions = await crud.get_open_positions()
        assert len(positions) == 1
        assert positions[0].id == pos.id
        assert len(positions[0].legs) == 1

    async def test_excludes_closed(self, crud: PositionCrud) -> None:
        await crud.create(run_id="open", legs=[_sample_leg()])
        assert len(await crud.get_open_positions()) == 1

        # Close the leg, then the position
        pos = (await crud.get_open_positions())[0]
        await crud.close_leg(pos.legs[0].id, exit_price=0.55)
        await crud.maybe_close(pos.id)

        assert await crud.get_open_positions() == []


# ---------------------------------------------------------------------------
# PositionCrud.get_closed_positions
# ---------------------------------------------------------------------------


class TestGetClosedPositions:
    async def test_empty(self, crud: PositionCrud) -> None:
        assert await crud.get_closed_positions() == []

    async def test_with_closed_position(self, crud: PositionCrud) -> None:
        pos = await crud.create(run_id="r1", legs=[_sample_leg()])
        await crud.close_leg(pos.legs[0].id, exit_price=0.55)
        await crud.maybe_close(pos.id)

        closed = await crud.get_closed_positions()
        assert len(closed) == 1
        assert closed[0].id == pos.id
        assert closed[0].status == "closed"

        # Open list should be empty
        assert await crud.get_open_positions() == []


# ---------------------------------------------------------------------------
# PositionCrud.count_open
# ---------------------------------------------------------------------------


class TestCountOpen:
    async def test_zero_in_empty_db(self, crud: PositionCrud) -> None:
        assert await crud.count_open() == 0

    async def test_counts_only_open(self, crud: PositionCrud) -> None:
        await crud.create(run_id="r1", legs=[_sample_leg()])
        assert await crud.count_open() == 1


# ---------------------------------------------------------------------------
# PositionCrud.get_by_id
# ---------------------------------------------------------------------------


class TestGetById:
    async def test_nonexistent(self, crud: PositionCrud) -> None:
        assert await crud.get_by_id(999) is None

    async def test_returns_position(self, crud: PositionCrud) -> None:
        pos = await crud.create(run_id="r1", legs=[_sample_leg()])
        loaded = await crud.get_by_id(pos.id)
        assert loaded is not None
        assert loaded.id == pos.id
        assert loaded.run_id == "r1"
        assert len(loaded.legs) == 1


# ---------------------------------------------------------------------------
# PositionCrud.get_leg_with_position
# ---------------------------------------------------------------------------


class TestGetLegWithPosition:
    async def test_nonexistent(self, crud: PositionCrud) -> None:
        assert await crud.get_leg_with_position(999) is None

    async def test_returns_leg_and_position(self, crud: PositionCrud) -> None:
        pos = await crud.create(run_id="r1", legs=[_sample_leg()])
        leg_obj, pos_obj = await crud.get_leg_with_position(pos.legs[0].id)
        assert leg_obj.id == pos.legs[0].id
        assert leg_obj.direction == "YES"
        assert pos_obj.id == pos.id


# ---------------------------------------------------------------------------
# PositionCrud.has_open_leg_for_token
# ---------------------------------------------------------------------------


class TestHasOpenLegForToken:
    async def test_no_legs(self, crud: PositionCrud) -> None:
        assert not await crud.has_open_leg_for_token("c1", "tok1")

    async def test_finds_open_leg(self, crud: PositionCrud) -> None:
        await crud.create(run_id="r1", legs=[_sample_leg(condition_id="c1", token_id="tok1")])
        assert await crud.has_open_leg_for_token("c1", "tok1")

    async def test_false_when_leg_closed(self, crud: PositionCrud) -> None:
        pos = await crud.create(run_id="r1", legs=[_sample_leg(condition_id="c1", token_id="tok1")])
        await crud.close_leg(pos.legs[0].id, exit_price=0.55)
        await crud.maybe_close(pos.id)
        assert not await crud.has_open_leg_for_token("c1", "tok1")


# ---------------------------------------------------------------------------
# PositionCrud.close_leg
# ---------------------------------------------------------------------------


class TestCloseLeg:
    async def test_marks_leg_closed(self, crud: PositionCrud, conn: Any) -> None:
        pos = await crud.create(run_id="r1", legs=[_sample_leg()])
        await crud.close_leg(pos.legs[0].id, exit_price=0.55)
        cur = await conn.execute(
            "SELECT status, exit_price FROM position_legs WHERE id = ?", (pos.legs[0].id,)
        )
        row = await cur.fetchone()
        assert row["status"] == "closed"
        assert row["exit_price"] == 0.55


# ---------------------------------------------------------------------------
# PositionCrud.maybe_close
# ---------------------------------------------------------------------------


class TestMaybeClose:
    async def test_stays_open_when_leg_open(self, crud: PositionCrud, conn: Any) -> None:
        pos = await crud.create(run_id="r1", legs=[_sample_leg()])
        await crud.maybe_close(pos.id)
        cur = await conn.execute("SELECT status FROM positions WHERE id = ?", (pos.id,))
        row = await cur.fetchone()
        assert row["status"] == "open"

    async def test_closes_when_all_legs_closed(self, crud: PositionCrud, conn: Any) -> None:
        pos = await crud.create(run_id="r1", legs=[_sample_leg()])
        await crud.close_leg(pos.legs[0].id, exit_price=0.55)
        await crud.maybe_close(pos.id)
        cur = await conn.execute("SELECT status FROM positions WHERE id = ?", (pos.id,))
        row = await cur.fetchone()
        assert row["status"] == "closed"

    async def test_records_close_reason(self, crud: PositionCrud, conn: Any) -> None:
        pos = await crud.create(run_id="r1", legs=[_sample_leg()])
        await crud.close_leg(pos.legs[0].id, exit_price=0.55)
        await crud.maybe_close(pos.id, reason=CloseReason.TAKE_PROFIT)
        cur = await conn.execute(
            "SELECT status, close_reason FROM positions WHERE id = ?",
            (pos.id,),
        )
        row = await cur.fetchone()
        assert row["status"] == "closed"
        assert row["close_reason"] == "take_profit"

    async def test_existing_reason_is_preserved(self, crud: PositionCrud, conn: Any) -> None:
        pos = await crud.create(run_id="r1", legs=[_sample_leg()])
        await crud.close_leg(pos.legs[0].id, exit_price=0.55)
        await crud.maybe_close(pos.id, reason=CloseReason.TAKE_PROFIT)
        await crud.maybe_close(pos.id, reason=CloseReason.MANUAL)
        cur = await conn.execute(
            "SELECT close_reason FROM positions WHERE id = ?",
            (pos.id,),
        )
        row = await cur.fetchone()
        assert row["close_reason"] == "take_profit"


# ---------------------------------------------------------------------------
# PositionCrud.update_leg_price
# ---------------------------------------------------------------------------


class TestUpdateLegPrice:
    async def test_updates_row(self, crud: PositionCrud, conn: Any) -> None:
        pos = await crud.create(run_id="r1", legs=[_sample_leg()])
        await crud.update_leg_price(pos.legs[0].id, 0.65)
        cur = await conn.execute(
            "SELECT current_price FROM position_legs WHERE id = ?", (pos.legs[0].id,)
        )
        row = await cur.fetchone()
        assert row["current_price"] == 0.65


# ---------------------------------------------------------------------------
# PositionCrud.mark_resolved_leg (T-061: PositionResolverService)
# ---------------------------------------------------------------------------


class TestMarkResolvedLeg:
    async def test_winning_leg_records_payout(self, crud: PositionCrud, conn: Any) -> None:
        pos = await crud.create(
            run_id="r1",
            legs=[_sample_leg(shares=10.0, cost_usdc=5.0)],
        )
        leg_id = pos.legs[0].id
        await crud.mark_resolved_leg(leg_id, "won", payout_usdc=10.0)
        cur = await conn.execute(
            "SELECT status, resolution_outcome, payout_usdc, closed_at, "
            "exit_price, current_price "
            "FROM position_legs WHERE id = ?",
            (leg_id,),
        )
        row = await cur.fetchone()
        assert row["status"] == "closed"
        assert row["resolution_outcome"] == "won"
        assert row["payout_usdc"] == 10.0
        assert row["closed_at"] is not None
        assert row["exit_price"] == 1.0
        assert row["current_price"] == 1.0

    async def test_losing_leg_records_zero_payout(self, crud: PositionCrud, conn: Any) -> None:
        pos = await crud.create(run_id="r1", legs=[_sample_leg()])
        await crud.mark_resolved_leg(pos.legs[0].id, "lost", payout_usdc=0.0)
        cur = await conn.execute(
            "SELECT status, resolution_outcome, payout_usdc, exit_price, current_price "
            "FROM position_legs WHERE id = ?",
            (pos.legs[0].id,),
        )
        row = await cur.fetchone()
        assert row["status"] == "closed"
        assert row["resolution_outcome"] == "lost"
        assert row["payout_usdc"] == 0.0
        assert row["exit_price"] == 0.0
        assert row["current_price"] == 0.0

    async def test_invalid_market_records_outcome(self, crud: PositionCrud, conn: Any) -> None:
        pos = await crud.create(run_id="r1", legs=[_sample_leg()])
        await crud.mark_resolved_leg(pos.legs[0].id, "invalid", payout_usdc=0.0)
        cur = await conn.execute(
            "SELECT resolution_outcome FROM position_legs WHERE id = ?",
            (pos.legs[0].id,),
        )
        row = await cur.fetchone()
        assert row["resolution_outcome"] == "invalid"

    async def test_unknown_leg_id_is_noop(self, crud: PositionCrud) -> None:
        # Should not raise; the UPDATE simply affects zero rows.
        await crud.mark_resolved_leg(999_999, "won", payout_usdc=1.0)

    async def test_does_not_touch_position_status(self, crud: PositionCrud, conn: Any) -> None:
        """The leg is closed, but the position aggregate is left to maybe_close."""
        pos = await crud.create(run_id="r1", legs=[_sample_leg()])
        await crud.mark_resolved_leg(pos.legs[0].id, "won", payout_usdc=2.0)
        cur = await conn.execute("SELECT status FROM positions WHERE id = ?", (pos.id,))
        row = await cur.fetchone()
        assert row["status"] == "open"

    async def test_maybe_close_after_resolve_closes_position(
        self, crud: PositionCrud, conn: Any
    ) -> None:
        pos = await crud.create(run_id="r1", legs=[_sample_leg()])
        await crud.mark_resolved_leg(pos.legs[0].id, "won", payout_usdc=2.0)
        await crud.maybe_close(pos.id)
        cur = await conn.execute("SELECT status FROM positions WHERE id = ?", (pos.id,))
        row = await cur.fetchone()
        assert row["status"] == "closed"


# ---------------------------------------------------------------------------
# PositionCrud.get_open_positions_by_condition (T-061)
# ---------------------------------------------------------------------------


class TestGetOpenPositionsByCondition:
    async def test_empty(self, crud: PositionCrud) -> None:
        assert await crud.get_open_positions_by_condition("c1") == []

    async def test_single_position_single_leg(self, crud: PositionCrud) -> None:
        pos = await crud.create(run_id="r1", legs=[_sample_leg(condition_id="c1", token_id="tok1")])
        result = await crud.get_open_positions_by_condition("c1")
        assert len(result) == 1
        assert result[0].id == pos.id
        assert result[0].legs[0].condition_id == "c1"

    async def test_excludes_other_markets(self, crud: PositionCrud) -> None:
        await crud.create(run_id="r1", legs=[_sample_leg(condition_id="c1", token_id="tok1")])
        await crud.create(run_id="r2", legs=[_sample_leg(condition_id="c2", token_id="tok2")])
        result = await crud.get_open_positions_by_condition("c1")
        assert len(result) == 1
        assert result[0].run_id == "r1"

    async def test_excludes_closed_positions(self, crud: PositionCrud) -> None:
        pos = await crud.create(run_id="r1", legs=[_sample_leg(condition_id="c1", token_id="tok1")])
        await crud.close_leg(pos.legs[0].id, exit_price=0.55)
        await crud.maybe_close(pos.id)
        assert await crud.get_open_positions_by_condition("c1") == []

    async def test_excludes_positions_whose_matching_leg_is_closed(
        self, crud: PositionCrud
    ) -> None:
        """A position with one leg on c1 and one leg on c2: if the c1 leg
        is closed (via CLOB SELL) but c2 is still open, the position is
        still open but no longer has an open leg on c1 → excluded."""
        pos = await crud.create(
            run_id="r1",
            legs=[
                _sample_leg(condition_id="c1", token_id="tok1"),
                _sample_leg(condition_id="c2", token_id="tok2"),
            ],
        )
        # Close only the c1 leg.
        c1_leg = next(leg for leg in pos.legs if leg.condition_id == "c1")
        await crud.close_leg(c1_leg.id, exit_price=0.55)
        # Position is still open (c2 leg is open).
        assert (await crud.get_open_positions_by_condition("c2"))[0].id == pos.id
        # But c1 has no open leg → empty.
        assert await crud.get_open_positions_by_condition("c1") == []

    async def test_multi_position_same_market(self, crud: PositionCrud) -> None:
        """Multiple positions on the same market all get returned."""
        p1 = await crud.create(run_id="r1", legs=[_sample_leg(condition_id="c1", token_id="tok1")])
        p2 = await crud.create(run_id="r2", legs=[_sample_leg(condition_id="c1", token_id="tok1")])
        result = await crud.get_open_positions_by_condition("c1")
        ids = {p.id for p in result}
        assert ids == {p1.id, p2.id}
