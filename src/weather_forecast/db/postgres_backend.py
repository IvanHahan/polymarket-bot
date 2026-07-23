"""PostgreSQL database backend (production via Docker Compose).

New in T-028. Uses ``psycopg`` v3 with ``dict_row`` so returned rows support
``row['column']`` access matching ``sqlite3.Row`` used by the test suite.

Loaded by ``db/connection.py::get_connection`` when the URL scheme is
``postgresql://`` or ``postgres://``.

Schema is applied from ``db/schema.sql`` on first connection. The schema
file is written in SQLite-flavoured SQL (the source of truth for the
project's data model); this module applies a small mechanical
translation to the postgres dialect at load time. The translation is
invisible to the user — they only ever edit ``schema.sql``.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import psycopg
import psycopg.rows

# Path to the project's single schema file (T-059). The postgres backend
# loads the same source as the sqlite backends and translates the SQL
# to the postgres dialect on the way in.
_SCHEMA_PATH = Path(__file__).parent / "schema.sql"


def _translate_sqlite_to_postgres(sql: str) -> str:
    """Translate the SQLite-flavoured ``schema.sql`` to postgres dialect.

    The translation is mechanical and conservative: only the syntax that
    genuinely differs between the two dialects is touched; everything
    else (CHECK constraints, FOREIGN KEY … REFERENCES, CREATE TABLE IF
    NOT EXISTS, etc.) passes through unchanged. The substitutions are
    applied in an order that does not produce cross-interference
    (e.g. ``TIMESTAMP`` is replaced before any ``CURRENT_TIMESTAMP``
    constants inside the same statement).

    Substitutions:
        * ``INTEGER PRIMARY KEY AUTOINCREMENT`` → ``SERIAL PRIMARY KEY``
        * ``TIMESTAMP`` → ``TIMESTAMPTZ``
        * ``DEFAULT CURRENT_TIMESTAMP`` → ``DEFAULT NOW()``
        * ``REAL`` → ``DOUBLE PRECISION``
        * PRAGMA lines are dropped (postgres has no ``PRAGMA``).
        * Line comments (``--``) are stripped before any keyword
          substitution, so the test ``AUTOINCREMENT not in sql`` doesn't
          trip on the comment "auto-increment" in the header.

    Args:
        sql: The contents of ``schema.sql`` (SQLite dialect).

    Returns:
        The same schema, rewritten for PostgreSQL.
    """
    out_lines: list[str] = []
    for line in sql.splitlines():
        stripped = line.lstrip()
        # Drop PRAGMA lines (sqlite-specific).
        if stripped.upper().startswith("PRAGMA "):
            continue
        # Drop line comments (sqlite's -- comments; postgres also
        # supports -- but stripping them avoids any keyword mention
        # in the comment matching a substitution).
        if stripped.startswith("--"):
            continue
        out_lines.append(line)
    out = "\n".join(out_lines)
    # Order matters: INTEGER PRIMARY KEY AUTOINCREMENT must be replaced
    # before any other INTEGER substitution, and TIMESTAMP must be
    # replaced before CURRENT_TIMESTAMP.
    out = re.sub(
        r"INTEGER\s+PRIMARY\s+KEY\s+AUTOINCREMENT",
        "SERIAL PRIMARY KEY",
        out,
        flags=re.IGNORECASE,
    )
    out = re.sub(r"\bTIMESTAMP\b", "TIMESTAMPTZ", out, flags=re.IGNORECASE)
    out = re.sub(r"\bCURRENT_TIMESTAMP\b", "NOW()", out, flags=re.IGNORECASE)
    out = re.sub(r"\bREAL\b", "DOUBLE PRECISION", out, flags=re.IGNORECASE)
    return out


def _ensure_schema(conn: psycopg.Connection[Any]) -> None:
    """Execute the project schema against *conn* (postgres dialect).

    Safe to call repeatedly: every ``CREATE`` uses ``IF NOT EXISTS`` so
    re-running on an already-bootstrapped database is a no-op.

    Rebuilds ``bias_factors`` when an older schema is missing the
    ``metric`` column (HIGH/LOW bias split).
    """
    with conn.cursor() as cur:
        _maybe_rebuild_bias_factors(cur)
        sql = _translate_sqlite_to_postgres(_SCHEMA_PATH.read_text(encoding="utf-8"))
        cur.execute(sql)
    conn.commit()


def _maybe_rebuild_bias_factors(cur: Any) -> None:
    """Drop legacy ``bias_factors`` tables that lack the ``metric`` column."""
    cur.execute(
        """
        SELECT 1 FROM information_schema.tables
        WHERE table_schema = 'public' AND table_name = 'bias_factors'
        """
    )
    if cur.fetchone() is None:
        return
    cur.execute(
        """
        SELECT 1 FROM information_schema.columns
        WHERE table_schema = 'public'
          AND table_name = 'bias_factors'
          AND column_name = 'metric'
        """
    )
    if cur.fetchone() is not None:
        return
    cur.execute("DROP TABLE bias_factors CASCADE")


def ensure_schema_sql() -> str:
    """Return the translated schema SQL (postgres dialect).

    Exposed for the async backend, which needs to apply the same
    schema in an async context. The translation is the same as
    :func:`_ensure_schema` performs; the caller is responsible for
    executing the SQL on their own connection.
    """
    return _translate_sqlite_to_postgres(_SCHEMA_PATH.read_text(encoding="utf-8"))


def connect(url: str) -> psycopg.Connection[Any]:
    """Return a configured PostgreSQL connection with the schema applied.

    Args:
        url: A ``postgresql://`` or ``postgres://`` connection URL.  All
            components (host, port, database, user, password) are passed
            through to ``psycopg.connect``.

    Returns:
        A ready-to-use ``psycopg.Connection`` whose rows are plain dicts
        (``row_factory=dict_row``) supporting ``row['column']`` access.
    """
    conn = psycopg.connect(url, row_factory=psycopg.rows.dict_row)
    _ensure_schema(conn)
    return conn
