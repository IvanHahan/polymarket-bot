# Migrations

This directory holds versioned SQL schema files. The project uses **two parallel
migration tracks** because the bot's test suite runs on SQLite while production
runs on PostgreSQL (per `docs/adrs/adr-005-postgres-deployment.md`).

## File naming

| File | Backend | Source-of-truth for |
|------|---------|---------------------|
| `001_initial.sql` | SQLite | Unit tests, local development |
| `001_initial.postgres.sql` | PostgreSQL 16 | Production (Docker Compose) |

The two files share the **same version number** (`001`) because they describe
the same logical migration. The `.postgres.sql` suffix is the only difference.

## Which file applies to which backend

| Backend | File | Loaded by (sync) | Loaded by (async) |
|---------|------|------------------|------------------|
| `sqlite:///...` (and `:memory:`) | `001_initial.sql` | `db/sqlite_backend.py::_ensure_schema` | `db/sqlite_async_backend.py::_ensure_schema` |
| `postgresql://...` / `postgres://...` | `001_initial.postgres.sql` | `db/postgres_backend.py::_ensure_schema` | `db/postgres_async_backend.py::connect` |

The backend is selected by URL scheme in `db/connection.py::get_connection`.
The `database_url` setting is read from `Settings.database_url` (which
inherits `DATABASE_URL` from the environment, `.env`, or `config/default.yaml`).

## Rules

1. **Never edit an applied migration.** If a migration has already run
   against a real database, treat the file as immutable historical record.
   To change the schema, write a new migration (`002_…`).
2. **Both dialects move together.** Any new migration **must** add a
   `.postgres.sql` sibling in the same commit, unless the change is
   deliberately SQLite-only (rare — discuss in the PR first). This
   rule extends to the **async** SQL layer: if a migration adds or
   changes a column, ``db/queries.py`` (sync) and
   ``db/queries_async.py`` (async) must both be updated in the same
   commit, and the placeholder-translation contract (qmark `?` → `?` for
   sqlite, `?` → `%s` with literal-`%` escaping for psycopg) must hold in
   both — see ``db/_sql_translation.py`` for the shared helper.
3. **Tests verify the SQLite side.** The unit suite exercises
   `001_initial.sql` via `tests/unit/db/test_queries.py`. The PostgreSQL
   migration is validated at T-036 (end-to-end compose smoke test) and is
   not exercised by the unit suite by design (per ADR-005 §"Alternatives E":
   no Postgres testcontainers).
4. **`IF NOT EXISTS` is mandatory.** Every `CREATE TABLE` and
   `CREATE INDEX` must use `IF NOT EXISTS` so re-running a migration on
   an already-bootstrapped database is a no-op.
5. **Translation cheatsheet** (SQLite → PostgreSQL):

   | SQLite | PostgreSQL |
   |--------|------------|
   | `PRAGMA foreign_keys = ON;` | *(remove — default in PG)* |
   | `INTEGER PRIMARY KEY AUTOINCREMENT` | `BIGSERIAL PRIMARY KEY` |
   | `TIMESTAMP` | `TIMESTAMPTZ` |
   | `DEFAULT CURRENT_TIMESTAMP` | `DEFAULT NOW()` |
   | `REAL` | `DOUBLE PRECISION` |
   | `INTEGER` (non-PK) | `INTEGER` *(alias for `INT4`)* |
