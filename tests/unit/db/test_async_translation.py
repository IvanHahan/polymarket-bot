"""Unit tests for the shared SQL placeholder translation helper.

Single source of truth for qmark -> pyformat and literal-% escaping.
Both the sync and async query layers depend on this module, so any
behavioural change is a cross-cutting change and must be tested here.
"""

from __future__ import annotations

import pytest

from weather_forecast.db._sql_translation import translate_sql


class TestTranslateSql:
    """translate_sql handles the four combinations of (qmark, percent)."""

    def test_qmark_only_no_params(self) -> None:
        """With no params, ``?`` -> ``%s`` and no ``%``-escaping is done.

        (No ``%``-escaping without params is the correct optimization:
        psycopg only treats ``%`` as the escape char when params are
        bound, so escaping is wasted work.)
        """
        assert translate_sql("SELECT ?", params_provided=False) == "SELECT %s"

    def test_qmark_only_with_params(self) -> None:
        """With params, ``?`` -> ``%s`` (no literal ``%`` in input)."""
        assert translate_sql("SELECT ?", params_provided=True) == "SELECT %s"

    def test_literal_percent_escaped_only_with_params(self) -> None:
        """Literal ``%`` in a LIKE pattern is escaped to ``%%`` only when params are bound.

        Mirrors the bug surfaced in T-036: ``LIKE 'failed%'`` must become
        ``LIKE 'failed%%'`` for psycopg, but stay ``LIKE 'failed%'`` for
        sqlite (which has no ``%`` escape).
        """
        sql = "SELECT * FROM trades WHERE status LIKE 'failed%'"
        assert translate_sql(sql, params_provided=False) == sql
        assert (
            translate_sql(sql, params_provided=True)
            == "SELECT * FROM trades WHERE status LIKE 'failed%%'"
        )

    def test_combined_qmark_and_percent(self) -> None:
        """Both ``?`` and literal ``%`` are handled, in the right order.

        Order matters: ``%`` is escaped first so the inserted ``%s``
        from the ``?`` translation is not itself doubled.
        """
        sql = "SELECT * FROM runs WHERE error_message LIKE 'oops%' AND id = ?"
        expected = "SELECT * FROM runs WHERE error_message LIKE 'oops%%' AND id = %s"
        assert translate_sql(sql, params_provided=True) == expected

    def test_empty_sql(self) -> None:
        """Empty string is a no-op."""
        assert translate_sql("", params_provided=False) == ""
        assert translate_sql("", params_provided=True) == ""

    def test_no_qmark_no_percent(self) -> None:
        """SQL with no placeholders is returned unchanged."""
        sql = "SELECT 1"
        assert translate_sql(sql, params_provided=False) == sql
        assert translate_sql(sql, params_provided=True) == sql

    def test_multiple_qmarks(self) -> None:
        """Each ``?`` is translated independently."""
        assert translate_sql("SELECT ?, ?, ?", params_provided=True) == "SELECT %s, %s, %s"

    def test_percent_does_not_appear_in_input_but_params_provided(self) -> None:
        """A query with ``?`` but no literal ``%`` is unaffected by the % escape pass.

        The escape pass is ``.replace('%', '%%')`` followed by
        ``.replace('?', '%s')``. If there are no ``%`` in the input,
        the only effect is the ``?`` -> ``%s`` translation. This test
        pins the absence of a double-replace bug.
        """
        sql = "INSERT INTO runs (id, status) VALUES (?, ?)"
        assert (
            translate_sql(sql, params_provided=True)
            == "INSERT INTO runs (id, status) VALUES (%s, %s)"
        )


@pytest.mark.parametrize(
    ("sql", "params_provided", "expected"),
    [
        ("", False, ""),
        ("", True, ""),
        ("SELECT 1", False, "SELECT 1"),
        ("SELECT 1", True, "SELECT 1"),
        ("SELECT ?", False, "SELECT %s"),
        ("SELECT ?", True, "SELECT %s"),
        ("A LIKE 'x%'", True, "A LIKE 'x%%'"),
        ("A LIKE 'x%'", False, "A LIKE 'x%'"),
    ],
)
def test_translate_sql_table(sql: str, params_provided: bool, expected: str) -> None:
    """Table-driven coverage of the (sql, params_provided) -> str mapping."""
    assert translate_sql(sql, params_provided=params_provided) == expected
