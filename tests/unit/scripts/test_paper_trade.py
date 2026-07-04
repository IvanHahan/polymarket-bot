"""Unit tests for the paper trading script."""

from __future__ import annotations

import os
from datetime import date

os.environ["_WEATHER_BOT_SKIP_IMPORT_VALIDATION"] = "1"

# Import script functions directly (script adds src/ to sys.path)
import sys

import pytest

from weather_forecast.db.connection import get_connection

sys.path.insert(0, "src")
from scripts.paper_trade import (
    DailySummary,
    PaperTradeRecord,
    _build_daily_summary,
    _compute_direction_correct,
    _compute_hypothetical_pnl,
    _export_csv,
    _export_json,
    _load_paper_trades,
)


@pytest.fixture
def in_memory_db(monkeypatch):
    """Create an in-memory database with schema and sample data."""
    monkeypatch.setenv("_WEATHER_BOT_SKIP_IMPORT_VALIDATION", "1")
    conn = get_connection(":memory:")

    # Seed with a run and a dry-run trade
    conn.execute(
        "INSERT INTO runs (id, status, started_at) VALUES (?, ?, ?)",
        ("run-1", "completed", "2026-05-24T10:00:00"),
    )
    conn.execute(
        """INSERT INTO trades
            (id, run_id, condition_id, token_id, side, price, size, status, created_at)
         VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        ("trade-1", "run-1", "cond-1", "tk-1", "BUY", 0.20, 5.0, "dry_run", "2026-05-24T10:05:00"),
    )
    conn.commit()

    yield conn
    conn.close()


class TestComputeDirectionCorrect:
    """Tests for _compute_direction_correct."""

    def test_buy_yes_correct(self):
        """BUY_YES is correct when forecast > market."""
        result = _compute_direction_correct("BUY_YES", forecast_prob=0.30, market_price=0.20)
        assert result is True

    def test_buy_yes_incorrect(self):
        """BUY_YES is incorrect when forecast < market."""
        result = _compute_direction_correct("BUY_YES", forecast_prob=0.15, market_price=0.20)
        assert result is False

    def test_buy_no_correct(self):
        """BUY_NO is correct when forecast < market."""
        result = _compute_direction_correct("BUY_NO", forecast_prob=0.15, market_price=0.25)
        assert result is True

    def test_no_signal(self):
        """No signal returns None."""
        result = _compute_direction_correct("None", forecast_prob=0.20, market_price=0.20)
        assert result is None


class TestComputeHypotheticalPnL:
    """Tests for _compute_hypothetical_pnl."""

    def test_buy_yes_positive_edge(self):
        """BUY_YES with positive edge yields positive PnL."""
        pnl = _compute_hypothetical_pnl("BUY_YES", forecast_prob=0.30, market_price=0.20, size=10.0)
        assert pnl > 0
        assert pnl == pytest.approx(1.0, abs=0.01)  # edge=0.10, size=10

    def test_buy_no_positive_edge(self):
        """BUY_NO with positive edge yields positive PnL."""
        pnl = _compute_hypothetical_pnl("BUY_NO", forecast_prob=0.15, market_price=0.25, size=10.0)
        assert pnl > 0
        assert pnl == pytest.approx(1.0, abs=0.01)  # edge=0.10, size=10

    def test_no_signal_zero_pnl(self):
        """No signal yields zero PnL."""
        pnl = _compute_hypothetical_pnl("None", forecast_prob=0.20, market_price=0.20, size=10.0)
        assert pnl == 0.0


class TestBuildDailySummary:
    """Tests for _build_daily_summary."""

    def test_single_day(self):
        """Summary aggregates records for a single day."""
        records = [
            PaperTradeRecord(
                timestamp="2026-05-24T10:00:00",
                run_id="run-1",
                city="London",
                market_question="",
                bucket_temp=20.0,
                forecast_prob=0.30,
                market_price=0.20,
                edge=0.10,
                signal="BUY_YES",
                hypothetical_size=5.0,
                hypothetical_pnl=1.0,
                direction_correct=True,
            ),
            PaperTradeRecord(
                timestamp="2026-05-24T11:00:00",
                run_id="run-1",
                city="London",
                market_question="",
                bucket_temp=21.0,
                forecast_prob=0.15,
                market_price=0.25,
                edge=0.10,
                signal="BUY_NO",
                hypothetical_size=5.0,
                hypothetical_pnl=1.0,
                direction_correct=True,
            ),
        ]

        summaries = _build_daily_summary(records)

        assert len(summaries) == 1
        assert summaries[0].date == "2026-05-24"
        assert summaries[0].total_predictions == 2
        assert summaries[0].signals_found == 2
        assert summaries[0].win_rate == 1.0
        assert summaries[0].total_hypothetical_pnl == 2.0

    def test_multiple_days(self):
        """Summary groups records by date."""
        records = [
            PaperTradeRecord(
                timestamp="2026-05-24T10:00:00",
                run_id="run-1",
                city="London",
                market_question="",
                bucket_temp=20.0,
                forecast_prob=0.30,
                market_price=0.20,
                edge=0.10,
                signal="BUY_YES",
                hypothetical_size=5.0,
                hypothetical_pnl=1.0,
                direction_correct=True,
            ),
            PaperTradeRecord(
                timestamp="2026-05-25T10:00:00",
                run_id="run-2",
                city="London",
                market_question="",
                bucket_temp=21.0,
                forecast_prob=0.15,
                market_price=0.25,
                edge=0.10,
                signal="BUY_NO",
                hypothetical_size=5.0,
                hypothetical_pnl=-1.0,
                direction_correct=False,
            ),
        ]

        summaries = _build_daily_summary(records)

        assert len(summaries) == 2
        assert summaries[0].date == "2026-05-24"
        assert summaries[1].date == "2026-05-25"
        assert summaries[1].win_rate == 0.0

    def test_empty_records(self):
        """Empty record list returns empty summary."""
        summaries = _build_daily_summary([])
        assert summaries == []


class TestLoadPaperTrades:
    """Tests for _load_paper_trades."""

    def test_loads_dry_run_trades(self, in_memory_db):
        """Only dry_run trades are loaded."""
        # Add a non-dry-run trade
        in_memory_db.execute(
            """INSERT INTO trades
                (id, run_id, condition_id, token_id, side, price, size, status, created_at)
             VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                "trade-2",
                "run-1",
                "cond-2",
                "tk-2",
                "BUY",
                0.30,
                3.0,
                "filled",
                "2026-05-24T10:06:00",
            ),
        )
        in_memory_db.commit()

        records = _load_paper_trades(in_memory_db)

        assert len(records) == 1
        assert records[0].run_id == "run-1"

    def test_date_filter(self, in_memory_db):
        """Date filter excludes old trades."""
        records = _load_paper_trades(
            in_memory_db,
            start_date=date(2026, 5, 25),
        )
        assert len(records) == 0

        records = _load_paper_trades(
            in_memory_db,
            start_date=date(2026, 5, 24),
        )
        assert len(records) == 1


class TestExportCsv:
    """Tests for _export_csv."""

    def test_exports_records(self, tmp_path):
        """CSV file is created with correct content."""
        records = [
            PaperTradeRecord(
                timestamp="2026-05-24T10:00:00",
                run_id="run-1",
                city="London",
                market_question="Q",
                bucket_temp=20.0,
                forecast_prob=0.30,
                market_price=0.20,
                edge=0.10,
                signal="BUY_YES",
                hypothetical_size=5.0,
                hypothetical_pnl=1.0,
                direction_correct=True,
            ),
        ]
        path = tmp_path / "test.csv"
        _export_csv(records, path)

        assert path.exists()
        content = path.read_text()
        assert "timestamp" in content
        assert "BUY_YES" in content

    def test_no_records(self, tmp_path, capsys):
        """Empty records prints warning."""
        path = tmp_path / "empty.csv"
        _export_csv([], path)

        captured = capsys.readouterr()
        assert "No records" in captured.out


class TestExportJson:
    """Tests for _export_json."""

    def test_exports_summaries(self, tmp_path):
        """JSON file is created with correct content."""
        summaries = [
            DailySummary(
                date="2026-05-24",
                total_predictions=5,
                signals_found=3,
                trades_placed=3,
                avg_edge=0.10,
                win_rate=0.67,
                total_hypothetical_pnl=2.5,
            ),
        ]
        path = tmp_path / "test.json"
        _export_json(summaries, path)

        assert path.exists()
        import json

        data = json.loads(path.read_text())
        assert len(data) == 1
        assert data[0]["date"] == "2026-05-24"
