"""Async query functions for the weather forecast trading bot.

Legacy module — position CRUD has moved to
:class:`weather_forecast.db.position_crud.PositionCrud`.
This file retains the shared ``_execute_async`` helper and type aliases
used by tests and the legacy sync bridge.
"""

from __future__ import annotations

from typing import Any

from weather_forecast.db._sql_translation import translate_sql
from weather_forecast.db.sqlite_async_backend import AsyncSqliteConnection

# Type alias for the supported async connection types. We use ``Any`` at
# runtime (avoiding a runtime import of psycopg.AsyncConnection) and let
# mypy see the union under ``from __future__ import annotations``.
AsyncConnection = AsyncSqliteConnection | Any
AsyncCursor = Any


async def _execute_async(
    conn: AsyncConnection,
    sql: str,
    params: Any = None,
) -> AsyncCursor:
    """Execute *sql* on either async backend with shared placeholder translation."""
    if isinstance(conn, AsyncSqliteConnection):
        if params is None:
            return await conn.execute(sql)
        return await conn.execute(sql, params)
    # psycopg.AsyncConnection
    pg_sql = translate_sql(sql, params_provided=params is not None)
    if params is None:
        return await conn.execute(pg_sql)
    return await conn.execute(pg_sql, params)


__all__ = [
    "_execute_async",
]
