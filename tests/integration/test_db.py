"""Integration tests for the SQLite database connection and schema.

These tests verify that ``get_connection`` correctly configures an
in-memory database and applies the initial migration schema.
"""

from __future__ import annotations

import sqlite3

import pytest

from weather_forecast.db.connection import get_connection

# Tables created by the initial migration
_EXPECTED_TABLES = [
    "runs",
    "forecasts",
    "markets",
    "trades",
    "positions",
    "bias_factors",
]

# Indexes created by the initial migration
_EXPECTED_INDEXES = [
    "idx_forecasts_run_id",
    "idx_forecasts_city",
    "idx_forecasts_forecast_date",
    "idx_forecasts_run_city_date",
    "idx_markets_condition_id",
    "idx_markets_city",
    "idx_trades_run_id",
    "idx_trades_status",
    "idx_trades_condition_id",
    "idx_trades_token_id",
    "idx_trades_created_at",
    "idx_positions_status",
    "idx_positions_trade_id",
    "idx_positions_condition_id",
    "idx_positions_token_id",
]


@pytest.mark.integration
def test_get_connection_in_memory() -> None:
    """``get_connection(":memory:")`` should return a working SQLite connection."""
    conn = get_connection(":memory:")

    assert isinstance(conn, sqlite3.Connection)
    assert conn.row_factory is sqlite3.Row

    # Verify foreign keys are enabled
    cursor = conn.execute("PRAGMA foreign_keys")
    row = cursor.fetchone()
    assert row is not None
    assert row["foreign_keys"] == 1

    conn.close()


@pytest.mark.integration
def test_schema_tables_exist() -> None:
    """All tables from the initial migration should be present."""
    conn = get_connection(":memory:")

    cursor = conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name"
    )
    tables = {row["name"] for row in cursor.fetchall()}

    for table in _EXPECTED_TABLES:
        assert table in tables, f"Expected table '{table}' not found in schema"

    conn.close()


@pytest.mark.integration
def test_schema_indexes_exist() -> None:
    """All indexes from the initial migration should be present."""
    conn = get_connection(":memory:")

    cursor = conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'index' ORDER BY name"
    )
    indexes = {row["name"] for row in cursor.fetchall()}

    for index in _EXPECTED_INDEXES:
        assert index in indexes, f"Expected index '{index}' not found in schema"

    conn.close()
