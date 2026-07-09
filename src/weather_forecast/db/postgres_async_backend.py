"""Async postgres backend using ``psycopg.AsyncConnection``.

Reuses the project's single ``schema.sql`` (T-059) in lockstep with
the sync :mod:`weather_forecast.db.postgres_backend`. The async
connection is closed and reopened after the schema bootstrap because
psycopg closes the connection on context exit; this matches the
two-step ``open / bootstrap / reopen`` shape used in the production
deployment to keep the schema migration in a transaction.

Also builds the pooled variant (:func:`build_pool`) used by
:class:`weather_forecast.services.postgres_service.PostgresService` —
same "construct a psycopg object for this URL" responsibility as
:func:`connect`, just returning an unopened
:class:`psycopg_pool.AsyncConnectionPool` instead of a single
connection. :func:`connect` re-bootstraps on every call by design (it
is the fallback path for callers with no running pool — sqlite-only
processes never reach it, and postgres callers only do before
``PostgresService.start()`` or in tests); :func:`build_pool` bootstraps
exactly once, in ``PostgresService.start()``.

See also:
    - :mod:`weather_forecast.db.sqlite_async_backend` (test path)
    - :mod:`weather_forecast.db.async_connection` (the facade + pool
      singleton)
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import psycopg
import psycopg.rows

from weather_forecast.db.postgres_backend import ensure_schema_sql

if TYPE_CHECKING:
    from psycopg_pool import AsyncConnectionPool

# Small, fixed pool sizing: this is a single-operator bot (see
# AGENTS.md) with a handful of services each borrowing a connection
# for the duration of one short-lived operation, not per-request web
# traffic — there is no need for a large pool, and Postgres's default
# ``max_connections`` (100) comfortably covers a pool this size even
# with several processes attached to the same database.
MIN_POOL_SIZE = 1
MAX_POOL_SIZE = 5


async def connect(url: str) -> psycopg.AsyncConnection:
    """Open an async psycopg connection and bootstrap the schema.

    The schema is applied in a short-lived transaction on first connect;
    the returned connection is fresh and ready for the operator service.

    Args:
        url: A ``postgresql://`` or ``postgres://`` URL.

    Returns:
        A :class:`psycopg.AsyncConnection` with ``row_factory=dict_row`,
        matching the sync path's row access pattern (``row["col"]``).

    Raises:
        psycopg.Error: If the connection or schema bootstrap fails.

    Example:
        >>> conn = await connect("postgresql://bot:***@localhost/weather")
        >>> async with conn.cursor() as cur:
        ...     await cur.execute("SELECT 1 AS n")
        ...     row = await cur.fetchone()
        ...     assert row["n"] == 1
        >>> await conn.close()
    """
    # Bootstrap the schema in a one-shot transaction, then close.
    # ``row_factory`` typing differs between psycopg v3 sync and async
    # (sync accepts a dict_row factory directly; async has its own
    # narrower type alias). The runtime value is the same callable, so
    # we suppress the type check.
    bootstrap = await psycopg.AsyncConnection.connect(
        url,
        row_factory=psycopg.rows.dict_row,  # type: ignore[arg-type,unused-ignore]
        autocommit=False,
    )
    try:
        async with bootstrap:
            await bootstrap.execute(ensure_schema_sql())
    finally:
        await bootstrap.close()

    # Re-open for the caller. The two-step is intentional: keeps the
    # bootstrap isolated and gives the caller a clean connection with
    # no in-flight transaction.
    return await psycopg.AsyncConnection.connect(
        url,
        row_factory=psycopg.rows.dict_row,  # type: ignore[arg-type,unused-ignore]
    )


def build_pool(url: str) -> AsyncConnectionPool:
    """Construct the shared connection pool object (not yet opened).

    Deliberately synchronous, mirroring :func:`connect`'s sibling in
    spirit — actually opening the pool requires the event loop (it
    eagerly establishes ``MIN_POOL_SIZE`` connections), so
    :class:`~weather_forecast.services.postgres_service.PostgresService`
    calls this in ``__init__`` and opens the pool (and bootstraps the
    schema once) in ``start()``.

    Args:
        url: A ``postgresql://`` or ``postgres://`` URL.

    Returns:
        An :class:`AsyncConnectionPool` with ``open=False`` and
        ``row_factory=dict_row`` on every connection it hands out
        (matching :func:`connect`'s row access pattern, ``row["col"]``).
    """
    from psycopg_pool import AsyncConnectionPool

    return AsyncConnectionPool(
        conninfo=url,
        min_size=MIN_POOL_SIZE,
        max_size=MAX_POOL_SIZE,
        kwargs={"row_factory": psycopg.rows.dict_row},
        open=False,
    )


__all__ = ["MAX_POOL_SIZE", "MIN_POOL_SIZE", "build_pool", "connect"]
