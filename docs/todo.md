# todo.md — Post-cluster: T-038 (Gamma market discovery)

**Session Date:** (next session)
**Branch:** `feature/postgres-docker` (Session C landed; pending commit + push per operator)
**Session Goal:** The Docker+Postgres cluster (ADR-005) is **complete** (T-026..T-036 all ✅).
The smoke test surfaced a pre-existing, unrelated bug: the Gamma fetcher is missing the
method the pipeline calls (`get_weather_markets`), so every cycle logs "Market discovery
failed" and produces 0 markets/trades. **T-038** fixes that — it's the next thing blocking
real end-to-end value (and T-020 live trading).

---

## Active Task for This Session

### T-038 — [bugfix] Gamma client `get_weather_markets` missing

**From tracker.md (acceptance criteria):**
- `fetcher/gamma.py` exposes the method `pipeline.py` calls (currently `'GammaClient' object has no attribute 'get_weather_markets'`)
- One pipeline cycle discovers ≥1 weather market per active city (or documents the empty-market case)
- `markets` and `trades` rows populate on a dry-run cycle
- Status: ⚠️ discovered, not started

**Pre-flight:**
- [ ] Commit + push Session C (handoff Next Steps #1) if not already done.
- [ ] Reproduce locally: `docker compose exec bot python scripts/run_once.py` → confirm the `Market discovery failed for {city}: 'GammaClient' object has no attribute 'get_weather_markets'` lines (3 cities).
- [ ] Read `src/weather_forecast/fetcher/gamma.py` to see what method(s) exist vs what `pipeline.py` calls (`grep -n 'get_weather_markets\|gamma\.' src/weather_forecast/pipeline.py`).

**Investigation notes:**
- The error is a method-name/API mismatch, **not** a network or Postgres issue. Either the method was renamed/never implemented, or the pipeline calls a method that doesn't exist on `GammaClient`.
- Gamma API itself is reachable (the smoke test's other API calls — Open-Meteo, CLOB — returned 200; Gamma discovery failed before/at the method call).
- Likely a small fix: add/rename the method on `GammaClient`, or fix the call site in `pipeline.py`. Check the unit tests in `tests/unit/fetcher/test_gamma.py` — they may already test a differently-named method (test/code drift).

**Expected progress this session:** T-038 complete (~1–2 h).

---

## Session Priorities
- **P0 (must):** T-038 — restore market discovery so the pipeline produces trades.
- **P1 (should):** re-run the T-036 smoke cycle end-to-end and confirm `markets`/`trades` rows appear.
- **Optional sweep (low priority):** pre-existing mypy errors (~39, incl. `engine/bias.py:94-96`); `TRACKER.md` uppercase casing + stray `**End of tracker.md**` marker; 2 pre-existing `SIM108` nits in `scripts/metrics.py`.

## Context
- **Last session (Session C, 2026-07-02):** T-036 ✅ — full compose stack validated against real Postgres. Surfaced + fixed 3 cross-driver DB bugs (centralized in `queries._execute`: `?`→`%s` translation adoption in bias/metrics/paper_trade; `row[0]`→dict-safe; literal `%`→`%%` escaping). 404 unit tests. New `scripts/run_once.py`. Evidence in `docs/evidence/t-036-compose-smoke.md`.
- **Cluster status:** T-026..T-036 all ✅. The Postgres/Docker arc is done.
- **Refs:** ADR-005, T-038 in `docs/TRACKER.md`, `docs/evidence/t-036-compose-smoke.md` ("Bugs found" #4).

## Success Criteria for This Session
- [ ] T-038: pipeline discovers markets; `markets` (and ideally `trades`) rows written on a dry-run cycle.
- [ ] `docs/TRACKER.md` T-038 → ✅ with evidence.
- [ ] `docs/handoff.md` refreshed (§4).

## Time Boxing
- Reproduce + read gamma.py / pipeline.py: 20 min
- Fix (add/rename method or fix call site): 30–60 min
- Re-run smoke cycle + verify rows: 20 min
- Tracker + handoff + commit: 25 min
- **Total:** ~2 h (≤1 day).
