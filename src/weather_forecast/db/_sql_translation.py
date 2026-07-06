"""SQL placeholder translation for cross-driver portability.

Both the sync and async query layers in this package use the same
placeholder convention (qmark ``?``) and rely on this module to translate
to psycopg's pyformat ``%s`` and escape the literal ``%`` that psycopg
treats as a placeholder prefix.

Single source of truth: any future change to placeholder handling touches
this file only.

See also:
    - :mod:`weather_forecast.db.queries` (sync path)
    - :mod:`weather_forecast.db.queries_async` (async path)
    - :mod:`weather_forecast.db.schema` (single schema file, dialect-translated in-place)
"""

from __future__ import annotations


def translate_sql(sql: str, *, params_provided: bool) -> str:
    """Translate qmark SQL to psycopg pyformat, escaping literal ``%`` as needed.

    Args:
        sql: SQL with qmark (``?``) placeholders.
        params_provided: Whether the caller will pass parameters. When
            ``False``, no ``%``-escaping is needed (psycopg only treats
            ``%`` as the escape character when params are bound). When
            ``True``, a literal ``%`` in the SQL (e.g. a ``LIKE 'failed%'``
            pattern) is doubled to ``%%`` first, *then* ``?`` is replaced
            with ``%s`` — the order matters so the inserted ``%s`` is not
            itself doubled.

    Returns:
        The SQL string, ready for the target driver. For sqlite the
        translation is a no-op for the ``?`` (sqlite uses qmark
        natively); for psycop, ``?`` becomes ``%s``.
    """
    if not params_provided:
        return sql.replace("?", "%s")
    return sql.replace("%", "%%").replace("?", "%s")


__all__ = ["translate_sql"]
