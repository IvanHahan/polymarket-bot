#!/usr/bin/env python3
"""Metrics and reporting script for the Weather Forecast Trading Bot.

Queries the database and outputs summary tables showing position /
P&L activity.

T-060a: the ``runs`` / ``forecasts`` / ``markets`` tables are gone.
The date filter now uses ``positions.opened_at`` directly, and the
``forecasts_recorded`` field is removed (forecasts are no longer
persisted — they live in memory during a strategy run).

Supports date range filtering and CSV/JSON export.

Usage:
    python scripts/metrics.py [--days 7] [--csv output.csv] [--json output.json]
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
from dataclasses import asdict, dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import Any

sys.path.insert(0, "src")

from weather_forecast.db.connection import get_connection
from weather_forecast.db.queries import _execute  # cross-driver placeholder translator


@dataclass
class MetricsSummary:
    """Complete metrics summary for a reporting period."""

    period_start: str
    period_end: str
    strategy_runs: int
    strategy_runs_per_day: float
    positions_opened: int
    positions_closed: int
    positions_open: int
    legs_placed: int
    legs_filled: int
    legs_failed: int
    avg_entry_price: float | None
    win_rate: float | None
    total_pnl: float
    max_drawdown: float


def _query_scalar(conn, sql: str, params: tuple = ()) -> Any:
    """Execute a single-value query and return the result.

    The scalar is the first column of the result. ``sqlite3.Row`` supports
    integer indexing; psycopg's ``dict_row`` (production) does not, so the
    first value is taken by key for cross-driver safety.
    """
    row = _execute(conn, sql, params).fetchone()
    if row is None:
        return None
    if isinstance(row, dict):
        return next(iter(row.values()))
    return row[0]


def _get_metrics(
    conn,
    start_date: date | None = None,
    end_date: date | None = None,
) -> MetricsSummary:
    """Query the database and build a MetricsSummary.

    Args:
        conn: SQLite connection.
        start_date: Optional start of reporting period.
        end_date: Optional end of reporting period.

    Returns:
        MetricsSummary with all computed metrics.
    """
    date_filter = ""
    params: list[Any] = []
    if start_date is not None:
        date_filter += " AND date(p.opened_at) >= ?"
        params.append(start_date.isoformat())
    if end_date is not None:
        date_filter += " AND date(p.opened_at) <= ?"
        params.append(end_date.isoformat())

    # Strategy runs: distinct run_ids on positions opened in the period.
    # (T-060a: there's no runs table; run_id is a free-form correlation
    # string on the position row.)
    strategy_runs = (
        _query_scalar(
            conn,
            f"""SELECT COUNT(DISTINCT p.run_id) FROM positions p
                WHERE 1=1 {date_filter}""",
            tuple(params),
        )
        or 0
    )

    # Positions opened in the period.
    positions_opened = (
        _query_scalar(
            conn,
            f"SELECT COUNT(*) FROM positions p WHERE 1=1 {date_filter}",
            tuple(params),
        )
        or 0
    )

    # Positions closed in the period (closed_at within the window).
    closed_filter = date_filter.replace("opened_at", "closed_at")
    positions_closed = (
        _query_scalar(
            conn,
            f"SELECT COUNT(*) FROM positions p WHERE p.status = 'closed' {closed_filter}",
            tuple(params),
        )
        or 0
    )

    # Currently open positions (no date filter — snapshot).
    positions_open = (
        _query_scalar(conn, "SELECT COUNT(*) FROM positions WHERE status = 'open'") or 0
    )

    # Legs: every position_leg was placed as an order that filled.
    # Failed orders don't persist (T-059), so legs_failed is always 0.
    legs_placed = (
        _query_scalar(
            conn,
            f"""SELECT COUNT(*) FROM position_legs l
                JOIN positions p ON l.position_id = p.id
                WHERE 1=1 {date_filter}""",
            tuple(params),
        )
        or 0
    )
    legs_filled = legs_placed
    legs_failed = 0

    # Average entry price across legs as a proxy for "edge captured"
    avg_price = _query_scalar(
        conn,
        f"""SELECT AVG(l.entry_price) FROM position_legs l
            JOIN positions p ON l.position_id = p.id
            WHERE 1=1 {date_filter}""",
        tuple(params),
    )
    avg_entry_price = float(avg_price) if avg_price is not None else None

    # Win rate: closed legs where exit price moved in our favour.
    win_query = f"""
        SELECT COUNT(*) FROM position_legs l
        JOIN positions p ON l.position_id = p.id
        WHERE p.status = 'closed'
        AND l.status = 'closed'
        AND (
            (l.direction = 'YES' AND l.exit_price > l.entry_price)
            OR (l.direction = 'NO' AND l.exit_price < l.entry_price)
        )
        {date_filter}
    """
    wins = _query_scalar(conn, win_query, tuple(params)) or 0

    total_closed = (
        _query_scalar(
            conn,
            f"""SELECT COUNT(*) FROM position_legs l
                JOIN positions p ON l.position_id = p.id
                WHERE p.status = 'closed'
                AND l.status = 'closed'
                {date_filter}""",
            tuple(params),
        )
        or 0
    )
    win_rate = wins / total_closed if total_closed > 0 else None

    # Total PnL (gross; fees are not subtracted at the metrics layer).
    pnl_query = f"""
        SELECT COALESCE(SUM(
            CASE
                WHEN l.direction = 'YES' THEN l.cost_usdc * (l.exit_price / l.entry_price - 1.0)
                WHEN l.direction = 'NO'  THEN l.cost_usdc * (1.0 - l.exit_price / l.entry_price)
                ELSE 0
            END
        ), 0)
        FROM position_legs l
        JOIN positions p ON l.position_id = p.id
        WHERE p.status = 'closed'
        AND l.status = 'closed'
        {date_filter}
    """
    total_pnl = float(_query_scalar(conn, pnl_query, tuple(params)) or 0.0)

    # Days in period for per-day rate
    if start_date and end_date:
        days = max(1, (end_date - start_date).days + 1)
    else:
        days = max(1, strategy_runs)  # fallback

    return MetricsSummary(
        period_start=start_date.isoformat() if start_date else "all",
        period_end=end_date.isoformat() if end_date else "all",
        strategy_runs=strategy_runs,
        strategy_runs_per_day=round(strategy_runs / days, 2),
        positions_opened=positions_opened,
        positions_closed=positions_closed,
        positions_open=positions_open,
        legs_placed=legs_placed,
        legs_filled=legs_filled,
        legs_failed=legs_failed,
        avg_entry_price=avg_entry_price,
        win_rate=win_rate,
        total_pnl=total_pnl,
        max_drawdown=0.0,  # Would need time-series calculation
    )


def _print_table(summary: MetricsSummary) -> None:
    """Print a formatted metrics table to stdout."""
    print(f"\n{'=' * 55}")
    print("Weather Forecast Trading Bot — Metrics Report")
    print(f"{'=' * 55}")
    print(f"Period:        {summary.period_start} to {summary.period_end}")
    print(f"{'-' * 55}")
    print(f"Strategy runs:         {summary.strategy_runs} ({summary.strategy_runs_per_day}/day)")
    print(f"Positions opened:      {summary.positions_opened}")
    print(f"Positions closed:      {summary.positions_closed}")
    print(f"Positions open (now):  {summary.positions_open}")
    print(f"Legs placed:           {summary.legs_placed}")
    print(f"  Filled:              {summary.legs_filled}")
    print(f"  Failed:              {summary.legs_failed}")
    if summary.avg_entry_price is not None:
        print(f"Avg entry price:       {summary.avg_entry_price:.4f}")
    if summary.win_rate is not None:
        print(f"Win rate:              {summary.win_rate * 100:.1f}%")
    print(f"Total PnL (gross):     {summary.total_pnl:.2f}")
    print(f"{'=' * 55}\n")


def _export_csv(summary: MetricsSummary, path: Path) -> None:
    """Export metrics to a CSV file."""
    with open(path, "w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(asdict(summary).keys()))
        writer.writeheader()
        writer.writerow(asdict(summary))

    print(f"Exported metrics to {path}")


def _export_json(summary: MetricsSummary, path: Path) -> None:
    """Export metrics to a JSON file."""
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(asdict(summary), fh, indent=2)

    print(f"Exported metrics to {path}")


def main() -> int:
    """CLI entry-point for the metrics script."""
    parser = argparse.ArgumentParser(
        description="Metrics and reporting for the Weather Forecast Trading Bot"
    )
    parser.add_argument(
        "--days",
        type=int,
        default=7,
        help="Number of days to report on (default: 7)",
    )
    parser.add_argument(
        "--start",
        type=str,
        default="",
        help="Start date (YYYY-MM-DD, overrides --days)",
    )
    parser.add_argument(
        "--end",
        type=str,
        default="",
        help="End date (YYYY-MM-DD, overrides --days)",
    )
    parser.add_argument(
        "--csv",
        type=str,
        default="",
        help="Export metrics to CSV file",
    )
    parser.add_argument(
        "--json",
        type=str,
        default="",
        help="Export metrics to JSON file",
    )
    args = parser.parse_args()

    if args.end:
        end = date.fromisoformat(args.end)
    else:
        end = date.today()

    if args.start:
        start = date.fromisoformat(args.start)
    else:
        start = end - timedelta(days=args.days - 1)

    conn = get_connection()
    summary = _get_metrics(conn, start_date=start, end_date=end)
    conn.close()

    _print_table(summary)

    if args.csv:
        _export_csv(summary, Path(args.csv))

    if args.json:
        _export_json(summary, Path(args.json))

    return 0


if __name__ == "__main__":
    sys.exit(main())
