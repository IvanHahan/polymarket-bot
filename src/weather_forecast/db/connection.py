"""Database connection management (per-driver dispatch facade).

The backend is selected by URL scheme:

    sqlite:///...     -> :mod:`weather_forecast.db.sqlite_backend`
                         (unit tests, local development)
    postgresql://...  -> :mod:`weather_forecast.db.postgres_backend`
                         (production via Docker Compose)
    postgres://...    -> :mod:`weather_forecast.db.postgres_backend` (alias)

When *database* is ``None``, the URL is read from
``Settings.database_url`` (which itself reads ``DATABASE_URL`` from the
environment / ``.env`` / ``config/default.yaml`` per pydantic-settings
precedence). When *database* is an explicit path, ``":memory:"``, a
``file:`` URI, or a ``sqlite://`` prefixed URL, the call is treated as
sqlite — this preserves the legacy explicit-arg behaviour used by tests.

Both backends run their own ``_ensure_schema()`` on first connection, so
the returned object is ready to query.  The schema is a single file
(``src/weather_forecast/db/schema.sql``) — the postgres backend applies
a mechanical SQLite→Postgres translation at load time, so there are no
parallel migration files to keep in sync.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    import sqlite3

    import psycopg

# Default database path for the on-disk sqlite fallback.
_DEFAULT_DB_PATH = Path("data") / "trades.db"


def get_connection(database: str | None = None) -> sqlite3.Connection | psycopg.Connection[Any]:
    """Return a configured database connection.

    The backend is selected by URL scheme as documented in the module
    docstring.  An explicit ``database`` argument always routes to the
    sqlite backend (preserving the legacy test API).

    Args:
        database: Optional explicit database identifier.  When provided
            it is treated as sqlite: a file path, ``":memory:"``, a
            ``file:`` URI, or a ``sqlite://`` prefixed URL.  When ``None``
            the URL is read from ``Settings.database_url``.

    Returns:
        A ready-to-use connection.  For sqlite this is a
        :class:`sqlite3.Connection` with ``row_factory=sqlite3.Row``; for
        postgres this is a :class:`psycopg.Connection` with
        ``row_factory=dict_row``.  Both support ``conn`` as a context
        manager and ``row['column']`` access on fetched rows.

    Raises:
        ValueError: If ``Settings.database_url`` (or *database*) does not
            match a known URL scheme.

    Example:
        >>> conn = get_connection(":memory:")
        >>> with conn:
        ...     conn.execute("SELECT 1 AS n").fetchone()["n"]
        1
    """
    if database is not None:
        return _connect_sqlite(database)

    from weather_forecast.config import get_settings

    return _connect_by_url(get_settings().database_url)


def _connect_by_url(url: str) -> sqlite3.Connection | psycopg.Connection[Any]:
    """Dispatch a connection to the appropriate backend based on URL scheme.

    Args:
        url: A database URL of the form ``scheme://...``.

    Returns:
        A connection from the matched backend.

    Raises:
        ValueError: If *url* has an unrecognised scheme.
    """
    if url.startswith("sqlite:///"):
        from weather_forecast.db.sqlite_backend import connect as sqlite_connect

        return sqlite_connect(url[len("sqlite:///") :])
    if url.startswith("sqlite://"):
        from weather_forecast.db.sqlite_backend import connect as sqlite_connect

        return sqlite_connect(url[len("sqlite://") :])
    if url.startswith("postgresql://") or url.startswith("postgres://"):
        from weather_forecast.db.postgres_backend import connect as postgres_connect

        return postgres_connect(url)
    raise ValueError(f"Unsupported DATABASE_URL scheme: {url!r}")


def _connect_sqlite(database: str) -> sqlite3.Connection:
    """Connect to sqlite, accepting paths, ``file:`` URIs, or ``sqlite://`` URLs.

    Args:
        database: A raw path, ``":memory:"``, a ``file:`` URI, or a URL
            starting with ``sqlite://[//]``.

    Returns:
        A configured :class:`sqlite3.Connection`.
    """
    if database.startswith("sqlite:///"):
        database = database[len("sqlite:///") :]
    elif database.startswith("sqlite://"):
        database = database[len("sqlite://") :]
    from weather_forecast.db.sqlite_backend import connect as sqlite_connect

    return sqlite_connect(database)
