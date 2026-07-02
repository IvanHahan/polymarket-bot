# T-036 — End-to-end Compose Smoke Test (Evidence)

**Task:** T-036 — [chore] End-to-end compose smoke test
**Date run:** 2026-07-02
**Operator host:** macOS, Docker Engine 29.4.3 / Compose v5.1.4
**Branch:** `feature/postgres-docker`
**Result:** ✅ **PASS** — all acceptance criteria met. The smoke test also surfaced and
fixed **three cross-driver bugs** in the DB read/write path (none were reachable by the
unit suite, which runs on SQLite — exactly the gap ADR-005 §"Alternatives E" accepted).

---

## Environment

- `.env` created from `.env.example` with a real `POSTGRES_PASSWORD` (`DRY_RUN=true`).
- Stack: `postgres` (`postgres:16-alpine`, volume `weather_pgdata`) + `bot` (image
  `weather-forecast:latest`, multi-stage `Dockerfile` from T-031).

## Acceptance criteria — results

| # | Criterion | Result |
|---|-----------|--------|
| 1 | `docker compose build` succeeds | ✅ image `weather-forecast:latest`, 501 MB |
| 2 | `docker compose up -d` boots both services | ✅ |
| 3 | `docker compose ps` shows both `(healthy)` within 60s | ✅ both `(healthy)` at ~52s (postgres `pg_isready`, bot `scripts/health.py`) |
| 4 | `\dt` lists all tables | ✅ **6 tables** (`runs`, `forecasts`, `markets`, `trades`, `positions`, `bias_factors`) — AC text said "5"; `bias_factors` is the 6th (added in T-007). Reconciled. |
| 5 | One pipeline cycle writes to Postgres | ✅ via `scripts/run_once.py` (new this session); run status `completed`; 6 `forecasts` rows written (London/NY/Tokyo × 2 days, ECMWF) |
| 6 | `scripts/metrics.py` reads the row back | ✅ full report rendered from Postgres ("Pipeline runs: 3, Forecasts recorded: 12") |
| 7 | `docker compose down` preserves volume | ✅ volume survived; on `up -d`, `runs=3` / `forecasts=12` still present |
| 8 | `docker compose down -v` re-bootstraps schema cleanly | ✅ volume removed; on `up -d`, 6 tables recreated, all counts 0 |

## Health check output (criterion 3 evidence)

`docker compose exec bot python scripts/health.py` → `"status": "ready"` with
`database: "Connected and SELECT 1 succeeded"`, `open_meteo: HTTP 200`,
`clob_api: HTTP 200`, `wallet_key: "not configured (dry-run mode, not required)"`.
This is the first proof the bot talks to **real Postgres** (connection facade +
`_ensure_schema` migration + query layer all working).

## Pipeline cycle (criterion 5 evidence)

```
$ docker compose exec bot python scripts/run_once.py
... Fetching forecasts for New York  -> Open-Meteo ECMWF/GFS HTTP 200
... Fetching forecasts for Tokyo     -> Open-Meteo ECMWF/GFS HTTP 200
... Pipeline run complete: 3 cities, 0 signals, 0 trades
```

`runs` row: status `completed`. `forecasts`: 6 rows (e.g. Tokyo/ECMWF 25.9 °C for
2026-07-03). `trades`=0 / `markets`=0 because of a **pre-existing, unrelated** Gamma
client bug (see "Bugs found" #4) — not a Postgres issue; per-city failure isolation
worked as designed.

---

## Bugs found by the smoke test (and fixed)

The unit suite runs on SQLite in-memory, so none of these were reachable before T-036.
All are the "Postgres path is unit-test-uncovered, only T-036 catches it" risk from the
prior handoffs, now realised and closed.

### 1. `engine/bias.py` — `?` placeholders bypassed the translator
4 direct `conn.execute("... WHERE city = ?")` sites bypassed `queries._execute()`.
psycopg raised `ProgrammingError: the query has 0 placeholders but 1 parameters`.
**Fix:** route all 4 through `_execute` (imported from the DB layer).

### 2. `scripts/metrics.py` + `scripts/paper_trade.py` — same bypass
Both scripts built `?`-placeholder SQL and called `conn.execute(sql, params)` directly.
**Fix:** route through `_execute` (same as #1).

### 3. `scripts/metrics.py::_query_scalar` — integer row indexing
`row[0]` works on `sqlite3.Row` but not psycopg's `dict_row` (dicts use string keys) →
`KeyError: 0`. **Fix:** `_query_scalar` returns `next(iter(row.values()))` for dict rows,
`row[0]` for sqlite rows.

### 4. `db/queries.py::_execute` — literal `%` not escaped (pyformat gotcha)
psycopg treats `%` as its placeholder prefix, so `WHERE status LIKE 'failed%'` raised
`only '%s', '%b', '%t' are allowed as placeholders, got '%''`. **Fix:** `_execute` now
escapes literal `%` → `%%` *before* translating `?` → `%s` (order matters). This
hardens all 24 call sites centrally. Regression tests added in
`tests/unit/db/test_queries.py::TestExecuteDriverTranslation` (3 cases: qmark
translation, literal-`%` escape, sqlite-path unchanged).

### Not fixed (pre-existing, out of T-036 scope) — tracked as T-038
- **`'GammaClient' object has no attribute 'get_weather_markets'`** — a method-name
  mismatch in the Gamma fetcher (`fetcher/gamma.py`) surfaces as "Market discovery
  failed" per city. It blocks `markets`/`trades` rows but is **not** a Postgres issue;
  the pipeline's per-city isolation logged it and completed. Filed as **T-038**.
- Pre-existing mypy errors in `engine/bias.py:94-96` (`compute_bias` typing) — unchanged
  by this session; flagged for the next tooling sweep.
- Pre-existing `SIM108` (if/else→ternary) in `scripts/metrics.py:317,322` — style;
  `--unsafe-fixes` declined to keep the diff focused.

## Validation

- `pytest --ignore=tests/integration` → **404 passed** (was 400 at session start; +4
  new `TestExecuteDriverTranslation` tests).
- `ruff check` / `ruff format --check` clean on all changed files (the 2 pre-existing
  `SIM108` in `metrics.py` excepted — documented above).
- Docker: build, `config`, `up`, `ps`, `exec` (psql + run_once + metrics), `down`,
  `down -v`, `up` — all behave per ACs.

## Files changed this session (T-036)

- `src/weather_forecast/db/queries.py` — `_execute` now escapes literal `%`; docstring
  + module docstring updated.
- `src/weather_forecast/engine/bias.py` — 4 query sites routed through `_execute`.
- `scripts/metrics.py` — routed through `_execute`; `_query_scalar` made dict-safe.
- `scripts/paper_trade.py` — routed through `_execute`.
- `scripts/run_once.py` *(new)* — one-shot pipeline runner (the AC's stated mechanism;
  mirrors `scripts/health.py`).
- `tests/unit/db/test_queries.py` — `TestExecuteDriverTranslation` (3 regression tests).
