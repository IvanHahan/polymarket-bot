"""Unit tests for the metrics reporting script."""

from __future__ import annotations

import os
from datetime import date

os.environ["_WEATHER_BOT_SKIP_IMPORT_VALIDATION"] = "1"

import sys

import pytest

from weather_forecast.db.connection import get_connection

sys.path.insert(0, "src")
from scripts.metrics import MetricsSummary, _get_metrics


@pytest.fixture
def metrics_db(monkeypatch):
    """Create an in-memory database with sample data for metrics tests."""
    monkeypatch.setenv("_WEATHER_BOT_SKIP_IMPORT_VALIDATION", "1")
    conn = get_connection(":memory:")

    # Insert runs
    for i in range(5):
        conn.execute(
            "INSERT INTO runs (id, status, started_at) VALUES (?, ?, ?)",
            (f"run-{i}", "completed", f"2026-05-{20 + i}T10:00:00"),
        )

    # Insert forecasts
    for i in range(10):
        conn.execute(
            "INSERT INTO forecasts (run_id, city, model, forecast_date, temperature) VALUES (?, ?, ?, ?, ?)",
            (f"run-{i % 5}", "London", "ecmwf", f"2026-05-{20 + i}", 20.0 + i),
        )

    # Insert trades
    statuses = ["filled", "filled", "dry_run", "failed", "filled"]
    for i, status in enumerate(statuses):
        conn.execute(
            """INSERT INTO trades
                (id, run_id, condition_id, token_id, side, price, size, status, created_at)
             VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                f"trade-{i}",
                f"run-{i % 5}",
                f"cond-{i}",
                f"tk-{i}",
                "BUY",
                0.20 + i * 0.01,
                5.0,
                status,
                f"2026-05-{20 + i}T10:05:00",
            ),
        )

    # Insert positions (some open, some closed)
    for i in range(3):
        conn.execute(
            """INSERT INTO positions
                (trade_id, condition_id, token_id, entry_price, current_price, size, status)
             VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (f"trade-{i}", f"cond-{i}", f"tk-{i}", 0.20, 0.25 + i * 0.05, 5.0, "closed"),
        )
    conn.execute(
        """INSERT INTO positions
            (trade_id, condition_id, token_id, entry_price, current_price, size, status)
         VALUES (?, ?, ?, ?, ?, ?, ?)""",
        ("trade-3", "cond-3", "tk-3", 0.20, 0.30, 5.0, "open"),
    )

    conn.commit()
    yield conn
    conn.close()


class TestGetMetrics:
    """Tests for _get_metrics."""

    def test_basic_metrics(self, metrics_db):
        """Metrics are computed correctly from seeded data."""
        summary = _get_metrics(metrics_db)

        assert summary.pipeline_runs == 5
        assert summary.forecasts_recorded == 10
        assert summary.trades_placed == 5
        assert summary.trades_filled == 3
        assert summary.trades_failed == 1
        assert summary.open_positions == 1
        assert summary.closed_positions == 3

    def test_date_filter(self, metrics_db):
        """Date range filter restricts results."""
        summary = _get_metrics(
            metrics_db,
            start_date=date(2026, 5, 22),
            end_date=date(2026, 5, 23),
        )

        # Only runs from 22nd and 23rd
        assert summary.pipeline_runs == 2

    def test_empty_database(self, monkeypatch):
        """Empty database returns zero metrics."""
        monkeypatch.setenv("_WEATHER_BOT_SKIP_IMPORT_VALIDATION", "1")
        conn = get_connection(":memory:")
        summary = _get_metrics(conn)
        conn.close()

        assert summary.pipeline_runs == 0
        assert summary.forecasts_recorded == 0
        assert summary.trades_placed == 0
        assert summary.total_pnl == 0.0

    def test_pnl_calculation(self, metrics_db):
        """PnL is computed from closed positions."""
        summary = _get_metrics(metrics_db)

        # 3 closed BUY positions:
        #   entry=0.20, current=0.25, size=5.0 → pnl = (0.25-0.20)*5 = 0.25
        #   entry=0.20, current=0.30, size=5.0 → pnl = (0.30-0.20)*5 = 0.50
        #   entry=0.20, current=0.35, size=5.0 → pnl = (0.35-0.20)*5 = 0.75
        # total = 1.50
        assert summary.total_pnl == pytest.approx(1.50, abs=0.01)

    def test_win_rate(self, metrics_db):
        """Win rate counts profitable closed positions."""
        summary = _get_metrics(metrics_db)

        # All 3 closed BUY positions have current > entry
        assert summary.win_rate == 1.0

    def test_period_dates(self, metrics_db):
        """Period dates are reflected in the summary."""
        summary = _get_metrics(
            metrics_db,
            start_date=date(2026, 5, 20),
            end_date=date(2026, 5, 24),
        )

        assert summary.period_start == "2026-05-20"
        assert summary.period_end == "2026-05-24"


class TestMetricsSummary:
    """Tests for MetricsSummary dataclass."""

    def test_fields(self):
        """All expected fields are present."""
        summary = MetricsSummary(
            period_start="2026-01-01",
            period_end="2026-01-31",
            pipeline_runs=10,
            pipeline_runs_per_day=0.5,
            forecasts_recorded=50,
            trades_placed=20,
            trades_filled=15,
            trades_failed=2,
            open_positions=3,
            closed_positions=17,
            avg_edge=0.12,
            win_rate=0.55,
            total_pnl=100.0,
            max_drawdown=10.0,
        )
        assert summary.pipeline_runs == 10
        assert summary.win_rate == 0.55
