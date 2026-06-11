# todo.md

**Session Date:** Next session after 2026-06-11
**Time Budget:** 4-6 hours
**Session Goal:** Execute Session A of the Docker+Postgres rollout — T-026 through T-030, on a new `feature/postgres-docker` branch off `fix/cli-entry-point`'s current tip. **T-037 (private_key optional) is pre-flight** — must be done first, before the bot can be smoke-tested against Postgres.

---

## Purpose

Session-specific subset of `tracker.md` for the next session. The previous session (2026-06-11) shipped the plan: ADR-005 is written, tracker T-026..T-037 are added, scope/design docs are updated, AGENTS.md is bootstrapped. This todo picks up from there with a strict backend-refactor focus: **no behavior change, all 392 unit tests stay green**.

---

## Active Tasks for This Session

### T-037 — [bugfix] Make `polymarket_private_key` optional in dry-run (PRE-FLIGHT)

**From tracker.md:**
- Acceptance criteria: see tracker. Key points: `Optional[str] = None`; `clob.py` raises `WalletNotConfiguredError` in live mode with no key; `health.py` reports wallet-key status; `.env.example` documents the key as live-only; `python -m weather_forecast` boots on a fresh clone with only `DRY_RUN=true` in `.env`.
- Status: ⚪ 0%

**Session-specific notes:**
- Surfaced during T-025 smoke test (2026-06-11). Blocks the operator from running the bot on a fresh checkout — directly contradicts the AGENTS.md convention "dry-run first" and the methodology §2 "Fail Safe" principle.
- Independent of the Postgres/Docker work; should land first so T-036's smoke test can actually run the bot.
- Estimated 1-2 hours including tests. Search `src/` for `polymarket_private_key` to find all consumers.

**Expected progress this session:**
- T-037 complete (60-120 min) — done before T-026 starts.

### T-026 — [refactor] Wire `Settings.database_url` as the single source of truth for DB connection

**From tracker.md:**
- Acceptance criteria:
  - `db/connection.py` reads `Settings.database_url` (not `os.getenv("DATABASE_URL")`) when computing the connection target
  - Env-var read retained as a fallback for the 5 test sites in `tests/unit/test_pipeline.py` that set `DATABASE_URL` directly via `monkeypatch.setenv`
  - All 392 existing unit tests pass unchanged
  - `ruff`/`mypy` clean
- Status: ⚪ 0%

**Session-specific notes:**
- Pre-flight: create `feature/postgres-docker` off `fix/cli-entry-point` (the current branch, which now includes T-025 + doc updates + ADR-005).
- `Settings.database_url` is at `src/weather_forecast/config.py:175`. The current consumer is `db/connection.py:_db_path_from_env()` which uses `os.getenv("DATABASE_URL")` directly.
- Decision: keep the env-var read in `_db_path_from_env()` as a fallback so the 5 `test_pipeline.py` sites that `monkeypatch.setenv("DATABASE_URL", ...)` continue to work. The primary read becomes `settings.database_url` from the imported `Settings` instance.
- Test: no new test required. Existing 392 must still pass.

**Expected progress this session:**
- T-026 complete (15-30 min).

### T-027 — [chore] Add `psycopg[binary]` runtime dependency

**From tracker.md:**
- Acceptance criteria:
  - `pyproject.toml` `dependencies` lists `psycopg[binary]>=3.1,<4`
  - `pip install -e ".[dev]"` succeeds
  - `pytest --ignore=tests/integration` still passes
- Status: ⚪ 0%

**Session-specific notes:**
- Pin `<4` to avoid surprises when v4 lands; v3 is the actively maintained line per ADR-005 §"Consequences".
- Add to `dependencies`, not `optional-dependencies.dev` — runtime needs it.
- Run `pip install -e ".[dev]"` after the edit; expect the install to fetch `psycopg` and friends (~10 MB).

**Expected progress this session:**
- T-027 complete (10-15 min).

### T-028 — [refactor] Split `db/connection.py` into per-driver backends

**From tracker.md:**
- Acceptance criteria:
  - `db/connection.py` is a public facade; new `db/sqlite_backend.py` (extracted, behaviorally identical) and `db/postgres_backend.py` (new, `psycopg` v3 + `RealDictCursor`)
  - `get_connection()` API unchanged; both backends return objects with attribute-style column access
  - Backend selected by URL scheme; unknown scheme raises `ValueError`
  - Both backends run their own migration in `_ensure_schema()`
  - 392 unit tests pass
  - `ruff`/`mypy` clean
- Status: ⚪ 0%

**Session-specific notes:**
- Highest-blast-radius task in Session A.
- Suggested layout: `db/connection.py` keeps `get_connection()` as the only public symbol; imports `_connect_sqlite` and `_connect_postgres` from the new backend modules. Backend is selected by parsing the URL prefix.
- The current `_ensure_schema` (lines 39-50) uses `executescript()` which is SQLite-only. SQLite backend keeps `executescript`; Postgres backend uses `cursor.execute()` in a loop or `conn.execute()` for each statement (Postgres doesn't have `executescript`).
- `db/__init__.py` re-exports `get_connection` from `db.connection` (already does, line 18) — no change needed.
- The `_set_permissions` (chmod 0o600) is SQLite-specific; postgres backend skips it (filesystem permissions are a Docker volume concern, not a DB connection concern).

**Expected progress this session:**
- T-028 complete (60-90 min).

### T-029 — [refactor] Audit and migrate `db/queries.py` to be driver-agnostic

**From tracker.md:**
- Acceptance criteria:
  - Documented list of SQLite-specific syntax found in `db/queries.py` (target: zero, except `?` placeholders which both drivers accept)
  - `cursor.lastrowid` usage replaced with `INSERT ... RETURNING id` where needed
  - All 9 query functions round-trip identically on both backends
  - At least one regression test per query function on the in-memory SQLite backend
  - 392 unit tests still pass
  - `ruff`/`mypy` clean
- Status: ⚪ 0%

**Session-specific notes:**
- Read `db/queries.py` end-to-end first; catalog every SQLite-specific construct (`?` placeholders, `lastrowid`, `executescript`, etc.). Most should already be portable.
- `INSERT ... RETURNING id` is standard SQL, supported by both SQLite 3.35+ (already required) and PostgreSQL.
- The 9 query functions: `insert_run`, `update_run_status`, `insert_forecast`, `insert_market` (?), `insert_trade`, `update_trade_status`, `insert_position`, `close_position`, `get_open_positions`, `get_recent_forecasts`, `get_trades_by_run`. Verify the count against the actual file.
- If it slips the 1-day budget, defer to a fourth micro-session. T-029 is the judgment-heavy task.

**Expected progress this session:**
- T-029 complete OR explicit deferral decision (60-120 min).

### T-030 — [chore] Author `migrations/001_initial.postgres.sql` + `migrations/README.md`

**From tracker.md:**
- Acceptance criteria:
  - `migrations/001_initial.postgres.sql` is a faithful translation: same 5 tables, same columns, same constraints
  - SQLite-specific syntax replaced: `PRAGMA` removed; `AUTOINCREMENT` → `BIGSERIAL`; `TIMESTAMP` → `TIMESTAMPTZ`; `CURRENT_TIMESTAMP` → `NOW()`; `REAL` → `DOUBLE PRECISION`
  - `migrations/README.md` documents which file applies to which backend
  - Postgres migration runs cleanly on `postgres:16-alpine` (verified in T-036)
- Status: ⚪ 0%

**Session-specific notes:**
- Mechanical translation; mostly find-and-replace with the table above.
- `CHECK` constraints (`status IN ('running', 'completed', 'failed')`) are standard SQL and work in both.
- The Postgres migration can be validated locally if `psql` is available, but full validation is T-036 (Docker smoke test). Aim for "compiles and is well-formed" at T-030 close.
- `migrations/README.md` is short — ~30 lines.

**Expected progress this session:**
- T-030 complete (45-60 min).

---

## Session Priorities

**Must complete (P0):**
- T-037 (pre-flight — without this, T-036's smoke test cannot actually run the bot)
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
- 2026-06-11: plan-mode session approved the 3-session Docker+Postgres rollout.
- 12 new tasks added to `docs/TRACKER.md` (T-026..T-037; T-037 re-added late in the session after the operator flagged that the pre-existing private_key bug had been dropped from the todo).
- ADR-005 written at `docs/adrs/adr-005-postgres-deployment.md`; `docs/design.md §8.5` references it.
- `docs/scope.md` and `docs/design.md §1.3` updated for the new policy.
- `docs/handoff.md` and `docs/todo.md` refreshed.
- All these doc updates are on `fix/cli-entry-point` (current branch) as uncommitted working-tree changes at the end of last session — they will be committed as part of Session A's pre-flight (or earlier if the operator prefers).

**Current blockers/dependencies:**
- **T-037 is the gating pre-flight.** Without it, `python -m weather_forecast` cannot boot on a fresh checkout, and T-036's smoke test cannot actually run the bot. Land T-037 first.
- No other blockers for Session A. T-026..T-030 are mechanically independent of T-031+ (containerize work).

**Environment notes:**
- Branch: `fix/cli-entry-point` (current). Will create `feature/postgres-docker` off it at Session A start.
- Working tree: clean (or has the doc bootstrap pending commit; verify with `git status` at start).
- `pip install -e ".[dev]"` is the install command; `pytest` is the test command (with `--ignore=tests/integration` for the network-bound skips).
- Network access: required to install `psycopg[binary]` wheels (PyPI). If the dev machine has no PyPI access, T-027 will fail — flag and decide.

---

## Success Criteria for This Session

By end of session, we should have:
- [ ] `feature/postgres-docker` branch created off `fix/cli-entry-point`
- [ ] T-037: `polymarket_private_key` optional; bot boots on fresh clone with `DRY_RUN=true`
- [ ] T-026: `Settings.database_url` wired; 392 tests pass
- [ ] T-027: `psycopg[binary]>=3.1,<4` added; install succeeds
- [ ] T-028: backend split complete; 392 tests pass
- [ ] T-029: queries.py audited; 392 tests pass (or explicit deferral)
- [ ] T-030: Postgres migration + README; visually inspected
- [ ] `docs/TRACKER.md` updated: T-026..T-030, T-037 marked ✅ with evidence
- [ ] `docs/handoff.md` Closing Report appended
- [ ] Fresh `docs/todo.md` for Session B (T-031, T-032, T-035)

If we don't complete everything:
- Minimum viable: T-037 + T-026 + T-027 + T-028 + T-030 (the architectural floor + the gating pre-flight). T-029 can slip.
- Branch is local; no push required.

---

## Time Boxing

- Pre-flight (branch + commit doc updates if not already): 10 min
- T-026: 20 min
- T-027: 15 min
- T-028: 75 min
- T-029: 90 min (judgment-heavy; budget for 60-120)
- T-030: 60 min
- Validation + handoff + todo refresh: 30 min
- Buffer: 30 min

## Time Boxing

- Pre-flight (branch + commit doc updates if not already): 10 min
- T-037: 90 min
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
- [ ] `git status` to confirm working tree state; commit the doc bootstrap from last session if not already committed
- [ ] Create `feature/postgres-docker` off the current tip
- [ ] Verify `pip install -e ".[dev]"` is working (sanity check before T-027)
- [ ] Read `docs/handoff.md` (this file's sibling) for full context
- [ ] Read `docs/adrs/adr-005-postgres-deployment.md` §"Decision" to remind yourself of the architectural floor
- [ ] Search `src/` for `polymarket_private_key` to find all consumers before starting T-037

**During session:**
- [ ] Run `pytest --ignore=tests/integration` after every code change; the 392 baseline must hold
- [ ] Run `ruff check . && ruff format --check .` and `mypy src` after every code change
- [ ] Update `docs/TRACKER.md` as each task flips to ✅
- [ ] Flag any new risks or decisions inline in `docs/handoff.md`

**After session:**
- [ ] Generate Closing Report (in `docs/handoff.md` per §4 schema)
- [ ] Update `docs/TRACKER.md` with status / evidence
- [ ] Commit and push (or leave local; operator's call)
- [ ] Create fresh `docs/todo.md` for Session B
