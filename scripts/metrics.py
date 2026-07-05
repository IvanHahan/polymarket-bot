#!/usr/bin/env python3
"""Metrics and reporting script for the Weather Forecast Trading Bot.

Queries the SQLite database and outputs summary tables showing pipeline
activity, forecast accuracy, trading performance, and PnL.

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
    pipeline_runs: int
    pipeline_runs_per_day: float
    forecasts_recorded: int
    trades_placed: int
    trades_filled: int
    trades_failed: int
    open_positions: int
    closed_positions: int
    avg_edge: float | None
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
        date_filter += " AND date(started_at) >= ?"
        params.append(start_date.isoformat())
    if end_date is not None:
        date_filter += " AND date(started_at) <= ?"
        params.append(end_date.isoformat())

    # Pipeline runs
    pipeline_runs = (
        _query_scalar(
            conn,
            f"SELECT COUNT(*) FROM runs WHERE 1=1 {date_filter}",
            tuple(params),
        )
        or 0
    )

    # Forecasts
    forecasts = (
        _query_scalar(
            conn,
            f"""SELECT COUNT(*) FROM forecasts
            WHERE run_id IN (
                SELECT id FROM runs WHERE 1=1 {date_filter}
            )""",
            tuple(params),
        )
        or 0
    )

    # Legs (T-059): each position_leg was placed as an order that
    # filled. Failed orders don't persist, so trades_failed is
    # always 0 (we keep the field for API compatibility but its
    # meaning has changed; see ADR — to be written).
    legs_placed = (
        _query_scalar(
            conn,
            f"""SELECT COUNT(*) FROM position_legs l
            JOIN positions p ON l.position_id = p.id
            WHERE p.run_id IN (
                SELECT id FROM runs WHERE 1=1 {date_filter}
            )""",
            tuple(params),
        )
        or 0
    )
    legs_filled = legs_placed  # every leg was a filled order
    legs_failed = 0  # failed orders don't create legs

    # Positions
    open_positions = (
        _query_scalar(conn, "SELECT COUNT(*) FROM positions WHERE status = 'open'") or 0
    )

    closed_positions = (
        _query_scalar(conn, "SELECT COUNT(*) FROM positions WHERE status = 'closed'") or 0
    )

    # Edge: average entry price across legs as a proxy for "edge captured"
    avg_price = _query_scalar(
        conn,
        f"""SELECT AVG(l.entry_price) FROM position_legs l
            JOIN positions p ON l.position_id = p.id
            WHERE p.run_id IN (
                SELECT id FROM runs WHERE 1=1 {date_filter}
            )""",
        tuple(params),
    )
    avg_edge = float(avg_price) if avg_price is not None else None

    # Win rate: closed legs where exit price moved in our favour.
    # ``direction`` (YES/NO) replaces the legacy ``side`` (BUY/SELL).
    win_query = f"""
        SELECT COUNT(*) FROM position_legs l
        JOIN positions p ON l.position_id = p.id
        WHERE p.status = 'closed'
        AND l.status = 'closed'
        AND (
            (l.direction = 'YES' AND l.exit_price > l.entry_price)
            OR (l.direction = 'NO' AND l.exit_price < l.entry_price)
        )
        AND p.run_id IN (SELECT id FROM runs WHERE 1=1 {date_filter})
    """
    wins = _query_scalar(conn, win_query, tuple(params)) or 0

    total_closed = (
        _query_scalar(
            conn,
            f"""SELECT COUNT(*) FROM position_legs l
            JOIN positions p ON l.position_id = p.id
            WHERE p.status = 'closed'
            AND l.status = 'closed'
            AND p.run_id IN (
                SELECT id FROM runs WHERE 1=1 {date_filter}
            )""",
            tuple(params),
        )
        or 0
    )
    win_rate = wins / total_closed if total_closed > 0 else None
    # Total PnL (simplified approximation; T-059 uses legs)
    pnl_query = f"""
        SELECT COALESCE(SUM(
            CASE
                WHEN l.direction = 'YES' THEN (l.exit_price - l.entry_price) * l.size
                WHEN l.direction = 'NO' THEN (l.entry_price - l.exit_price) * l.size
                ELSE 0
            END
        ), 0)
        FROM position_legs l
        JOIN positions p ON l.position_id = p.id
        WHERE p.status = 'closed'
        AND l.status = 'closed'
        AND p.run_id IN (SELECT id FROM runs WHERE 1=1 {date_filter})
    """
    total_pnl = float(_query_scalar(conn, pnl_query, tuple(params)) or 0.0)

    # Days in period for per-day rate
    if start_date and end_date:
        days = max(1, (end_date - start_date).days + 1)
    else:
        days = max(1, pipeline_runs)  # fallback

    return MetricsSummary(
        period_start=start_date.isoformat() if start_date else "all",
        period_end=end_date.isoformat() if end_date else "all",
        pipeline_runs=pipeline_runs,
        pipeline_runs_per_day=round(pipeline_runs / days, 2),
        forecasts_recorded=forecasts,
        trades_placed=legs_placed,
        trades_filled=legs_filled,
        trades_failed=legs_failed,
        open_positions=open_positions,
        closed_positions=closed_positions,
        avg_edge=avg_edge,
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
    print(f"Pipeline runs:         {summary.pipeline_runs} ({summary.pipeline_runs_per_day}/day)")
    print(f"Forecasts recorded:    {summary.forecasts_recorded}")
    print(f"Trades placed:         {summary.trades_placed}")
    print(f"  Filled:              {summary.trades_filled}")
    print(f"  Failed:              {summary.trades_failed}")
    print(f"Open positions:        {summary.open_positions}")
    print(f"Closed positions:      {summary.closed_positions}")
    if summary.avg_edge is not None:
        print(f"Avg trade price:       {summary.avg_edge:.4f}")
    if summary.win_rate is not None:
        print(f"Win rate:              {summary.win_rate * 100:.1f}%")
    print(f"Total PnL (approx):    {summary.total_pnl:.2f}")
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
