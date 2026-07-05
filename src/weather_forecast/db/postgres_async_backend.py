"""Async postgres backend using ``psycopg.AsyncConnection``.

Reuses the project's existing migration files (001 + 002) in lockstep
with the sync :mod:`weather_forecast.db.postgres_backend`. The async
connection is closed and reopened after the schema bootstrap because
psycopg closes the connection on context exit; this matches the
two-step ``open / bootstrap / reopen`` shape used in the production
deployment to keep the schema migration in a transaction.

See also:
    - :mod:`weather_forecast.db.sqlite_async_backend` (test path)
    - :mod:`weather_forecast.db.async_connection` (the facade)
"""

from __future__ import annotations

from pathlib import Path

import psycopg
import psycopg.rows

# Reuse the sync migration paths so the async and sync layers exercise
# the same DDL (T-029 cross-driver audit + T-036 compose smoke test).
# New migrations append to this tuple in lockstep with their sqlite-side
# siblings — see ``migrations/README.md`` rule 2.
_MIGRATION_PATHS: tuple[Path, ...] = (
    Path(__file__).resolve().parents[3] / "migrations" / "001_initial.postgres.sql",
    Path(__file__).resolve().parents[3] / "migrations" / "002_trade_fees.postgres.sql",
)


async def connect(url: str) -> psycopg.AsyncConnection:
    """Open an async psycopg connection and bootstrap the schema.

    The schema is applied in a short-lived transaction on first connect;
    the returned connection is fresh and ready for the operator service.

    Args:
        url: A ``postgresql://`` or ``postgres://`` URL.

    Returns:
        A :class:`psycopg.AsyncConnection` with ``row_factory=dict_row``,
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
            for path in _MIGRATION_PATHS:
                sql = path.read_text(encoding="utf-8")
                await bootstrap.execute(sql)
    finally:
        await bootstrap.close()

    # Re-open for the caller. The two-step is intentional: keeps the
    # bootstrap isolated and gives the caller a clean connection with
    # no in-flight transaction.
    return await psycopg.AsyncConnection.connect(
        url,
        row_factory=psycopg.rows.dict_row,  # type: ignore[arg-type,unused-ignore]
    )


__all__ = ["connect"]
