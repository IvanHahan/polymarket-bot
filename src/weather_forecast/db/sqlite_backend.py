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

# Path to the schema migrations relative to this file, applied in order
# on first connect. New migrations append to this tuple in lockstep
# with their postgres-side siblings — see ``migrations/README.md`` rule 2.
_MIGRATION_PATHS: tuple[Path, ...] = (
    Path(__file__).parent.parent.parent.parent / "migrations" / "001_initial.sql",
    Path(__file__).parent.parent.parent.parent / "migrations" / "002_trade_fees.sql",
)


def _ensure_schema(conn: sqlite3.Connection) -> None:
    """Execute the SQLite migrations against *conn* in order.

    Idempotent across re-runs: every ``CREATE`` statement uses
    ``IF NOT EXISTS`` (in 001) and the ``ALTER TABLE`` statements in
    002 are tolerated on re-run via a "duplicate column" check
    (SQLite's ``ADD COLUMN`` does not support ``IF NOT EXISTS`` — the
    postgres dialect does, see ``postgres_backend``). The trade-off is
    that any other OperationalError in the migration still propagates
    and aborts the bootstrap, which is the desired behaviour.

    Statements are executed one at a time (not via ``executescript``)
    so that a "duplicate column" error on one statement does not
    abort the rest of the migration — every ``ALTER TABLE`` is
    independent and its own failure must be inspected in isolation.
    Line comments (``--``) are stripped before splitting on ``;`` so
    semicolons inside a comment cannot split a statement.
    """
    for path in _MIGRATION_PATHS:
        if not path.exists():
            raise FileNotFoundError(f"Migration file not found: {path}")
        sql = _strip_line_comments(path.read_text(encoding="utf-8"))
        for raw in sql.split(";"):
            stmt = raw.strip()
            if not stmt:
                continue
            try:
                conn.execute(stmt)
            except sqlite3.OperationalError as exc:
                # Re-raise unless the only failure is a column we
                # already added on a previous bootstrap. This is a
                # SQLite quirk, not a migration bug — the schema is
                # already what we want.
                if "duplicate column" not in str(exc):
                    raise


def _strip_line_comments(sql: str) -> str:
    """Strip ``-- …\\n`` line comments from a SQL script.

    SQLite does not support semicolons inside ``--`` comments, so a
    naive ``split(";")`` would split a comment into a separate
    (empty) statement. The migration scripts are simple (no block
    comments, no string literals containing ``--``) so stripping
    whole lines is sufficient.
    """
    return "\n".join(line for line in sql.splitlines() if not line.lstrip().startswith("--"))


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
