"""Unit tests for the database query layer.

All tests use an in-memory SQLite database to remain fast and isolated.
Foreign keys are enabled by ``get_connection`` so cascade behaviour is
verified as well.

T-059 / T-060a: only ``positions`` + ``position_legs`` + ``bias_factors``
remain. The ``runs``, ``forecasts``, and ``markets`` tables are gone
(T-060a), as are the deleted ``trades`` table (T-059) and the run /
forecast / market write functions. ``positions.run_id`` is now a free-form
correlation string (no FK), so the position tests no longer need to
seed a runs row.
"""

from __future__ import annotations

import sqlite3

import pytest

from weather_forecast.db import queries
from weather_forecast.db.connection import get_connection


@pytest.fixture
def conn() -> sqlite3.Connection:
    """Yield a fresh in-memory database connection."""
    connection = get_connection(":memory:")
    yield connection
    connection.close()


@pytest.fixture(autouse=True)
def patch_get_connection(monkeypatch: pytest.MonkeyPatch, conn: sqlite3.Connection) -> None:
    """Monkey-patch ``get_connection`` so every query uses *conn*."""
    monkeypatch.setattr(
        "weather_forecast.db.queries.get_connection",
        lambda _db=None: conn,
    )


@pytest.fixture
def sample_run_id() -> str:
    """Return a stable UUID for test runs."""
    return "run-1111-2222-3333-4444"


# ---------------------------------------------------------------------------
# Cross-driver placeholder translation
# ---------------------------------------------------------------------------


def test_execute_helper_uses_qmark_for_sqlite(
    monkeypatch: pytest.MonkeyPatch, conn: sqlite3.Connection
) -> None:
    """The internal _execute helper passes qmark placeholders unchanged on sqlite."""
    from weather_forecast.db.queries import _execute

    cur = _execute(conn, "SELECT 1 AS x WHERE ? = ?", (1, 1))
    assert cur.fetchone()["x"] == 1


# ---------------------------------------------------------------------------
# Positions and position legs (T-059)
# ---------------------------------------------------------------------------


def _insert_position_with_leg(
    conn: sqlite3.Connection,
    sample_run_id: str,
    *,
    entry_price: float = 0.32,
    cost_usdc: float = 2.5,
    current_price: float | None = None,
    fee_rate: float | None = None,
    fees_paid: float = 0.0,
    direction: str = "YES",
) -> tuple[int, int]:
    """Helper: insert a position + single leg.

    ``run_id`` is a free-form correlation string on the position row
    (no FK to a ``runs`` table since T-060a), so we pass it directly.
    """
    pos_id = queries.insert_position(
        {
            "run_id": sample_run_id,
            "status": "open",
            "target_delta": 0.20,
            "stop_loss_delta": 0.20,
        }
    )
    leg_id = queries.insert_position_leg(
        {
            "position_id": pos_id,
            "condition_id": "cond-123",
            "token_id": "token-abc",
            "direction": direction,
            "entry_price": entry_price,
            "current_price": current_price,
            "cost_usdc": cost_usdc,
            "shares": cost_usdc,
            "fee_rate": fee_rate,
            "fees_paid": fees_paid,
            "order_id": "order-1",
        }
    )
    return pos_id, leg_id


def test_insert_position_minimal(conn: sqlite3.Connection, sample_run_id: str) -> None:
    """A position can be inserted with just a run_id (no FK after T-060a)."""
    pos_id = queries.insert_position({"run_id": sample_run_id})
    row = conn.execute("SELECT * FROM positions WHERE id = ?", (pos_id,)).fetchone()
    assert row["status"] == "open"
    assert row["target_delta"] == 0.20
    assert row["stop_loss_delta"] == 0.20


def test_insert_position_leg_with_fees(conn: sqlite3.Connection, sample_run_id: str) -> None:
    """Insert a position leg with fee data; values round-trip."""
    pos_id, leg_id = _insert_position_with_leg(
        conn,
        sample_run_id,
        entry_price=0.50,
        cost_usdc=100.0,
        current_price=0.50,
        fee_rate=0.05,
        fees_paid=1.25,
    )
    row = conn.execute("SELECT * FROM position_legs WHERE id = ?", (leg_id,)).fetchone()
    assert row["entry_price"] == 0.50
    assert row["cost_usdc"] == 100.0
    assert row["fee_rate"] == 0.05
    assert row["fees_paid"] == 1.25
    assert row["order_id"] == "order-1"


def test_get_open_positions(conn: sqlite3.Connection, sample_run_id: str) -> None:
    pos_id, _ = _insert_position_with_leg(conn, sample_run_id)
    rows = queries.get_open_positions()
    assert len(rows) == 1
    assert rows[0]["id"] == pos_id
    assert rows[0]["status"] == "open"


def test_get_position_with_legs(conn: sqlite3.Connection, sample_run_id: str) -> None:
    pos_id, leg_id = _insert_position_with_leg(conn, sample_run_id)
    result = queries.get_position_with_legs(pos_id)
    assert result is not None
    assert result["position"]["id"] == pos_id
    assert len(result["legs"]) == 1
    assert result["legs"][0]["id"] == leg_id


def test_get_position_with_legs_not_found() -> None:
    assert queries.get_position_with_legs(99999) is None


def test_close_position_leg(conn: sqlite3.Connection, sample_run_id: str) -> None:
    """close_position_leg marks the leg closed and writes exit_price + fees."""
    pos_id, leg_id = _insert_position_with_leg(conn, sample_run_id)
    queries.close_position_leg(leg_id, exit_price=0.45, additional_fees=0.5)
    row = conn.execute("SELECT * FROM position_legs WHERE id = ?", (leg_id,)).fetchone()
    assert row["status"] == "closed"
    assert row["exit_price"] == 0.45
    assert row["fees_paid"] == 0.5
    assert row["closed_at"] is not None


def test_maybe_close_position_closes_when_all_legs_closed(
    conn: sqlite3.Connection, sample_run_id: str
) -> None:
    """maybe_close_position marks the position closed iff every leg is closed."""
    pos_id, leg_id = _insert_position_with_leg(conn, sample_run_id)
    queries.close_position_leg(leg_id, exit_price=0.45)
    queries.maybe_close_position(conn, pos_id)
    row = conn.execute("SELECT * FROM positions WHERE id = ?", (pos_id,)).fetchone()
    assert row["status"] == "closed"


def test_maybe_close_position_stays_open_when_a_leg_is_open(
    conn: sqlite3.Connection, sample_run_id: str
) -> None:
    """maybe_close_position leaves the position open if any leg is still open."""
    pos_id, leg_id = _insert_position_with_leg(conn, sample_run_id)
    queries.maybe_close_position(conn, pos_id)
    row = conn.execute("SELECT * FROM positions WHERE id = ?", (pos_id,)).fetchone()
    assert row["status"] == "open"


def test_get_open_position_for_market(conn: sqlite3.Connection, sample_run_id: str) -> None:
    """Idempotency check: returns the open leg row for a market+token pair."""
    pos_id, leg_id = _insert_position_with_leg(conn, sample_run_id)
    result = queries.get_open_position_for_market("cond-123", "token-abc")
    assert result is not None
    assert result["id"] == leg_id
    assert result["position_id"] == pos_id


def test_get_open_position_for_market_empty() -> None:
    """Returns None for a market+token pair that has no open leg."""
    assert queries.get_open_position_for_market("cond-no", "token-no") is None


# ---------------------------------------------------------------------------
# SQL injection defence
# ---------------------------------------------------------------------------


def test_parameterized_query_prevents_injection_in_position_legs(
    conn: sqlite3.Connection, sample_run_id: str
) -> None:
    """Malicious input in token_id is treated as a literal string."""
    pos_id = queries.insert_position({"run_id": sample_run_id})
    malicious_token = "token-1'; DROP TABLE position_legs; --"
    queries.insert_position_leg(
        {
            "position_id": pos_id,
            "condition_id": "cond-123",
            "token_id": malicious_token,
            "direction": "YES",
            "entry_price": 0.32,
            "cost_usdc": 2.5,
            "shares": 7.8,
        }
    )
    row = conn.execute(
        "SELECT * FROM position_legs WHERE token_id = ?", (malicious_token,)
    ).fetchone()
    assert row is not None
    assert row["token_id"] == malicious_token


def test_parameterized_query_prevents_injection_in_run_id(
    conn: sqlite3.Connection,
) -> None:
    """Malicious input in run_id is treated as a literal string on positions."""
    malicious_id = "run-1'; DROP TABLE positions; --"
    queries.insert_position({"run_id": malicious_id})
    row = conn.execute("SELECT * FROM positions WHERE run_id = ?", (malicious_id,)).fetchone()
    assert row is not None
    assert row["run_id"] == malicious_id
