"""Database layer for the weather forecast trading bot.

Exposes connection management and query functions for the project.
The query layer is split into a sync API (:mod:`weather_forecast.db.queries`)
and an async API (:mod:`weather_forecast.db.queries_async`); this
package re-exports the sync API as the public surface.
"""

from __future__ import annotations

from weather_forecast.db.connection import get_connection
from weather_forecast.db.queries import (
    close_position_leg,
    get_open_position_for_market,
    get_open_positions,
    get_position_with_legs,
    get_recent_forecasts,
    insert_forecast,
    insert_market,
    insert_position,
    insert_position_leg,
    insert_run,
    maybe_close_position,
    update_run_status,
)

__all__ = [
    "close_position_leg",
    "get_connection",
    "get_open_position_for_market",
    "get_open_positions",
    "get_position_with_legs",
    "get_recent_forecasts",
    "insert_forecast",
    "insert_market",
    "insert_position",
    "insert_position_leg",
    "insert_run",
    "maybe_close_position",
    "update_run_status",
]
