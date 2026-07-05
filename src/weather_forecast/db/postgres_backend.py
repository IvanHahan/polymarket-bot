"""PostgreSQL database backend (production via Docker Compose).

New in T-028. Uses ``psycopg`` v3 with ``dict_row`` so returned rows support
``row['column']`` access matching ``sqlite3.Row`` used by the test suite.

Loaded by ``db/connection.py::get_connection`` when the URL scheme is
``postgresql://`` or ``postgres://``.

Schema is applied from ``migrations/001_initial.postgres.sql`` on first
connection. See ``migrations/README.md`` for the dual-dialect policy.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import psycopg
import psycopg.rows

# Paths to the schema migrations relative to this file, applied in
# order on first connect. New migrations append to this tuple in
# lockstep with their sqlite-side siblings — see
# ``migrations/README.md`` rule 2.
_MIGRATION_PATHS: tuple[Path, ...] = (
    Path(__file__).parent.parent.parent.parent / "migrations" / "001_initial.postgres.sql",
    Path(__file__).parent.parent.parent.parent / "migrations" / "002_trade_fees.postgres.sql",
)


def _ensure_schema(conn: psycopg.Connection[Any]) -> None:
    """Execute the PostgreSQL migrations against *conn* in order.

    Safe to call repeatedly: every ``CREATE`` statement uses
    ``IF NOT EXISTS`` and the 002 migration uses ``ADD COLUMN IF NOT
    EXISTS`` so re-running on an already-bootstrapped database is a
    no-op.
    """
    with conn.cursor() as cur:
        for path in _MIGRATION_PATHS:
            if not path.exists():
                raise FileNotFoundError(f"Migration file not found: {path}")
            sql = path.read_text(encoding="utf-8")
            cur.execute(sql)
    conn.commit()


def connect(url: str) -> psycopg.Connection[Any]:
    """Return a configured PostgreSQL connection with the initial schema applied.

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
