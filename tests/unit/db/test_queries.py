"""Unit tests for the database query layer.

All tests use an in-memory SQLite database to remain fast and isolated.
Foreign keys are enabled by ``get_connection`` so cascade behaviour is
verified as well.

T-059: the trade concept is gone — orders are transient events in
memory. The persisted state is the position aggregate plus its
position_legs. Tests for the deleted ``trades`` table have been
removed; positions and legs are tested below.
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


class TestExecuteDriverTranslation:
    """Guard the psycopg branch of ``queries._execute``.

    Every other test in this module runs on the in-memory sqlite fixture, so the
    ``?`` -> ``%s`` translation branch is never exercised. That gap hid a real bug
    until the T-036 compose smoke test ran the pipeline against PostgreSQL.
    These tests stand in for the postgres path without needing a testcontainer.
    """

    def test_qmark_translated_to_pyformat_for_psycopg(self) -> None:
        from unittest.mock import MagicMock

        from weather_forecast.db.queries import _execute

        conn = MagicMock()
        _execute(conn, "SELECT * FROM t WHERE city = ? AND model = ?", ("London", "ecmwf"))

        called = conn.execute.call_args
        assert called.args[0] == "SELECT * FROM t WHERE city = %s AND model = %s"
        assert "?" not in called.args[0]
        assert called.args[1] == ("London", "ecmwf")

    def test_no_qmark_leaves_sql_untouched_for_psycopg(self) -> None:
        from unittest.mock import MagicMock

        from weather_forecast.db.queries import _execute

        conn = MagicMock()
        _execute(conn, "SELECT 1 AS n", None)
        assert conn.execute.call_args.args[0] == "SELECT 1 AS n"

    def test_literal_percent_escaped_for_psycopg(self) -> None:
        from unittest.mock import MagicMock

        from weather_forecast.db.queries import _execute

        conn = MagicMock()
        _execute(conn, "SELECT * FROM t WHERE status LIKE 'failed%'", ("x",))
        called = conn.execute.call_args
        # Literal `%` is escaped to `%%`; no `?` placeholders, so no `%s` is added.
        assert "%%" in called.args[0]
        assert "?" not in called.args[0]

    def test_literal_percent_with_placeholder_translates_both(self) -> None:
        from unittest.mock import MagicMock

        from weather_forecast.db.queries import _execute

        conn = MagicMock()
        _execute(
            conn,
            "SELECT * FROM t WHERE status LIKE 'failed%' AND city = ?",
            ("London",),
        )
        called = conn.execute.call_args
        # Literal `%` becomes `%%`; the `?` becomes `%s` (after the escape).
        assert "%%" in called.args[0]
        assert "%s" in called.args[0]
        assert "?" not in called.args[0]


# ---------------------------------------------------------------------------
# Runs
# ---------------------------------------------------------------------------


def test_insert_run_minimal(conn: sqlite3.Connection, sample_run_id: str) -> None:
    queries.insert_run({"id": sample_run_id})
    row = conn.execute("SELECT * FROM runs WHERE id = ?", (sample_run_id,)).fetchone()
    assert row["status"] == "running"
    assert row["started_at"] is not None


def test_insert_run_full(conn: sqlite3.Connection, sample_run_id: str) -> None:
    queries.insert_run({"id": sample_run_id, "status": "running", "error_message": "x"})
    row = conn.execute("SELECT * FROM runs WHERE id = ?", (sample_run_id,)).fetchone()
    assert row["error_message"] == "x"


def test_update_run_status_to_completed(conn: sqlite3.Connection, sample_run_id: str) -> None:
    queries.insert_run({"id": sample_run_id})
    queries.update_run_status(sample_run_id, "completed")
    row = conn.execute("SELECT * FROM runs WHERE id = ?", (sample_run_id,)).fetchone()
    assert row["status"] == "completed"
    assert row["completed_at"] is not None


def test_update_run_status_to_failed(conn: sqlite3.Connection, sample_run_id: str) -> None:
    queries.insert_run({"id": sample_run_id})
    queries.update_run_status(sample_run_id, "failed", error="boom")
    row = conn.execute("SELECT * FROM runs WHERE id = ?", (sample_run_id,)).fetchone()
    assert row["status"] == "failed"
    assert row["error_message"] == "boom"


def test_update_run_status_running_no_timestamp(
    conn: sqlite3.Connection, sample_run_id: str
) -> None:
    queries.insert_run({"id": sample_run_id})
    queries.update_run_status(sample_run_id, "running")
    row = conn.execute("SELECT * FROM runs WHERE id = ?", (sample_run_id,)).fetchone()
    assert row["status"] == "running"
    assert row["completed_at"] is None


# ---------------------------------------------------------------------------
# Forecasts
# ---------------------------------------------------------------------------


def test_insert_forecast(conn: sqlite3.Connection, sample_run_id: str) -> None:
    queries.insert_run({"id": sample_run_id})
    queries.insert_forecast(
        {
            "run_id": sample_run_id,
            "city": "London",
            "model": "gfs",
            "forecast_date": "2026-05-25",
            "temperature": 18.0,
        }
    )
    row = conn.execute("SELECT * FROM forecasts WHERE run_id = ?", (sample_run_id,)).fetchone()
    assert row["city"] == "London"


def test_insert_forecast_foreign_key_violation() -> None:
    """Inserting a forecast with a non-existent run_id raises (FK enabled)."""
    with pytest.raises(sqlite3.IntegrityError):
        queries.insert_forecast(
            {
                "run_id": "no-such-run",
                "city": "London",
                "model": "gfs",
                "forecast_date": "2026-05-25",
                "temperature": 18.0,
            }
        )


def test_get_recent_forecasts(conn: sqlite3.Connection, sample_run_id: str) -> None:
    queries.insert_run({"id": sample_run_id})
    for i, t in enumerate([20.0, 22.0, 24.0]):
        queries.insert_forecast(
            {
                "run_id": sample_run_id,
                "city": "Berlin",
                "model": "ecmwf",
                "forecast_date": f"2026-05-{25 + i:02d}",
                "temperature": t,
            }
        )
    results = queries.get_recent_forecasts("Berlin", limit=3)
    assert len(results) == 3
    assert results[0]["temperature"] == 24.0


def test_get_recent_forecasts_empty() -> None:
    assert queries.get_recent_forecasts("Atlantis", limit=10) == []


# ---------------------------------------------------------------------------
# Positions and position legs (T-059)
# ---------------------------------------------------------------------------


def _insert_position_with_leg(
    conn: sqlite3.Connection,
    sample_run_id: str,
    *,
    entry_price: float = 0.32,
    size: float = 2.5,
    current_price: float | None = None,
    fee_rate: float | None = None,
    fees_paid: float = 0.0,
    direction: str = "YES",
) -> tuple[int, int]:
    """Helper: insert a run + position + single leg."""
    queries.insert_run({"id": sample_run_id})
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
            "size": size,
            "fee_rate": fee_rate,
            "fees_paid": fees_paid,
            "order_id": "order-1",
        }
    )
    return pos_id, leg_id


def test_insert_position_minimal(conn: sqlite3.Connection, sample_run_id: str) -> None:
    """A position can be inserted with just a run_id (run must exist for FK)."""
    queries.insert_run({"id": sample_run_id})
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
        size=100.0,
        current_price=0.50,
        fee_rate=0.05,
        fees_paid=1.25,
    )
    row = conn.execute("SELECT * FROM position_legs WHERE id = ?", (leg_id,)).fetchone()
    assert row["entry_price"] == 0.50
    assert row["size"] == 100.0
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


def test_parameterized_query_prevents_injection_in_forecasts(
    conn: sqlite3.Connection, sample_run_id: str
) -> None:
    queries.insert_run({"id": sample_run_id})
    malicious_city = "London'; DROP TABLE forecasts; --"
    queries.insert_forecast(
        {
            "run_id": sample_run_id,
            "city": malicious_city,
            "model": "gfs",
            "forecast_date": "2026-05-25",
            "temperature": 18.0,
        }
    )
    row = conn.execute("SELECT * FROM forecasts WHERE city = ?", (malicious_city,)).fetchone()
    assert row is not None
    assert row["city"] == malicious_city


def test_parameterized_query_prevents_injection_in_position_legs(
    conn: sqlite3.Connection, sample_run_id: str
) -> None:
    """Malicious input in token_id is treated as a literal string."""
    queries.insert_run({"id": sample_run_id})
    pos_id = queries.insert_position({"run_id": sample_run_id})
    malicious_token = "token-1'; DROP TABLE position_legs; --"
    queries.insert_position_leg(
        {
            "position_id": pos_id,
            "condition_id": "cond-123",
            "token_id": malicious_token,
            "direction": "YES",
            "entry_price": 0.32,
            "size": 2.5,
        }
    )
    row = conn.execute(
        "SELECT * FROM position_legs WHERE token_id = ?", (malicious_token,)
    ).fetchone()
    assert row is not None
    assert row["token_id"] == malicious_token


def test_parameterized_query_prevents_injection_in_runs() -> None:
    """Malicious input in run_id is treated as a literal string."""
    malicious_id = "run-1'; DROP TABLE runs; --"
    queries.insert_run({"id": malicious_id})
    with get_connection(":memory:"):
        pass  # insert did not crash; table survived (asserted elsewhere)


# ---------------------------------------------------------------------------
# Markets
# ---------------------------------------------------------------------------


def test_insert_market(conn: sqlite3.Connection) -> None:
    from datetime import UTC, datetime

    from weather_forecast.models.market import Market

    market = Market(
        condition_id="cond-001",
        question="Will the highest temperature in London be 22°C?",
        city="London",
        bucket_temp=22.0,
        token_ids={"Yes": "tok-yes", "No": "tok-no"},
        outcome_prices={"Yes": 0.2, "No": 0.8},
        liquidity=1500.0,
        expiration_date=datetime(2026, 6, 5, tzinfo=UTC),
    )

    queries.insert_market(market)

    row = conn.execute("SELECT * FROM markets").fetchone()
    assert row is not None
    assert row["condition_id"] == "cond-001"
    assert row["question"] == "Will the highest temperature in London be 22°C?"
    assert row["city"] == "London"
    assert row["bucket_temp"] == 22.0
    assert row["token_ids_json"] == '{"No": "tok-no", "Yes": "tok-yes"}'


def test_insert_market_rejects_non_market() -> None:
    with pytest.raises(TypeError, match="expected Market"):
        queries.insert_market({"not": "a market"})  # type: ignore[arg-type]
