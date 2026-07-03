# todo.md — Next slice: T-039 (Gamma weather-market query)

**Session Date:** (next session)
**Branch:** `feature/postgres-docker` (T-038 landed; pending commit + push per operator)
**Session Goal:** The ADR-005 Postgres/Docker cluster is **complete** (T-026→T-036 ✅) and the
Gamma method-name bug is fixed (T-038 ✅). The remaining blocker for real pipeline output is
**T-039**: the Gamma `tag_slug=weather` query returns 100 markets but 0 are weather/temperature.
Investigate the correct query (or confirm seasonal market absence), so the pipeline discovers
real weather markets and writes `markets`/`trades` rows.

---

## Active Task for This Session

### T-039 — [bugfix] Gamma weather-market query returns non-weather markets

**From tracker.md (acceptance criteria):**
- `GammaClient.fetch_weather_markets()` returns markets whose questions are actually weather/temperature markets (currently 0/100 mention temperature/weather)
- One pipeline cycle discovers ≥1 weather market per active city (London/NY/Tokyo), OR the empty-market case is documented with evidence (e.g. weather markets are seasonal and genuinely absent)
- `markets` and `trades` rows populate on a dry-run cycle (when markets exist)
- Status: ⚠️ discovered, not started

**Investigation notes (carried from T-038 closure):**
- Current query: `GET https://gamma-api.polymarket.com/markets?tag_slug=weather&active=true&closed=false&limit=100` → 200, 100 markets, but **0/100 mention temperature** (sample: "New Rihanna Album before GTA VI?", "Will Jesus Christ return...", "Will bitcoin hit $1m..."). 99/100 parse to `city=None`.
- The `tag_slug=weather` filter appears **ineffective**; `question=<text>` is also ignored (same generic results for "temperature" and "Will it be").
- Three candidate root causes to distinguish:
  1. **Seasonal absence** — Polymarket weather markets may only exist certain months. If so, document with a dated snapshot + a scheduled re-check (the pipeline already handles the empty case gracefully).
  2. **Wrong endpoint/params** — the `/markets` endpoint may need a different tag/event slug, or weather markets live under `/events` or a different `tag_slug`.
  3. **Query param bug** — the params may be malformed (check `gamma.py::_build_params` + `WEATHER_MARKETS_ENDPOINT`).

**Pre-flight:**
- [ ] Commit + push T-038 (handoff Next Steps #1).
- [ ] Reproduce: `docker compose exec bot python -c "from weather_forecast.fetcher.gamma import GammaClient; c=GammaClient(min_liquidity=0); print(len(list(c.fetch_weather_markets(use_cache=False))))"`.
- [ ] Read `src/weather_forecast/fetcher/gamma.py` (`_build_params`, `WEATHER_MARKETS_ENDPOINT`, `DEFAULT_LIMIT`) + `tests/integration/test_gamma_api.py` (the integration test may already expect a real count).

**Expected progress this session:** T-039 resolved (fix or documented absence) — ~1–3 h.

---

## Session Priorities
- **P0 (must):** T-039 — restore real weather-market discovery.
- **Optional sweep (low priority):** pre-existing mypy errors (~39); `pipeline.py` TC001/F841; `metrics.py` SIM108; `TRACKER.md` casing + stray marker.

## Context
- **Last session (2026-07-03):** T-038 ✅ — `pipeline.py` method-name fix (`get_weather_markets`→`fetch_weather_markets`); contract regression test; 405 unit tests; verified live (Gamma API 200). Revealed T-039.
- **Cluster status:** ADR-005 fully done (T-026→T-036 ✅). The Postgres/Docker arc is closed.
- **Refs:** T-039 in `docs/TRACKER.md`; `src/weather_forecast/fetcher/gamma.py`; `tests/integration/test_gamma_api.py`.

## Success Criteria for This Session
- [ ] T-039: either real weather markets discovered (markets/trades rows written) OR seasonal absence documented with dated evidence.
- [ ] `docs/TRACKER.md` T-039 → ✅ with evidence.
- [ ] `docs/handoff.md` refreshed (§4).

## Time Boxing
- Reproduce + read gamma.py / integration test: 20 min
- Investigate Gamma API (try endpoints/params, check if weather markets exist now): 60–90 min
- Fix query OR document absence: 30 min
- Verify cycle + tracker + handoff + commit: 30 min
- **Total:** ~2.5–3 h (≤1 day).
