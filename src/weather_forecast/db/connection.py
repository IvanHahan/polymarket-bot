"""Database connection management for SQLite.

Provides a single ``get_connection`` entry-point that configures a
sqlite3.Connection with the project's preferred settings (row factory,
timeout, foreign keys) and automatically creates tables from the bundled
initial migration when a new on-disk database is first opened.
"""

from __future__ import annotations

import os
import sqlite3
from pathlib import Path

# Path to the initial schema migration relative to this file.
_MIGRATION_PATH = Path(__file__).parent.parent.parent.parent / "migrations" / "001_initial.sql"

# Default database path derived from the conventional DATABASE_URL format.
_DEFAULT_DB_PATH = Path("data") / "trades.db"


def _db_path_from_env() -> str | None:
    """Return the filesystem path from DATABASE_URL if set and valid.

    The project uses ``sqlite:///path`` URLs (three slashes).  This helper
    strips the prefix and returns the raw path, or *None* when the env var
    is missing / malformed.
    """
    url = os.getenv("DATABASE_URL")
    if not url:
        return None
    if url.startswith("sqlite:///"):
        return url[len("sqlite:///"):]
    if url.startswith("sqlite://"):
        return url[len("sqlite://"):]
    return url


def _ensure_schema(conn: sqlite3.Connection) -> None:
    """Execute the initial migration SQL against *conn*.

    This is safe to call repeatedly because the migration uses
    ``IF NOT EXISTS`` for every ``CREATE`` statement.
    """
    if not _MIGRATION_PATH.exists():
        raise FileNotFoundError(
            f"Migration file not found: {_MIGRATION_PATH}"
        )
    sql = _MIGRATION_PATH.read_text(encoding="utf-8")
    conn.executescript(sql)


def _set_permissions(db_path: str) -> None:
    """Restrict SQLite file permissions to owner-only (0o600).

    This is a no-op for in-memory databases (``:memory:`` or empty string).
    """
    if db_path in (":memory:", ""):
        return
    try:
        os.chmod(db_path, 0o600)
    except OSError:
        # Permissions may already be correct, or the filesystem may not
        # support chmod (e.g. some container environments).  Either way
        # this is not fatal.
        pass


def get_connection(database: str | None = None) -> sqlite3.Connection:
    """Return a configured SQLite connection.

    When *database* is not provided the path is resolved in order of
    preference:

    1. ``DATABASE_URL`` environment variable (``sqlite:///path`` form).
    2. Default on-disk location ``data/trades.db``.

    For tests, pass ``database=":memory:"`` to obtain a fresh in-memory
    database.

    The returned connection has the following settings applied:

    - ``row_factory`` set to ``sqlite3.Row`` for dict-like access.
    - ``timeout`` set to 30 seconds.
    - ``PRAGMA foreign_keys = ON`` enforced.
    - Tables created automatically from ``migrations/001_initial.sql``
      when the database is new.
    - File permissions set to ``0o600`` on first creation of an on-disk DB.

    Args:
        database: SQLite database identifier.  Use ``":memory:"`` for
            tests, or an absolute/relative filesystem path for persistent
            storage.  When *None* the environment / default is used.

    Returns:
        A ready-to-use ``sqlite3.Connection``.

    Example:
        >>> conn = get_connection(":memory:")
        >>> with conn:
        ...     conn.execute("SELECT 1 AS n").fetchone()["n"]
        1
    """
    if database is None:
        database = _db_path_from_env() or str(_DEFAULT_DB_PATH)

    # Ensure parent directory exists for on-disk databases.
    if database not in (":memory:", "") and not database.startswith("file:"):
        db_file = Path(database)
        is_new = not db_file.exists()
        db_file.parent.mkdir(parents=True, exist_ok=True)
    else:
        is_new = database == ":memory:"
        db_file = None

    conn = sqlite3.connect(database, timeout=30.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")

    _ensure_schema(conn)

    if is_new and db_file is not None:
        _set_permissions(str(db_file))

    return conn
