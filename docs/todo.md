# todo.md — T-039 completed; next steps operator's call

**Session Date:** 2026-07-03
**Branch:** `feature/postgres-docker` (T-038/T-039 landed; pending commit + push per operator)
**Session Goal:** T-039 — fix the Gamma weather-market query so the pipeline discovers real weather markets and writes `markets`/`trades` rows. **DONE.**

---

## Completed This Session

### T-039 — [bugfix] Gamma weather-market query returns non-weather markets

**Status:** ✅ Closed 2026-07-03

**Root cause:**
1. `/markets?tag_slug=weather` is broken — `tag_slug` is ignored and returns generic active markets.
2. The parser did not match the real Polymarket sub-market question format (`"Will the highest temperature in X be N°C ...?"`).
3. `_parse_market` had a latent field-mapping bug: it read `outcomePrices` for `token_ids` instead of `clobTokenIds`, and the live API returns list fields as JSON-encoded strings.

**Fixes applied:**
- `src/weather_forecast/fetcher/gamma.py`: endpoint changed to `/events`, event sub-markets unfolded; `_parse_market` now reads `clobTokenIds` and parses JSON-encoded string arrays; empty `condition_id` markets are skipped.
- `src/weather_forecast/models/market.py`: added regex patterns for the real `be N°C` / `be N°C or below/above` format.
- `src/weather_forecast/db/queries.py`: added `insert_market` and exported it from `db/__init__.py`.
- `src/weather_forecast/pipeline.py`: persists discovered markets with `insert_market`; fixes trade-side mapping (`BUY_YES` → `BUY`, `BUY_NO` → `SELL`).
- `tests/unit/fetcher/test_gamma.py`, `tests/unit/db/test_queries.py`, `tests/unit/test_pipeline.py`: updated fixtures/mocks and added regression coverage for the new behavior.

**Verification:**
- 410 unit tests pass.
- Live Docker run: `docker compose exec bot python scripts/run_once.py` → 3 cities, 8 signals, 8 trades; 41 `markets` rows (22 London + 19 Tokyo) and 4 `trades` rows (BUY/dry_run) written to PostgreSQL.
- New York markets are discovered but are Fahrenheit threshold markets (e.g., "97°F or below"), not the Celsius bucket format the current model uses; they are skipped for persistence/trading. Documented in `docs/TRACKER.md`.

---

## Next Steps (operator's call)

1. **Commit + push T-038 + T-039** on `feature/postgres-docker`. Suggested:
   ```bash
   git add -A
   git commit -m "fix(fetcher): discover real weather markets via Gamma /events (T-039)"
   git push
   ```
   (Optionally split T-038 and T-039 into two commits; T-039 depends on T-038's method-name fix.)
2. **T-020** — Live micro-trading mode: enable `DRY_RUN=false` only after operator is satisfied with dry-run signals and paper trading.
3. **Optional:** add Fahrenheit threshold parsing for New York markets if desired (new task, out of T-039 scope).
4. **Optional sweep:** pre-existing mypy/lint debt (`pipeline.py` TC001/F841, `metrics.py` SIM108, ~39 mypy errors). Low priority.

---

## Context

- **T-038** ✅ — `pipeline.py` method-name fix (`get_weather_markets` → `fetch_weather_markets`).
- **T-039** ✅ — Gamma query/content fix (`/markets` → `/events`, parser fix, `insert_market`, trade-side mapping).
- **ADR-005 Docker+Postgres cluster** ✅ complete; pipeline now writes to PostgreSQL end-to-end.
- **Validation:** 410 unit tests; `ruff`/`ruff format` clean on changed files except pre-existing `pipeline.py` F841/TC001 and `test_pipeline.py` I001; `mypy` changed source files clean except pre-existing `market.py` line 57/118.
