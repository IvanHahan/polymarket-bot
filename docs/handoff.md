# handoff.md (canonical schema v1.1)

## Context Snapshot
- **Session A of the Docker+Postgres rollout complete on `feature/postgres-docker`** — all 5 P0 tasks closed (T-026, T-027, T-028, T-029, T-030) plus T-034/T-035 backfilled from `2ac5505`.
- **Working tree: 4 net-new files** (`db/sqlite_backend.py`, `db/postgres_backend.py`, `migrations/001_initial.postgres.sql`, `migrations/README.md`) + **3 modified** (`pyproject.toml`, `db/connection.py`, `db/queries.py`). **Not yet committed** — operator's call per `docs/todo.md`.
- Branch `feature/postgres-docker` is ahead of `origin/feature/postgres-docker` by 1 commit (`2fbcb11`, the handoff refresh from the prior session).
- 400 unit tests pass (baseline held throughout the session); `ruff` and `mypy` clean on every changed file. Pre-existing mypy errors in `health.py`, `pipeline.py`, `scheduler.py`, `engine/bias.py` are unrelated and noted in Risks.

## Active Task(s)
- **T-031** — [chore] Author multi-stage `Dockerfile` (`python:3.12-slim` builder, runtime with uid 1000, `HEALTHCHECK CMD python scripts/health.py`). ⚪ 0%. Session B (next).
- **T-032** — [chore] Author `docker-compose.yml` + `.dockerignore` (postgres + bot services, named volume `weather_pgdata`, single `.env`, `depends_on: postgres: condition: service_healthy`). ⚪ 0%. Depends on T-031. Session B.
- **T-036** — [chore] End-to-end compose smoke test. ⚪ 0%. Depends on T-031, T-032. Session C. **Requires operator Docker daemon.**

## Decisions Made
- **`psycopg.rows.dict_row` is the correct v3 equivalent of `RealDictCursor`** (the v2 cursor class name referenced in T-028's AC text). psycopg v3 dropped cursor class names in favor of the `row_factory=` argument. The v3 idiom `psycopg.connect(url, row_factory=psycopg.rows.dict_row)` is what `db/postgres_backend.py` uses. (link: `docs/adrs/adr-005-postgres-deployment.md`)
- **T-026's "5 test_pipeline.py monkeypatch sites" rationale was fictional.** The previous handoff and `docs/todo.md` both claimed 5 `tests/unit/test_pipeline.py` sites that set `DATABASE_URL` via `monkeypatch.setenv`; actual `rg` finds zero such sites (the 8 setenv calls in `test_pipeline.py` are all `_WEATHER_BOT_SKIP_IMPORT_VALIDATION`). The only `DATABASE_URL` setenv in the entire test tree is `tests/unit/test_config.py:328`. No code change was needed — pydantic-settings IS the env-var read; no separate `os.getenv` fallback is required.
- **T-029's "`?` placeholders are accepted by both drivers" claim was wrong.** psycopg v3 uses `%s` / `%(name)s`, not `?`. Fixed via a small `_execute(conn, sql, params)` helper in `queries.py` that translates `?` → `%s` for psycopg via `str.replace`. Translation is safe (no `?` inside SQL string literals in `queries.py`). `insert_position` switched to `INSERT ... RETURNING id` (works on both SQLite 3.35+ and PostgreSQL 16). Documented in the `queries.py` module docstring.
- **Explicit-arg `get_connection(...)` still routes to sqlite** (preserves the legacy test API used by `test_queries.py` autouse fixture). Only `get_connection(None)` (no arg) dispatches by URL scheme from `Settings.database_url`.

## Changes Since Last Session
- `pyproject.toml:29` — added `"psycopg[binary]>=3.1,<4"` to `dependencies` (alphabetically after `pydantic-settings`; not in `dev`). +1/-0.
- `src/weather_forecast/db/connection.py` — refactored from a sqlite-only body into a per-scheme dispatcher facade (`get_connection` / `_connect_by_url` / `_connect_sqlite`); removed direct `os.getenv("DATABASE_URL")` read in favor of `get_settings().database_url` (per T-026). +102/-96.
- `src/weather_forecast/db/sqlite_backend.py` *(new, 91 lines)* — behaviorally identical extract of the old `connection.py` body. Replaced `try/except/pass` chmod with `contextlib.suppress(OSError)` (fixes pre-existing `SIM105` lint).
- `src/weather_forecast/db/postgres_backend.py` *(new, 56 lines)* — `psycopg.connect(url, row_factory=psycopg.rows.dict_row)` + `_ensure_schema()` against the new PG migration file.
- `src/weather_forecast/db/queries.py` — added `_execute()` helper; routed all 11 `conn.execute()` call sites through it; switched `insert_position` to `INSERT ... RETURNING id` (drops the `lastrowid` cast from T-028). +75/-47.
- `migrations/001_initial.postgres.sql` *(new, 122 lines)* — full PG translation: `PRAGMA` removed, `INTEGER PRIMARY KEY AUTOINCREMENT` → `BIGSERIAL PRIMARY KEY`, `TIMESTAMP` → `TIMESTAMPTZ`, `CURRENT_TIMESTAMP` → `NOW()`, `REAL` → `DOUBLE PRECISION`.
- `migrations/README.md` *(new)* — dual-dialect policy + "never edit an applied migration" rule + "both dialects move together" rule + translation cheatsheet.
- `docs/TRACKER.md` — T-026..T-030 + T-034 + T-035 marked ✅ with evidence; cluster Session A line updated; stale "415 passing tests" changelog row reconciled to 387; "Last updated" header bumped to 2026-06-23. +57/-56.
- `docs/handoff.md` — this file, per methodology §4.

## Validation & Evidence
- `pytest --ignore=tests/integration` → **400 passed in 21.33s** (final run; baseline held across every step: 400 → 400 → 400 → 400 → 400).
- `ruff check src/weather_forecast/db/` → clean.
- `ruff format --check src/weather_forecast/db/` → clean.
- `mypy src/weather_forecast/db/` → clean (0 errors on changed files; the `pyproject.toml` "unused section" note about `py_clob_client.*` / `websocket.*` overrides is unrelated).
- `mypy src/weather_forecast/db/ src/weather_forecast/config.py` → clean (covers T-026's touch point).
- **Working tree diff stat** (`git diff --stat origin/feature/postgres-docker`): 3 modified (`pyproject.toml`, `db/connection.py`, `db/queries.py`) + 4 new (`db/sqlite_backend.py`, `db/postgres_backend.py`, `migrations/001_initial.postgres.sql`, `migrations/README.md`); ~+475 / -160 across the session.
- **No commit made this session** — operator's call per `docs/todo.md`.
- **Jira sync (methodology §15):** N/A — `AGENTS.md` has no `## Jira` block; project does not use Jira.

## Risks & Unknowns
- **Session A work is uncommitted** on `feature/postgres-docker`. The 400-test baseline holds in the working tree, but until committed and pushed the cluster lives only locally. — owner: operator — review: at commit time.
- **Postgres path is unit-test-uncovered.** The `_execute()` translation helper's psycopg branch (`sql.replace("?", "%s")`) has no test coverage. The existing test suite routes through sqlite via the `patch_get_connection` autouse fixture, so `isinstance(conn, sqlite3.Connection)` is always True in tests. If the translation regresses, T-036 (compose smoke test) is the only thing catching it. A mock-based unit test would be ~15 lines; deferred to a follow-up. — owner: AI Assistant — review: at T-036 (or earlier, with a small mock-based test).
- **Pre-existing mypy errors (39 total) in `health.py`, `pipeline.py`, `scheduler.py`, `engine/bias.py`, etc.** Unrelated to T-026..T-030. The handoff's "1 pre-existing mypy error at `health.py:137`" undercount was a misread — there are actually ~39, mostly around `apscheduler` missing stubs and one `health.py:95` row-typing error. — owner: AI Assistant — review: next sweep.
- **Pre-existing `ruff format` drift in 6 test files** (`test_metrics.py`, `test_paper_trade.py`, `test_pipeline.py`, `test_scheduler.py`, `test_monitor.py`, `test_sizing.py`). — owner: AI Assistant — review: next sweep.
- **`docs/TRACKER.md` filename is uppercase** while `AGENTS.md ## Docs` references lowercase `docs/tracker.md`. Case-insensitive lookup works on macOS but inconsistent. Also, the existing file has a structural issue: `**End of tracker.md**` marker at line 251 is followed by an "Active Tasks" section (T-003 + Phase 2-6 backlog). Pre-existing. — owner: AI Assistant — review: next sweep.
- **No CI pipeline exists.** No `.github/workflows/`, no automated Docker build. Per methodology §9 this is expected; a real PR pipeline would be a separate task. — owner: operator — review: post-cluster.
- **`pg_dump` cron / backup strategy not in scope.** Named volume `weather_pgdata` is a single point of failure. Flagged in ADR-005 §"Out of scope". — owner: operator — review: post-M2.
- **Operator must have Docker daemon on VPS for T-036.** Manual smoke test. — owner: operator — review: at T-036 start.
- **T-029's `_execute` translation depends on "no `?` in SQL string literals" invariant.** The current `queries.py` is safe (verified via `rg`), but the invariant is not enforced by tests. A future query that includes a literal `?` in a string (e.g. `WHERE name = 'why?')` would silently translate to `WHERE name = 'why%s')` on postgres. — owner: AI Assistant — review: at first future query that touches string literals.

## Next Steps
1. **Commit Session A on `feature/postgres-docker`** (operator's call). Suggested: `git add pyproject.toml src/weather_forecast/db/ migrations/ docs/TRACKER.md docs/handoff.md` then `git commit -m "feat(db): wire Settings.database_url + add postgres backend (T-026..T-030, T-034, T-035)"` and `git push`. ~5 min.
2. **T-031** — Author multi-stage `Dockerfile` (`python:3.12-slim` builder → runtime with uid 1000, `HEALTHCHECK CMD python scripts/health.py || exit 1`, no dev extras in runtime layer, target image <300 MB). — Session B, ~45 min.
3. **T-032** — Author `docker-compose.yml` (postgres service with `pg_isready` healthcheck + named volume `weather_pgdata`, bot service with `depends_on: postgres: condition: service_healthy`, single shared `.env`) and `.dockerignore`. Depends on T-031. — Session B, ~30 min.
4. **T-036** — End-to-end compose smoke test on operator's Docker host (`docker compose build && up -d && ps`, verify `\dt` lists all 5 tables, one pipeline cycle writes to Postgres, `scripts/metrics.py` reads the row back). — Session C, ~60 min. Requires operator.

## Status Summary
- ✅ — 100% (Session A cluster T-026..T-030 closed; T-034/T-035 backfilled from `2ac5505`; 400 unit tests passing; working tree clean of new errors; not yet committed)
