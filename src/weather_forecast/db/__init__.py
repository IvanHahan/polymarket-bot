"""Database layer for the weather forecast trading bot.

Exposes connection management and query functions for SQLite.
"""

from __future__ import annotations

from weather_forecast.db.connection import get_connection
from weather_forecast.db.queries import (
    close_position,
    get_open_position_for_market,
    get_open_positions,
    get_position_with_trade,
    get_recent_forecasts,
    get_trades_by_run,
    insert_forecast,
    insert_market,
    insert_position,
    insert_run,
    insert_trade,
    update_run_status,
    update_trade_status,
)

__all__ = [
    "close_position",
    "get_connection",
    "get_open_position_for_market",
    "get_open_positions",
    "get_position_with_trade",
    "get_recent_forecasts",
    "get_trades_by_run",
    "insert_forecast",
    "insert_market",
    "insert_position",
    "insert_run",
    "insert_trade",
    "update_run_status",
    "update_trade_status",
]
