# todo.md — T-059 / T-060a / T-060 complete

**Session Date:** 2026-07-05
**Branch:** `feature/bias-recalculation-job` (based on `feature/multi-leg-positions`)
**Session Goal:** Multi-leg position refactor (T-059), schema cleanup (T-060a), daily bias recalculation job (T-060). **All done.**

---

## Completed This Session

### T-059 — Multi-leg position refactor

**Status:** ✅ Committed `4df7041`

Replaced the `trades` table with `position_legs` — a proper child table of `positions`. Each position leg tracks one CLOB token/condition_id with its own entry price, exit price, direction (YES/NO), and size. The position lifecycle model was formalised (open → partial_filled → filled → closed). All 851 tests passed at commit time.

### T-060a — Drop unused tables (runs, forecasts, markets)

**Status:** ✅ Committed `459d9d6`

Analysis confirmed all three tables were write-only:
- `runs` — only used as a date-filter source in `metrics.py` (replaced by `positions.opened_at`)
- `forecasts` — pure logging, no consumer
- `markets` — `get_market_question` defined but never called in production code

12 files modified, 690 lines removed. Schema is now 3 tables (`bias_factors`, `positions`, `position_legs`).

### T-060 — Daily bias recalculation job

**Status:** ✅ Committed `5f2783e`

New `BiasRecalculationJob` runs at 03:00 UTC daily:
- Fetches 60 days of NOAA station data + Open-Meteo archive forecasts per city
- Calls `recalculate_bias_for_city` (already existed, was untriggered)
- Persists to `bias_factors` via existing upsert
- Per-city isolation (one failure → others continue)
- `fetch_historical_ensemble` is a new reusable component in `open_meteo.py`

**Verification:** 856 tests pass (835 baseline + 21 new, −15 deleted for dropped tables). mypy clean on new code. ruff clean on src/.

---

## Next Steps (operator's call)

1. **Merge chain**: `feature/bias-recalculation-job` → `feature/multi-leg-positions` → `main`.
2. **T-020 (live micro-trading)**: enable `DRY_RUN=false` after the bias job has completed at least one full cycle (populating `bias_factors`).
3. **Integration test for bias job**: a test that calls the real archive API once and verifies the DB update (requires dedicated test DB infrastructure).
4. **Pre-existing ruff debt**: 39 errors in test files (`SIM115`, `N806`, `PT011`, `B017`). A dedicated sweep after feature branches land.
5. **ADR for schema decisions**: T-060a dropped 3 tables (decision D1–D3 in handoff). If the operator wants this formally captured, an ADR can be written.
