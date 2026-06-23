# todo.md

**Session Date:** 2026-06-23
**Time Budget:** 4-6 hours
**Session Goal:** Resume Session A of the Docker+Postgres rollout — T-026 through T-030, on the same `feature/postgres-docker` branch where T-037 just landed (`413a670`). T-037 is the pre-flight and is already done; this session picks up the backend refactor with the test suite as the safety net.

---

## Purpose

Session-specific subset of `tracker.md` for the next session. The previous micro-session (2026-06-23) closed T-037 (private_key optional) at commit `413a670`. This todo continues the backend refactor with a strict no-behaviour-change focus: **all 400 unit tests stay green**.

---

## Active Tasks for This Session

### T-026 — [refactor] Wire `Settings.database_url` as the single source of truth for DB connection

**From tracker.md:**
- Acceptance criteria:
  - `db/connection.py` reads `Settings.database_url` (not `os.getenv("DATABASE_URL")`) when computing the connection target
  - Env-var read retained as a fallback for the 5 test sites in `tests/unit/test_pipeline.py` that set `DATABASE_URL` directly via `monkeypatch.setenv`
  - All 400 existing unit tests pass unchanged
  - `ruff`/`mypy` clean
- Status: ⚪ 0%

**Session-specific notes:**
- `Settings.database_url` is at `src/weather_forecast/config.py:175`. The current consumer is `db/connection.py:_db_path_from_env()` which uses `os.getenv("DATABASE_URL")` directly.
- Decision: keep the env-var read in `_db_path_from_env()` as a fallback so the 5 `test_pipeline.py` sites that `monkeypatch.setenv("DATABASE_URL", ...)` continue to work. The primary read becomes `settings.database_url` from the imported `Settings` instance.
- Test: no new test required. Existing 400 must still pass.
- Branch: stay on `feature/postgres-docker` (already current; T-037 was the only commit since `2ac5505`).

**Expected progress this session:**
- T-026 complete (15-30 min).

### T-027 — [chore] Add `psycopg[binary]` runtime dependency

**From tracker.md:**
- Acceptance criteria:
  - `pyproject.toml` `dependencies` lists `psycopg[binary]>=3.1,<4` (not in `dev` — runtime)
  - `pip install -e ".[dev]"` succeeds
  - `pytest --ignore=tests/integration` still passes (no behavior change)
- Status: ⚪ 0%

**Session-specific notes:**
- Pin `<4` to avoid surprises when v4 lands; v3 is the actively maintained line per ADR-005 §"Consequences".
- Add to `dependencies`, not `optional-dependencies.dev` — runtime needs it.
- Run `pip install -e ".[dev]"` after the edit; expect the install to fetch `psycopg` and friends (~10 MB).
- If the dev machine has no PyPI access, T-027 will fail — flag and decide.

**Expected progress this session:**
- T-027 complete (10-15 min).

### T-028 — [refactor] Split `db/connection.py` into per-driver backends

**From tracker.md:**
- Acceptance criteria:
  - New layout: `db/connection.py` (public facade), `db/sqlite_backend.py` (extracted, behaviorally identical), `db/postgres_backend.py` (new, uses `psycopg.connect` + `RealDictCursor`)
  - Public `get_connection()` API unchanged; returns objects with attribute-style column access (e.g. `row["col"]` or `row.col`) on both backends
  - Backend selected by URL scheme: `sqlite:///...` → sqlite; `postgresql://...` / `postgres://...` → postgres; unknown scheme raises `ValueError`
  - Both backends run their own migration in `_ensure_schema()` (sqlite: `migrations/001_initial.sql`; postgres: `migrations/001_initial.postgres.sql`)
  - All 400 existing unit tests pass unchanged
  - `ruff`/`mypy` clean
- Status: ⚪ 0%

**Session-specific notes:**
- Highest-blast-radius task in Session A.
- Suggested layout: `db/connection.py` keeps `get_connection()` as the only public symbol; imports `_connect_sqlite` and `_connect_postgres` from the new backend modules. Backend is selected by parsing the URL prefix.
- The current `_ensure_schema` (lines 39-50 of pre-T-028 `connection.py`) uses `executescript()` which is SQLite-only. SQLite backend keeps `executescript`; Postgres backend uses `cursor.execute()` in a loop or `conn.execute()` for each statement (Postgres doesn't have `executescript`).
- `db/__init__.py` re-exports `get_connection` from `db.connection` (already does) — no change needed.
- The `_set_permissions` (chmod 0o600) is SQLite-specific; postgres backend skips it (filesystem permissions are a Docker volume concern, not a DB connection concern).
- The 5 `test_pipeline.py` `monkeypatch.setenv("DATABASE_URL", ...)` sites use the existing `sqlite:///` prefix — they should keep working because the new connection.py retains the env-var fallback per T-026.

**Expected progress this session:**
- T-028 complete (60-90 min).

### T-029 — [refactor] Audit and migrate `db/queries.py` to be driver-agnostic

**From tracker.md:**
- Acceptance criteria:
  - Audit complete: documented list of SQLite-specific syntax found in `db/queries.py` (target: zero remaining, except `?` placeholders which both drivers accept)
  - `cursor.lastrowid` usage replaced with `INSERT ... RETURNING id` where needed
  - All query functions round-trip identically on both backends
  - At least one regression test per query function on the in-memory SQLite backend
  - All 400 existing unit tests still pass
  - `ruff`/`mypy` clean
- Status: ⚪ 0%

**Session-specific notes:**
- Read `db/queries.py` end-to-end first; catalog every SQLite-specific construct (`?` placeholders, `lastrowid`, `executescript`, etc.). Most should already be portable.
- `INSERT ... RETURNING id` is standard SQL, supported by both SQLite 3.35+ (already required) and PostgreSQL.
- The 9 query functions: `insert_run`, `update_run_status`, `insert_forecast`, `insert_market`, `insert_trade`, `update_trade_status`, `insert_position`, `close_position`, `get_open_positions`, `get_recent_forecasts`, `get_trades_by_run`. Verify the count against the actual file.
- **P1 — may slip.** If it slips the 1-day budget, defer to a fourth micro-session. T-029 is the judgment-heavy task.

**Expected progress this session:**
- T-029 complete OR explicit deferral decision (60-120 min).

### T-030 — [chore] Author `migrations/001_initial.postgres.sql` + `migrations/README.md`

**From tracker.md:**
- Acceptance criteria:
  - `migrations/001_initial.postgres.sql` is a faithful translation of `001_initial.sql`: same 5 tables (`runs`, `forecasts`, `markets`, `trades`, `positions`), same columns, same constraints
  - SQLite-specific syntax replaced: `PRAGMA foreign_keys = ON` removed (default in PG); `INTEGER PRIMARY KEY AUTOINCREMENT` → `BIGSERIAL PRIMARY KEY`; `TIMESTAMP` → `TIMESTAMPTZ`; `DEFAULT CURRENT_TIMESTAMP` → `DEFAULT NOW()`; `REAL` → `DOUBLE PRECISION`
  - `migrations/README.md` documents which file applies to which backend and the "never edit an applied migration" rule
  - Postgres migration runs cleanly on a fresh `postgres:16-alpine` container (verified in T-036)
- Status: ⚪ 0%

**Session-specific notes:**
- Mechanical translation; mostly find-and-replace with the table above.
- `CHECK` constraints (`status IN ('running', 'completed', 'failed')`) are standard SQL and work in both.
- The Postgres migration can be validated locally if `psql` is available, but full validation is T-036 (Docker smoke test). Aim for "compiles and is well-formed" at T-030 close.
- `migrations/README.md` is short — ~30 lines.
- T-030 is required by T-028 (the postgres backend calls into the migration in `_ensure_schema`).

**Expected progress this session:**
- T-030 complete (45-60 min).

---

## Session Priorities

**Must complete (P0):**
- T-026 (smallest, sets up the rest of Session A)
- T-027 (deps installed; enables T-028)
- T-028 (the actual backend split)
- T-030 (Postgres migration; needed by T-028's `_ensure_schema`)

**Should complete (P1):**
- T-029 (queries.py audit; high judgment, may slip)

**Could complete if time (P2):**
- (Nothing — these are all the Session A tasks.)

---

## Context for This Session

**What happened last session:**
- 2026-06-23: T-037 (private_key optional) closed on `feature/postgres-docker` @ `413a670`. 8 files, +306/-67. 400 unit tests pass (was 392, +8 new). Coverage on changed lines ≥94%. Bot now boots cleanly on a fresh clone with only `DRY_RUN=true`; live mode without a key raises `WalletNotConfiguredError` at boot.
- Handoff refreshed per methodology §4 schema; tracker T-037 moved to `## Completed Tasks` with evidence; T-034 and T-035 are functionally done (ADR-005 written, `docs/design.md §8.5` references it, scope/design updates in `2ac5505`) but still show `⚪ 0%` in the cluster — flagged in handoff `Risks & Unknowns` for next sweep.

**Current blockers/dependencies:**
- None. T-026..T-030 are mechanically independent of T-031+ (containerize work).
- T-028 depends on T-026 (the new `get_connection` uses `Settings.database_url`) and T-027 (`psycopg` must be installed). T-030 must be done alongside T-028 (postgres backend needs the migration).

**Environment notes:**
- Branch: `feature/postgres-docker` (current). Already tracks `origin/feature/postgres-docker`; last commit is `413a670`.
- Working tree: clean (T-037 is committed and pushed).
- `pip install -e ".[dev]"` is the install command; `pytest --ignore=tests/integration` is the test command.
- Network access: required to install `psycopg[binary]` wheels (PyPI) for T-027. If the dev machine has no PyPI access, flag and decide.

---

## Success Criteria for This Session

By end of session, we should have:
- [ ] T-026: `Settings.database_url` wired; 400 tests pass
- [ ] T-027: `psycopg[binary]>=3.1,<4` added; install succeeds
- [ ] T-028: backend split complete; 400 tests pass
- [ ] T-029: queries.py audited; 400 tests pass (or explicit deferral)
- [ ] T-030: Postgres migration + README; visually inspected
- [ ] `docs/TRACKER.md` updated: T-026..T-030 marked ✅ with evidence (or T-029 deferred with reason)
- [ ] `docs/handoff.md` Closing Report appended
- [ ] Fresh `docs/todo.md` for Session B (T-031, T-032, T-035)
- [ ] Branch pushed to `origin/feature/postgres-docker` (or left local; operator's call)

If we don't complete everything:
- Minimum viable: T-026 + T-027 + T-028 + T-030 (the architectural floor). T-029 can slip.

---

## Time Boxing

- T-026: 20 min
- T-027: 15 min
- T-028: 75 min
- T-029: 90 min (judgment-heavy; budget for 60-120)
- T-030: 60 min
- Validation + handoff + todo refresh: 30 min
- Buffer: 30 min

**Total:** ~5-6 hours. Comfortably ≤1 day.

---

## Notes & Reminders

**Before starting:**
- [ ] `git status` to confirm clean tree on `feature/postgres-docker`
- [ ] Verify `pip install -e ".[dev]"` is working (sanity check before T-027)
- [ ] Read `docs/handoff.md` (this file's sibling) for full context
- [ ] Read `docs/adrs/adr-005-postgres-deployment.md` §"Decision" to remind yourself of the architectural floor

**During session:**
- [ ] Run `pytest --ignore=tests/integration` after every code change; the 400 baseline must hold
- [ ] Run `ruff check . && ruff format --check .` and `mypy src` after every code change
- [ ] Update `docs/TRACKER.md` as each task flips to ✅
- [ ] Flag any new risks or decisions inline in `docs/handoff.md`

**After session:**
- [ ] Generate Closing Report (in `docs/handoff.md` per §4 schema)
- [ ] Update `docs/TRACKER.md` with status / evidence
- [ ] Commit and push (or leave local; operator's call)
- [ ] Create fresh `docs/todo.md` for Session B
