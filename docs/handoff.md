# handoff.md (canonical schema v1.1)

## Context Snapshot
- Session A of the Docker+Postgres rollout in progress on `feature/postgres-docker` (already tracking `origin/feature/postgres-docker`).
- Pre-flight T-037 (private_key optional) shipped at commit `413a670` and pushed; **400 unit tests pass** (was 392, +8 new).
- Bot now boots cleanly on a fresh clone with only `DRY_RUN=true`; live mode without a key raises `WalletNotConfiguredError` at boot, not at first order.
- Coverage on T-037 changed lines ≥94% across `config.py` / `clob.py` / `health.py` / `trader/__init__.py`. `ruff` clean. `mypy` clean on the four changed source files (1 pre-existing error in `health.py:137` `check_open_meteo` is unrelated — verified by stashing T-037 changes and re-running).
- ADR-005 (Postgres via Docker Compose) accepted; doc updates in `docs/scope.md` § In Scope and `docs/design.md §1.3` already in place from commit `2ac5505`.
- Handoff has not been refreshed since the doc-bootstrap commit `2ac5505`; the stale "private_key still required" risk from that handoff is now closed.

## Active Task(s)
- **T-026** — [refactor] Wire `Settings.database_url` as the single source of truth for DB connection. First non-pre-flight task of Session A. ⚪ 0%.

## Decisions Made
- **T-037 landed on `feature/postgres-docker`** (not on a separate `fix/private-key-optional` branch). The previous handoff gave the option to fold T-037 into the same branch as Session A; we took it because the branch already existed and T-037 is the gating pre-flight.
- **`Settings.polymarket_private_key` is now `str | None = None`.** The `py-clob-client` SDK is only instantiated in live mode (`ClobClientWrapper.__init__` early-returns in dry-run with `self._client = None`). In live mode, a missing key raises `WalletNotConfiguredError` at construction time so misconfiguration surfaces at boot, not at first order.
- **`check_wallet_key()` is non-critical** in `health.py`: dry-run with no key is `ok` ("not configured, not required"); live with no key is `fail` ("required when DRY_RUN=false"). Rationale: a missing key in dry-run is the **default operator experience** and should not turn the overall health status from `ready` to `degraded`.
- **Test fixture `wrapper` now seeds `MockClob.return_value = MagicMock()`.** This keeps existing tests that use `wrapper._client` (e.g. rate-limit tests) running when the `ClobClient` constructor is patched. The new dry-run path uses `wrapper._client is None` directly.

## Changes Since Last Session
- T-037 commit `413a670` on `feature/postgres-docker` (pushed: `2ac5505..413a670`), 8 files, +306/-67:
  - `src/weather_forecast/config.py:165` — `polymarket_private_key: str = Field(min_length=1)` → `str | None = Field(default=None)`. +1/-1.
  - `src/weather_forecast/trader/clob.py` — added `WalletNotConfiguredError`; gated `__init__` on dry-run; live-mode path narrows with `assert self._client is not None` for mypy. +~30/-10.
  - `src/weather_forecast/trader/__init__.py` — exports `WalletNotConfiguredError`. +3/-1.
  - `src/weather_forecast/health.py` — new `check_wallet_key()` (non-critical); wired into `run_all_checks()`. +60/-1.
  - `.env.example:10` — `POLYMARKET_PRIVATE_KEY` line commented out; comment states "REQUIRED only when DRY_RUN=false". +3/-4.
  - `tests/unit/test_config.py:295-307` — replaced `test_required_env_var_missing` with `test_private_key_optional_in_dry_run` + `test_private_key_required_in_live_mode`. +15/-7.
  - `tests/unit/test_health.py` — added `TestCheckWalletKey` (5 cases); bumped `len(report.checks)` to 4 in `TestRunAllChecks::test_all_ok_returns_ready`. +70/-1.
  - `tests/unit/trader/test_clob.py` — renamed `test_init_creates_clob_client` → `…_in_live_mode`; added `test_init_skips_sdk_in_dry_run` + `test_init_raises_wallet_not_configured_in_live_mode`; replaced `test_dry_run_does_not_call_post_order` with `test_dry_run_does_not_instantiate_sdk`; updated `wrapper` fixture to seed `MockClob.return_value`. +60/-25.
- `docs/TRACKER.md` — T-037 moved to `## Completed Tasks` with evidence `413a670`; 2026-06-23 changelog row.
- `docs/handoff.md` — this file, per §4 schema.
- `docs/todo.md` — refreshed for Session A: T-026 → T-030 (T-029 flagged P1/may-slip).

## Validation & Evidence
- `pytest --ignore=tests/integration` → **400 passed in 21.38s**. T-037 baseline held with 8 new tests added.
- `pytest --ignore=tests/integration --cov=weather_forecast.config --cov=weather_forecast.trader.clob --cov=weather_forecast.trader --cov=weather_forecast.health`:
  - `config.py` **94%**, `trader/clob.py` **97%**, `health.py` **98%**, `trader/__init__.py` **100%**. All ≥80% §7 threshold.
- `ruff check` on the 4 changed source files → clean.
- `ruff format --check` on the 8 changed files → clean.
- `mypy` on the 4 changed source files → 1 pre-existing error at `health.py:137` (`check_open_meteo`, untouched by T-037).
- **Smoke test 1** (`DRY_RUN=true`, no key): `Settings()` loads with `polymarket_private_key=None`; `ClobClientWrapper()` initialises with `self._client = None`; `place_limit_order("tk", 0.25, 1.0, "BUY_YES")` returns `status="dry_run"`. ✓
- **Smoke test 2** (`DRY_RUN=false`, no key): `Settings()` loads; `ClobClientWrapper()` raises `WalletNotConfiguredError("polymarket_private_key is required when DRY_RUN=false")`. ✓
- Commit `413a670` pushed to `origin/feature/postgres-docker`.

## Risks & Unknowns
- **T-034 and T-035 are functionally done** (ADR-005 is written at `docs/adrs/adr-005-postgres-deployment.md`; `docs/design.md §8.5` references it; `docs/scope.md` and `docs/design.md §1.3` updated for Postgres/Compose per their acceptance criteria) but still show `⚪ 0%` in the cluster section. Tracker was not updated when commit `2ac5505` landed. — owner: AI Assistant — review: next sweep (mark ✅ with evidence `2ac5505`).
- **Pre-existing mypy error at `health.py:137`** (in `check_open_meteo`, not in code touched by T-037). — owner: AI Assistant — review: next sweep.
- **Pre-existing `ruff format` drift in 6 unrelated test files** (`tests/unit/scripts/test_metrics.py`, `test_paper_trade.py`, `test_pipeline.py`, `test_scheduler.py`, `test_monitor.py`, `test_sizing.py`); would reformat. T-037's 3 test files are now formatted clean. — owner: AI Assistant — review: next sweep.
- **Tracker claims "415 passing tests" in a stale 2026-05-24 changelog row**; actual baseline has been 392 since 2026-05-24 and is now 400. Stale row not yet reconciled. — owner: AI Assistant — review: next sweep.
- **`docs/TRACKER.md` filename is uppercase** while `AGENTS.md ## Docs` references lowercase `docs/tracker.md`. Case-insensitive lookup works on macOS but the inconsistency is confusing. — owner: AI Assistant — review: next sweep (rename or accept).
- **No CI pipeline exists.** No `.github/workflows/`, no automated Docker build. The methodology §9 lists this as expected; a real PR pipeline would be a separate task. — owner: operator — review: post-cluster.
- **`pg_dump` cron / backup strategy not in scope.** Named volume `weather_pgdata` is a single point of failure. Flagged in ADR-005 §"Out of scope". — owner: operator — review: post-M2.
- **Operator must have Docker daemon on VPS for T-036.** Manual smoke test. — owner: operator — review: at T-036 start.

## Next Steps
1. **T-026** — Wire `Settings.database_url` as the single source of truth in `src/weather_forecast/db/connection.py:22-36`; keep the `os.getenv("DATABASE_URL")` fallback for the 5 `tests/unit/test_pipeline.py` `monkeypatch.setenv` sites. Smallest, sets up the rest of Session A. ~20 min.
2. **T-027** — Add `psycopg[binary]>=3.1,<4` to `pyproject.toml` `dependencies` (not `dev`). Pin `<4` to avoid surprises when v4 lands. ~15 min.
3. **T-028** — Split `db/connection.py` into `db/connection.py` (facade) + `db/sqlite_backend.py` (extracted, behaviourally identical) + `db/postgres_backend.py` (new, `psycopg` v3 + `RealDictCursor`). Backend selected by URL scheme; unknown scheme raises `ValueError`. Both backends run their own migration in `_ensure_schema()`. Highest blast-radius; test suite is the safety net. ~75 min.
4. **T-029** (P1, may slip) — Audit `db/queries.py` for SQLite-specific syntax; replace `cursor.lastrowid` with `INSERT ... RETURNING id`; one regression test per query function on the in-memory SQLite backend. Judgment-heavy; if it slips, defer to a fourth micro-session. ~90 min.
5. **T-030** — Author `migrations/001_initial.postgres.sql` + `migrations/README.md`. Mechanical find-and-replace (`PRAGMA` removed; `AUTOINCREMENT` → `BIGSERIAL`; `TIMESTAMP` → `TIMESTAMPTZ`; `CURRENT_TIMESTAMP` → `NOW()`; `REAL` → `DOUBLE PRECISION`). ~60 min.

## Status Summary
- ✅ — 100% (T-037 closed; T-026..T-030 queued for Session A; no in-flight code work on `feature/postgres-docker`).
