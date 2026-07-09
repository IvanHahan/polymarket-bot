"""Async database connection facade.

Mirrors :mod:`weather_forecast.db.connection` but returns an async
connection. Dispatch is by URL scheme:

    sqlite:///...     -> :mod:`weather_forecast.db.sqlite_async_backend`
                         (unit tests)
    postgresql://...  -> :mod:`weather_forecast.db.postgres_async_backend`
                         (production)
    postgres://...    -> :mod:`weather_forecast.db.postgres_async_backend`
                         (alias)

When *database* is ``None``, the URL is read from
``Settings.database_url`` (which itself reads ``DATABASE_URL`` from the
environment / ``.env`` / ``config/default.yaml`` per pydantic-settings
precedence). When *database* is an explicit path or ``":memory:"``, the
call is routed to the async sqlite backend (preserves the legacy
explicit-arg API used by tests).

Both backends run their own schema bootstrap on first connect, so the
returned object is ready to query. The caller is responsible for
``await conn.close()`` (or use ``async with`` where supported).

Callers that want a **pooled** Postgres connection (no per-call
bootstrap, no per-call connect) should use :func:`db_connection`
instead, passing in the process's
:class:`weather_forecast.services.postgres_service.PostgresService`
(constructor-injected, same as the shared Redis client is — see
``main._build_services``). When that argument is ``None`` (sqlite
dev/test, or a one-shot script with no running service),
:func:`db_connection` falls back to :func:`get_async_connection`'s
plain connect-then-close cycle.

This module is the async counterpart to :mod:`weather_forecast.db.connection`;
the sync pipeline path is unchanged.
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from typing import TYPE_CHECKING, Union

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    import psycopg

    from weather_forecast.db.sqlite_async_backend import AsyncSqliteConnection
    from weather_forecast.services.postgres_service import PostgresService

# Public union of supported async connection types.
AsyncConnection = Union["AsyncSqliteConnection", "psycopg.AsyncConnection"]


async def get_async_connection(database: str | None = None) -> AsyncConnection:
    """Return an open async database connection.

    Args:
        database: Optional explicit database identifier (sqlite path or
            ``":memory:"``). When provided, routes to the async sqlite
            backend (preserves the legacy test API). When ``None``, the
            URL is read from ``Settings.database_url``.

    Returns:
        A ready-to-use async connection. For sqlite this is an
        :class:`AsyncSqliteConnection`; for postgres this is a
        :class:`psycopg.AsyncConnection`. Both support ``await
        conn.execute(sql, params)`` and ``row["col"]`` access on fetched
        rows.

    Raises:
        ValueError: If the URL scheme is unsupported.

    Example:
        >>> conn = await get_async_connection(":memory:")
        >>> cur = await conn.execute("SELECT 1 AS n")
        >>> row = await cur.fetchone()
        >>> row["n"]
        1
        >>> await conn.close()
    """
    if database is not None:
        from weather_forecast.db.sqlite_async_backend import connect as sqlite_connect

        return await sqlite_connect(database)

    from weather_forecast.config import get_settings

    url = get_settings().database_url
    return await _connect_by_url(url)


async def _connect_by_url(url: str) -> AsyncConnection:
    """Dispatch a connection to the appropriate async backend by URL scheme.

    Args:
        url: A database URL of the form ``scheme://...``.

    Returns:
        A connection from the matched backend.

    Raises:
        ValueError: If *url* has an unrecognised scheme.
    """
    if url.startswith("sqlite:///"):
        from weather_forecast.db.sqlite_async_backend import connect as sqlite_connect

        return await sqlite_connect(url[len("sqlite:///") :])
    if url.startswith("sqlite://"):
        from weather_forecast.db.sqlite_async_backend import connect as sqlite_connect

        return await sqlite_connect(url[len("sqlite://") :])
    if url.startswith("postgresql://") or url.startswith("postgres://"):
        from weather_forecast.db.postgres_async_backend import connect as pg_connect

        return await pg_connect(url)
    raise ValueError(f"Unsupported DATABASE_URL scheme: {url!r}")


@asynccontextmanager
async def db_connection(
    postgres: PostgresService | None, database: str | None = None
) -> AsyncIterator[AsyncConnection]:
    """Async context manager yielding a ready-to-use connection. Pool-aware.

    Args:
        postgres: The process's :class:`~weather_forecast.services.postgres_service.PostgresService`,
            constructor-injected into the caller (``None`` in unit
            tests and one-shot scripts that never built one — the
            same convention as the ``redis``/``pnl_cache`` args on
            e.g. :class:`~weather_forecast.services.trading_service.TradingService`).
            When given and running, this borrows a connection from its
            pool and returns it on exit — no new connection is opened
            and no schema bootstrap runs (the pool already bootstrapped
            once, in ``PostgresService.start()``).
        database: Forwarded to :func:`get_async_connection` on the
            fallback path (``postgres`` is ``None``, or is configured
            for a non-Postgres URL — sqlite has no pool concept).

    Example:
        >>> async with db_connection(self._postgres) as conn:
        ...     crud = PositionCrud(conn)
        ...     positions = await crud.get_open_positions()
    """
    if postgres is not None:
        async with postgres.connection() as pooled_conn:
            yield pooled_conn
        return

    conn = await get_async_connection(database)
    try:
        yield conn
    finally:
        await conn.close()


__all__ = ["AsyncConnection", "db_connection", "get_async_connection"]
