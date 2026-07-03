"""SQLite database backend (unit tests + local development).

Extracted from ``db/connection.py`` in T-028. Behaviourally identical to
the pre-T-028 in-line implementation:

- ``row_factory`` set to ``sqlite3.Row`` for dict-like column access
- ``timeout`` set to 30 seconds
- ``PRAGMA foreign_keys = ON`` enforced
- Schema applied from ``migrations/001_initial.sql`` on first connection
- File permissions set to ``0o600`` on first creation of an on-disk DB

Loaded by ``db/connection.py::get_connection`` when the URL scheme is
``sqlite://`` (or when the caller passes an explicit sqlite database
identifier such as ``":memory:"`` or a file path).
"""

from __future__ import annotations

import contextlib
import os
import sqlite3
from pathlib import Path

# Path to the initial schema migration relative to this file.
_MIGRATION_PATH = Path(__file__).parent.parent.parent.parent / "migrations" / "001_initial.sql"


def _ensure_schema(conn: sqlite3.Connection) -> None:
    """Execute the SQLite initial migration SQL against *conn*.

    Safe to call repeatedly: every ``CREATE`` statement uses ``IF NOT EXISTS``.
    """
    if not _MIGRATION_PATH.exists():
        raise FileNotFoundError(f"Migration file not found: {_MIGRATION_PATH}")
    sql = _MIGRATION_PATH.read_text(encoding="utf-8")
    conn.executescript(sql)


def _set_permissions(db_path: str) -> None:
    """Restrict SQLite file permissions to owner-only (0o600).

    No-op for in-memory databases or when the filesystem does not support
    ``chmod`` (e.g. some container environments).
    """
    if db_path in (":memory:", ""):
        return
    with contextlib.suppress(OSError):
        # Permissions may already be correct, or the filesystem may not
        # support chmod (e.g. some container environments).  Either way
        # this is not fatal.
        os.chmod(db_path, 0o600)


def connect(database: str) -> sqlite3.Connection:
    """Return a configured SQLite connection with the initial schema applied.

    Args:
        database: SQLite database identifier.  Use ``":memory:"`` for tests,
            or an absolute/relative filesystem path for persistent storage.
            ``file:`` URIs are also accepted and passed through to
            ``sqlite3.connect``.

    Returns:
        A ready-to-use ``sqlite3.Connection`` with ``row_factory=sqlite3.Row``.
    """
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
