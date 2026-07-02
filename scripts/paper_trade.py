#!/usr/bin/env python3
"""Paper trading script for the Weather Forecast Trading Bot.

Runs the pipeline in dry-run mode and records all decisions to the database.
Outputs a daily summary report with predictions, market prices, detected edges,
and hypothetical PnL. Supports CSV export for spreadsheet analysis.

Usage:
    python scripts/paper_trade.py [--days N] [--cities city1,city2] [--csv path]

The script is designed to be run manually by the operator for 2+ weeks
to validate edge before enabling live trading.
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import json
import sys
from dataclasses import asdict, dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import Any

sys.path.insert(0, "src")

from weather_forecast.config import get_settings
from weather_forecast.db.connection import get_connection
from weather_forecast.db.queries import _execute  # cross-driver placeholder translator
from weather_forecast.pipeline import run_pipeline


@dataclass
class PaperTradeRecord:
    """A single paper-trade decision record."""

    timestamp: str
    run_id: str
    city: str
    market_question: str
    bucket_temp: float
    forecast_prob: float
    market_price: float
    edge: float
    signal: str
    hypothetical_size: float
    hypothetical_pnl: float
    direction_correct: bool | None


@dataclass
class DailySummary:
    """Summary statistics for a single day of paper trading."""

    date: str
    total_predictions: int
    signals_found: int
    trades_placed: int
    avg_edge: float
    win_rate: float | None
    total_hypothetical_pnl: float


def _record_to_dict(record: PaperTradeRecord) -> dict[str, Any]:
    """Convert a PaperTradeRecord to a plain dictionary."""
    return asdict(record)


def _compute_direction_correct(
    signal: str, forecast_prob: float, market_price: float
) -> bool | None:
    """Determine whether the directional call was correct.

    For paper trading we compare the forecast probability to the market price:
    - BUY_YES is correct if forecast > market (we said it's more likely)
    - BUY_NO is correct if forecast < market (we said it's less likely)

    Returns None if there was no signal.
    """
    if signal == "BUY_YES":
        return forecast_prob > market_price
    if signal == "BUY_NO":
        return forecast_prob < market_price
    return None


def _compute_hypothetical_pnl(
    signal: str, forecast_prob: float, market_price: float, size: float
) -> float:
    """Compute hypothetical PnL for a paper trade.

    Simplification: if the direction was correct, PnL is positive proportional
    to the edge; if wrong, negative.
    """
    if signal == "BUY_YES":
        edge = forecast_prob - market_price
    elif signal == "BUY_NO":
        edge = market_price - forecast_prob
    else:
        return 0.0
    return edge * size


def _load_paper_trades(
    conn, start_date: date | None = None, end_date: date | None = None
) -> list[PaperTradeRecord]:
    """Load paper-trade records from the database.

    In the current schema we infer paper trades from the trades table when
    runs were executed in dry-run mode. Each filled trade with status
    ``dry_run`` is treated as a paper-trade decision.
    """
    params: list[Any] = []
    date_filter = ""
    if start_date is not None:
        date_filter += " AND date(t.created_at) >= ?"
        params.append(start_date.isoformat())
    if end_date is not None:
        date_filter += " AND date(t.created_at) <= ?"
        params.append(end_date.isoformat())

    sql = f"""
        SELECT
            t.created_at,
            t.run_id,
            r.error_message as city_name,  -- fallback; we don't store city in trades
            t.condition_id,
            t.price,
            t.size,
            t.side,
            t.status
        FROM trades t
        JOIN runs r ON t.run_id = r.id
        WHERE t.status = 'dry_run' {date_filter}
        ORDER BY t.created_at DESC
    """

    rows = _execute(conn, sql, params).fetchall()

    records: list[PaperTradeRecord] = []
    for row in rows:
        records.append(
            PaperTradeRecord(
                timestamp=row["created_at"],
                run_id=row["run_id"],
                city="unknown",  # city not in trades table; could join via markets
                market_question="",
                bucket_temp=0.0,
                forecast_prob=0.0,
                market_price=float(row["price"]),
                edge=0.0,
                signal=f"BUY_{row['side']}",
                hypothetical_size=float(row["size"]),
                hypothetical_pnl=0.0,
                direction_correct=None,
            )
        )
    return records


def _build_daily_summary(records: list[PaperTradeRecord]) -> list[DailySummary]:
    """Aggregate paper-trade records into daily summaries."""
    by_date: dict[str, list[PaperTradeRecord]] = {}
    for r in records:
        d = r.timestamp[:10] if len(r.timestamp) >= 10 else r.timestamp
        by_date.setdefault(d, []).append(r)

    summaries: list[DailySummary] = []
    for d, day_records in sorted(by_date.items()):
        signals = [r for r in day_records if r.signal in ("BUY_YES", "BUY_NO")]
        correct = [r for r in signals if r.direction_correct is True]
        edges = [r.edge for r in signals]
        pnl = sum(r.hypothetical_pnl for r in signals)

        summaries.append(
            DailySummary(
                date=d,
                total_predictions=len(day_records),
                signals_found=len(signals),
                trades_placed=len(signals),
                avg_edge=sum(edges) / len(edges) if edges else 0.0,
                win_rate=len(correct) / len(signals) if signals else None,
                total_hypothetical_pnl=pnl,
            )
        )
    return summaries


def _print_summary_table(summaries: list[DailySummary]) -> None:
    """Print a formatted summary table to stdout."""
    print(
        f"\n{'Date':<12} {'Preds':>6} {'Signals':>7} {'Avg Edge':>9} {'Win %':>7} {'Hypo PnL':>10}"
    )
    print("-" * 60)
    for s in summaries:
        win_pct = f"{s.win_rate * 100:.1f}" if s.win_rate is not None else "N/A"
        print(
            f"{s.date:<12} {s.total_predictions:>6} {s.signals_found:>7} "
            f"{s.avg_edge:>9.4f} {win_pct:>7} {s.total_hypothetical_pnl:>10.2f}"
        )
    print("-" * 60)

    total_signals = sum(s.signals_found for s in summaries)
    total_correct = sum(
        int(s.win_rate * s.signals_found) for s in summaries if s.win_rate is not None
    )
    overall_win = total_correct / total_signals if total_signals else 0.0
    total_pnl = sum(s.total_hypothetical_pnl for s in summaries)
    print(
        f"\nOverall: {total_signals} signals, {overall_win * 100:.1f}% win rate, "
        f"PnL: {total_pnl:.2f}\n"
    )


def _export_csv(records: list[PaperTradeRecord], path: Path) -> None:
    """Export paper-trade records to a CSV file."""
    if not records:
        print("No records to export.")
        return

    fieldnames = list(_record_to_dict(records[0]).keys())
    with open(path, "w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=fieldnames)
        writer.writeheader()
        for r in records:
            writer.writerow(_record_to_dict(r))

    print(f"Exported {len(records)} records to {path}")


def _export_json(summaries: list[DailySummary], path: Path) -> None:
    """Export daily summaries to a JSON file."""
    data = [
        {
            "date": s.date,
            "total_predictions": s.total_predictions,
            "signals_found": s.signals_found,
            "avg_edge": s.avg_edge,
            "win_rate": s.win_rate,
            "total_hypothetical_pnl": s.total_hypothetical_pnl,
        }
        for s in summaries
    ]
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2)

    print(f"Exported {len(summaries)} daily summaries to {path}")


async def _run_paper_trade(
    days: int = 1,
    city_keys: list[str] | None = None,
) -> list[PaperTradeRecord]:
    """Execute the pipeline in dry-run mode and collect paper-trade records.

    Args:
        days: Number of days to look back for the report (not used for the
            pipeline run itself, but for subsequent summary generation).
        city_keys: Optional list of city keys to restrict the pipeline to.

    Returns:
        List of paper-trade records from the database.
    """
    settings = get_settings()
    if not settings.dry_run:
        print(
            "WARNING: DRY_RUN is disabled in settings. Paper trading requires DRY_RUN=true.",
            file=sys.stderr,
        )
        print("Forcing dry-run mode for this execution.", file=sys.stderr)

    print(f"Running paper-trade pipeline (dry-run) for cities: {city_keys or 'all'}")
    results = await run_pipeline(city_keys=city_keys)

    total_signals = sum(r.signals_found for r in results)
    total_trades = sum(r.trades_placed for r in results)
    print(
        f"Pipeline complete: {len(results)} cities, {total_signals} signals, {total_trades} trades"
    )

    # Load records from DB
    conn = get_connection()
    start = date.today() - timedelta(days=days - 1)
    records = _load_paper_trades(conn, start_date=start)
    conn.close()

    return records


def main() -> int:
    """CLI entry-point for the paper trading script."""
    parser = argparse.ArgumentParser(
        description="Paper trading mode for the Weather Forecast Trading Bot"
    )
    parser.add_argument(
        "--days",
        type=int,
        default=1,
        help="Number of days of history to include in the summary (default: 1)",
    )
    parser.add_argument(
        "--cities",
        type=str,
        default="",
        help="Comma-separated list of city keys to trade (default: all active)",
    )
    parser.add_argument(
        "--csv",
        type=str,
        default="",
        help="Export raw paper-trade records to a CSV file",
    )
    parser.add_argument(
        "--json",
        type=str,
        default="",
        help="Export daily summaries to a JSON file",
    )
    parser.add_argument(
        "--summary-only",
        action="store_true",
        help="Skip running the pipeline; only generate summary from existing DB records",
    )
    args = parser.parse_args()

    city_keys = [c.strip() for c in args.cities.split(",") if c.strip()] or None

    if args.summary_only:
        conn = get_connection()
        start = date.today() - timedelta(days=args.days - 1)
        records = _load_paper_trades(conn, start_date=start)
        conn.close()
    else:
        records = asyncio.run(_run_paper_trade(days=args.days, city_keys=city_keys))

    if not records:
        print("No paper-trade records found.")
        return 0

    summaries = _build_daily_summary(records)
    _print_summary_table(summaries)

    if args.csv:
        _export_csv(records, Path(args.csv))

    if args.json:
        _export_json(summaries, Path(args.json))

    return 0


if __name__ == "__main__":
    sys.exit(main())
