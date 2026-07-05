"""Async wrapper over the sync ``sqlite3`` driver.

The stdlib has no async sqlite. We use ``asyncio.to_thread`` to delegate
blocking calls to the default thread pool. This adds a small per-call
overhead but avoids a third-party dep (``aiosqlite``) for a path that
is only exercised by tests (production uses postgres, which has a native
async driver).

The wrapper exposes the same surface that :mod:`weather_forecast.db.queries_async`
relies on: ``async def execute(sql, params=None)`` returning a cursor
with ``async def fetchall()`` and ``async def fetchone()``, plus the
``async with`` / ``async def close()`` pair.

See also:
    - :mod:`weather_forecast.db.postgres_async_backend` (production path)
    - :mod:`weather_forecast.db.async_connection` (the facade)
"""

from __future__ import annotations

import asyncio
import contextlib
import sqlite3
from collections.abc import Sequence  # noqa: TC003  (used at runtime in execute)
from pathlib import Path
from typing import Any

# Reuse the sync migration paths so the async and sync tests exercise
# the exact same DDL. New migrations append to this tuple in lockstep
# with their postgres-side siblings — see ``migrations/README.md`` rule 2.
_MIGRATION_PATHS: tuple[Path, ...] = (
    Path(__file__).resolve().parents[3] / "migrations" / "001_initial.sql",
    Path(__file__).resolve().parents[3] / "migrations" / "002_trade_fees.sql",
)


class AsyncSqliteCursor:
    """Async wrapper over a sync :class:`sqlite3.Cursor`."""

    __slots__ = ("_cursor",)

    def __init__(self, sync_cursor: sqlite3.Cursor) -> None:
        self._cursor = sync_cursor

    @property
    def rowcount(self) -> int:
        """Number of rows affected by the last execute (sync property)."""
        return self._cursor.rowcount

    @property
    def lastrowid(self) -> int | None:
        """Last inserted row id (sync property). Mirrors the sync path."""
        return self._cursor.lastrowid

    async def fetchall(self) -> list[Any]:
        """Fetch all rows off the thread pool."""
        return await asyncio.to_thread(self._cursor.fetchall)

    async def fetchone(self) -> Any:
        """Fetch one row off the thread pool."""
        return await asyncio.to_thread(self._cursor.fetchone)

    async def close(self) -> None:
        """Close the cursor (no-op for sqlite, kept for symmetry)."""
        # sqlite3.Cursor doesn't have an explicit close; the connection
        # close() implicitly closes all cursors. Kept for API symmetry
        # with psycopg.AsyncCursor.
        return None


class AsyncSqliteConnection:
    """Async wrapper over a sync :class:`sqlite3.Connection`.

    Use as ``async with`` or call ``await close()`` explicitly. The
    ``execute`` method dispatches to ``asyncio.to_thread`` so the event
    loop is never blocked.
    """

    __slots__ = ("_conn", "_is_in_memory")

    def __init__(self, sync_conn: sqlite3.Connection, *, is_in_memory: bool) -> None:
        self._conn = sync_conn
        # ``":memory:"`` connections are private to the creating process;
        # sharing them across threads (via to_thread) is not safe and
        # causes ``SQLITE_MISUSE`` errors. For tests we still want this
        # to work, so callers may opt to enable a shared cache via
        # ``file::memory:?cache=shared`` — but the default is per-thread.
        self._is_in_memory = is_in_memory

    @property
    def is_in_memory(self) -> bool:
        """Whether the underlying connection is an in-memory database."""
        return self._is_in_memory

    @property
    def row_factory(self) -> Any:
        """Mirror sync attribute access for tests that introspect it."""
        return self._conn.row_factory

    async def execute(
        self,
        sql: str,
        params: Sequence[Any] | None = None,
    ) -> AsyncSqliteCursor:
        """Run *sql* off the event loop and return an async cursor."""
        cursor = await asyncio.to_thread(self._sync_execute, sql, params)
        return AsyncSqliteCursor(cursor)

    def _sync_execute(
        self,
        sql: str,
        params: Sequence[Any] | None,
    ) -> sqlite3.Cursor:
        if params is None:
            return self._conn.execute(sql)
        return self._conn.execute(sql, params)

    async def __aenter__(self) -> AsyncSqliteConnection:
        return self

    async def __aexit__(self, *exc_info: Any) -> None:
        # Mirror sqlite3.Connection's context-manager semantics: commit
        # on success, rollback on exception.
        await asyncio.to_thread(self._conn.__exit__, *exc_info)

    async def close(self) -> None:
        """Commit any pending transaction, then close the connection.

        Mirrors :meth:`sqlite3.Connection.close` plus a final
        ``commit()`` so that callers who use ``close()`` directly
        (instead of ``async with``) do not silently lose writes.
        """
        # Commit first; commit on a closed/clean connection is a no-op.
        # ``ProgrammingError`` is raised when no transaction is active
        # or autocommit is on; both are safe to ignore.
        with contextlib.suppress(sqlite3.ProgrammingError):
            await asyncio.to_thread(self._conn.commit)
        await asyncio.to_thread(self._conn.close)


def _ensure_schema(sync_conn: sqlite3.Connection) -> None:
    """Run the project's migrations (sync, one-shot at first connect).

    Reuses :data:`migrations/001_initial.sql` and
    :data:`migrations/002_trade_fees.sql` exactly as the sync
    :mod:`weather_forecast.db.sqlite_backend` does — no async-specific
    migration file. Idempotency for re-runs is handled the same way
    (tolerate ``duplicate column`` on ``ADD COLUMN``); statements are
    executed one at a time so a duplicate-column error on one does
    not abort the rest of the migration.
    """
    from weather_forecast.db.sqlite_backend import _strip_line_comments

    for path in _MIGRATION_PATHS:
        sql = _strip_line_comments(path.read_text(encoding="utf-8"))
        for raw in sql.split(";"):
            stmt = raw.strip()
            if not stmt:
                continue
            try:
                sync_conn.execute(stmt)
            except sqlite3.OperationalError as exc:
                if "duplicate column" not in str(exc):
                    raise


async def connect(database: str) -> AsyncSqliteConnection:
    """Open an async-wrapped sqlite connection to *database*.

    This is an async function (returns a coroutine) to match the
    :func:`weather_forecast.db.postgres_async_backend.connect` shape and
    to let :func:`weather_forecast.db.async_connection._connect_by_url`
    call both backends uniformly with ``await``. The body is sync; the
    ``async`` keyword is for API symmetry.

    Args:
        database: A raw path, ``":memory:"``, a ``file:`` URI, or a URL
            starting with ``sqlite://[//]``.

    Returns:
        An :class:`AsyncSqliteConnection` ready to ``await execute(...)``
        on. Schema is ensured on first connect (sync, fast).

    Example:
        >>> conn = await connect(":memory:")
        >>> await conn.execute("CREATE TABLE t (x INT)")
        >>> await conn.close()
    """
    if database.startswith("sqlite:///"):
        database = database[len("sqlite:///") :]
    elif database.startswith("sqlite://"):
        database = database[len("sqlite://") :]

    is_in_memory = database == ":memory:"

    # Open a sync connection. We disable ``check_same_thread`` so the
    # connection can be used from the worker threads that
    # ``asyncio.to_thread`` schedules onto; the application is expected
    # to serialise its own DB calls (the bot is single-operator, so
    # concurrent operator actions on the same connection are rare).
    # In-memory DBs that need to survive across threads in the same
    # process should use ``"file::memory:?cache=shared"`` instead of
    # ``":memory:"``.
    sync_conn = sqlite3.connect(
        database,
        check_same_thread=False,
    )
    sync_conn.row_factory = sqlite3.Row
    _ensure_schema(sync_conn)

    return AsyncSqliteConnection(sync_conn, is_in_memory=is_in_memory)


__all__ = ["AsyncSqliteConnection", "AsyncSqliteCursor", "connect"]
