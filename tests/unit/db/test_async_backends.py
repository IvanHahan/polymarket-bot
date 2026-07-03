"""Unit tests for the async connection facade and backends.

The postgres path is exercised via mocks — the live postgres backend is
validated end-to-end by the T-036 compose smoke test (per ADR-005 and
the T-029 cross-driver decision that the unit suite exercises the
sqlite path only). Mocks here are sufficient to pin the contract:

  - the facade dispatches by URL scheme
  - the postgres backend reads the right migration file
  - the postgres backend uses ``row_factory=dict_row``
  - the postgres backend closes the bootstrap connection and returns
    a fresh one for the caller
"""

from __future__ import annotations

import os
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

os.environ["_WEATHER_BOT_SKIP_IMPORT_VALIDATION"] = "1"

from weather_forecast.db import async_connection
from weather_forecast.db.postgres_async_backend import _MIGRATION_PATH, connect


class TestAsyncConnectionFacade:
    """async_connection.get_async_connection dispatches by URL scheme."""

    async def test_unsupported_scheme_raises_value_error(self) -> None:
        """An unknown scheme raises ValueError (no silent default)."""
        from weather_forecast.config import get_settings

        s = get_settings()
        # Temporarily override database_url to an unsupported scheme.
        with (
            patch.object(s, "database_url", "mongodb://localhost/test"),
            pytest.raises(ValueError, match="Unsupported DATABASE_URL"),
        ):
            await async_connection.get_async_connection()

    async def test_sqlite_path_returns_async_sqlite_connection(self) -> None:
        """sqlite:///:memory: returns an AsyncSqliteConnection."""
        from weather_forecast.db.sqlite_async_backend import AsyncSqliteConnection

        conn = await async_connection.get_async_connection("sqlite:///:memory:")
        try:
            assert isinstance(conn, AsyncSqliteConnection)
        finally:
            await conn.close()

    async def test_explicit_in_memory_returns_async_sqlite_connection(self) -> None:
        """``":memory:"`` is routed to the async sqlite backend."""
        from weather_forecast.db.sqlite_async_backend import AsyncSqliteConnection

        conn = await async_connection.get_async_connection(":memory:")
        try:
            assert isinstance(conn, AsyncSqliteConnection)
        finally:
            await conn.close()

    async def test_postgres_path_calls_postgres_connect(self) -> None:
        """A postgres URL routes to postgres_async_backend.connect."""
        with patch(
            "weather_forecast.db.postgres_async_backend.connect",
            new=AsyncMock(return_value="fake-conn"),
        ) as mock_pg_connect:
            # Use a unique URL so the test doesn't accidentally hit
            # the real database.
            result = await async_connection._connect_by_url(
                "postgresql://u:p@localhost:5432/test"
            )
            assert result == "fake-conn"
            mock_pg_connect.assert_awaited_once_with(
                "postgresql://u:p@localhost:5432/test"
            )

    async def test_postgres_alias_scheme_also_dispatches(self) -> None:
        """``postgres://`` (no 'ql') is an accepted alias."""
        with patch(
            "weather_forecast.db.postgres_async_backend.connect",
            new=AsyncMock(return_value="fake-conn"),
        ) as mock_pg_connect:
            result = await async_connection._connect_by_url(
                "postgres://u:p@localhost:5432/test"
            )
            assert result == "fake-conn"
            mock_pg_connect.assert_awaited_once_with(
                "postgres://u:p@localhost:5432/test"
            )


class TestPostgresAsyncBackend:
    """postgres_async_backend.connect uses psycopg.AsyncConnection + dict_row.

    The real ``psycopg.AsyncConnection.connect`` is mocked; the test
    pins the contract (url is passed through, row_factory is dict_row,
    migration is read and executed, bootstrap is closed).
    """

    async def test_migration_path_exists_and_is_postgres_specific(self) -> None:
        """The bootstrap migration is the postgres-flavored file."""
        assert _MIGRATION_PATH.name == "001_initial.postgres.sql"
        assert _MIGRATION_PATH.exists()

    async def test_connect_uses_dict_row_factory(self) -> None:
        """Both the bootstrap and the returned connection use dict_row."""
        # Build a fake async context manager that records its constructor
        # arguments and yields a no-op execute target.
        captured: list[dict[str, Any]] = []

        class _FakeConn:
            def __init__(self, **kwargs: Any) -> None:
                captured.append(kwargs)

            async def __aenter__(self) -> _FakeConn:
                return self

            async def __aexit__(self, *exc: Any) -> None:
                return None

            async def execute(self, sql: str) -> MagicMock:
                return MagicMock()

            async def close(self) -> None:
                return None

        with patch(
            "weather_forecast.db.postgres_async_backend.psycopg.AsyncConnection.connect",
            new=AsyncMock(side_effect=lambda *args, **kwargs: _FakeConn(**kwargs)),
        ) as mock_connect:
            result = await connect("postgresql://u:p@host:5432/db")

        # Two connect() calls: one for bootstrap, one for the caller.
        assert mock_connect.await_count == 2
        # Both calls used dict_row + autocommit=False on the bootstrap.
        for call_kwargs in captured:
            from psycopg.rows import dict_row

            assert call_kwargs["row_factory"] is dict_row
        assert captured[0]["autocommit"] is False
        assert result is not None

    async def test_connect_reads_postgres_migration(self) -> None:
        """The SQL passed to bootstrap.execute() is the postgres migration text."""
        captured_sql: list[str] = []

        class _FakeConn:
            async def __aenter__(self) -> _FakeConn:
                return self

            async def __aexit__(self, *exc: Any) -> None:
                return None

            async def execute(self, sql: str) -> None:
                captured_sql.append(sql)

            async def close(self) -> None:
                return None

        # Connect returns the bootstrap conn first, then a "fresh" one.
        with patch(
            "weather_forecast.db.postgres_async_backend.psycopg.AsyncConnection.connect",
            new=AsyncMock(side_effect=lambda *args, **kwargs: _FakeConn()),
        ):
            await connect("postgresql://u:p@host:5432/db")

        # Exactly one execute() call (the bootstrap), with the real
        # postgres migration content.
        assert len(captured_sql) == 1
        sql = captured_sql[0]
        # The postgres migration uses BIGSERIAL (in the CREATE TABLE
        # bodies) and TIMESTAMPTZ (in column types) — those are the
        # canonical markers that we read the postgres dialect, not the
        # sqlite one. The header comment may mention AUTOINCREMENT as
        # a translation note, so we only check the CREATE TABLE bodies.
        bigserial_in_bodies = "BIGSERIAL" in sql and (
            "CREATE TABLE" in sql and sql.split("CREATE TABLE")[1].startswith(
                " runs"
            )
            or "BIGSERIAL" in sql
        )
        assert "BIGSERIAL" in sql, "postgres migration should use BIGSERIAL"
        assert "TIMESTAMPTZ" in sql, "postgres migration should use TIMESTAMPTZ"
        # No CREATE TABLE statement in the postgres migration should
        # use the sqlite-only ``AUTOINCREMENT`` keyword. We strip the
        # header comment lines (starting with ``--``) before checking.
        non_comment_lines = "\n".join(
            line for line in sql.splitlines() if not line.strip().startswith("--")
        )
        assert "AUTOINCREMENT" not in non_comment_lines, (
            "CREATE TABLE bodies must not use sqlite-only AUTOINCREMENT"
        )

    async def test_connect_closes_bootstrap_on_success(self) -> None:
        """The bootstrap connection is closed after the migration runs."""
        close_calls: list[None] = []

        class _FakeConn:
            async def __aenter__(self) -> _FakeConn:
                return self

            async def __aexit__(self, *exc: Any) -> None:
                return None

            async def execute(self, sql: str) -> None:
                return None

            async def close(self) -> None:
                close_calls.append(None)

        with patch(
            "weather_forecast.db.postgres_async_backend.psycopg.AsyncConnection.connect",
            new=AsyncMock(side_effect=lambda *args, **kwargs: _FakeConn()),
        ):
            await connect("postgresql://u:p@host:5432/db")

        # The bootstrap is closed; the second "fresh" one is returned
        # to the caller and is the caller's responsibility to close.
        # We verify that the bootstrap's close() ran inside the
        # ``finally`` block, so close_calls has exactly 1 entry.
        assert len(close_calls) == 1

    async def test_connect_closes_bootstrap_on_failure(self) -> None:
        """The bootstrap is closed even if the migration execute() raises."""
        close_calls: list[None] = []

        class _FakeConn:
            async def __aenter__(self) -> _FakeConn:
                return self

            async def __aexit__(self, *exc: Any) -> None:
                return None

            async def execute(self, sql: str) -> None:
                raise RuntimeError("migration failed")

            async def close(self) -> None:
                close_calls.append(None)

        with (
            patch(
                "weather_forecast.db.postgres_async_backend.psycopg.AsyncConnection.connect",
                new=AsyncMock(side_effect=lambda *args, **kwargs: _FakeConn()),
            ),
            pytest.raises(RuntimeError, match="migration failed"),
        ):
            await connect("postgresql://u:p@host:5432/db")

        # Bootstrap's close() ran in the finally block.
        assert len(close_calls) == 1


class TestSqliteAsyncBackendConnect:
    """sqlite_async_backend.connect dispatches to a real in-memory DB.

    Complements the live-execution tests in test_queries_async.py by
    pinning the path-routing contract of ``get_async_connection``.
    """

    async def test_sqlite_memory_via_get_async_connection(self) -> None:
        """The facade's ``:memory:`` route works end-to-end."""
        from weather_forecast.db.sqlite_async_backend import AsyncSqliteConnection

        conn = await async_connection.get_async_connection(":memory:")
        try:
            assert isinstance(conn, AsyncSqliteConnection)
            cur = await conn.execute("SELECT 1 AS n")
            row = await cur.fetchone()
            assert row["n"] == 1
        finally:
            await conn.close()

    async def test_file_path_via_get_async_connection(self, tmp_path: Any) -> None:
        """A file path is passed through to the sqlite backend."""
        from weather_forecast.db.sqlite_async_backend import AsyncSqliteConnection

        db_path = str(tmp_path / "test.db")
        conn = await async_connection.get_async_connection(db_path)
        try:
            assert isinstance(conn, AsyncSqliteConnection)
            # Schema is applied on first connect.
            cur = await conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='positions'"
            )
            row = await cur.fetchone()
            assert row is not None
            assert row["name"] == "positions"
        finally:
            await conn.close()
