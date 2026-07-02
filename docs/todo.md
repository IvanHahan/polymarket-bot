# todo.md — Session C (Compose Smoke Test)

**Session Date:** (next session)
**Branch:** `feature/postgres-docker` (Session B landed; pending commit + push per operator)
**Session Goal:** T-036 — the first real end-to-end run of the Postgres + Docker Compose stack. Validates everything Session A/B built but couldn't test: the `_execute()` `?`→`%s` translation, the PG migration, `_MIGRATION_PATH` resolution, the compose healthcheck gating, and the bot actually writing to Postgres. **Requires operator Docker daemon + a real `.env`.**

---

## Active Task for This Session

### T-036 — [chore] End-to-end compose smoke test

**From tracker.md (acceptance criteria):**
- `docker compose build` succeeds
- `docker compose up -d` boots both services
- `docker compose ps` shows both as `(healthy)` within 60s
- `docker compose exec postgres psql -U bot -d weather -c "\dt"` lists all 5 tables (`runs`, `forecasts`, `markets`, `trades`, `positions`; note: tracker text says 5, the migration also has `bias_factors` = 6 — reconcile in evidence)
- One pipeline cycle runs against Postgres (via a `scripts/run_once.py` shim or a `--run-once` flag on `scheduler.main()`); a row is written to `runs` and one of `forecasts`/`trades`
- `docker compose exec bot python scripts/metrics.py` reads the row back
- `docker compose down` preserves volume; `docker compose down -v` re-bootstraps schema cleanly
- Output captured to `docs/evidence/t-036-compose-smoke.md`
- Status: ⚪ 0% (depends on T-031 ✅, T-032 ✅)

**Pre-flight (operator):**
- [ ] Commit + push Session B (handoff Next Steps #1) if not already done.
- [ ] `cp .env.example .env` and set a **real** `POSTGRES_PASSWORD` (replace `change-me`). Leave `DRY_RUN=true`.
- [ ] `mkdir -p data/forecasts && chown 1000:1000 data/forecasts` (so the non-root `app` container user can write the forecast cache; see handoff Risks).
- [ ] Confirm Docker daemon is running (`docker info`).

**Decisions to make before/during T-036:**
- **How to run one pipeline cycle.** The bot's `ENTRYPOINT` starts the long-running scheduler (next fire at 00:15/06:15/12:15/18:15 UTC). To trigger one cycle on demand, either:
  - (a) add a `scripts/run_once.py` shim (small; calls `pipeline.main()` or equivalent once and exits), OR
  - (b) add a `--run-once` flag to `scheduler.main()` / `cli.main()`.
  - AC text mentions both as options. (a) is lower-risk (no change to the scheduler's normal path). Decide with operator. **This is the one piece of real code work in Session C** — everything else is operational.
- **Table count reconciliation:** AC says "5 tables"; `migrations/001_initial.postgres.sql` defines 6 (`runs`, `forecasts`, `markets`, `trades`, `positions`, `bias_factors`). Record the actual `\dt` count in evidence and reconcile the AC text.

**Expected progress this session:** T-036 complete (~60–90 min, dominated by the `run_once` decision + first real PG write).

---

## Session Priorities
- **P0 (must):** T-036 smoke test captured to `docs/evidence/t-036-compose-smoke.md`.
- **P1 (should):** the `run_once` / `--run-once` mechanism (needed to satisfy the "one pipeline cycle" AC).
- **Not this session:** CI pipeline, `pg_dump` backup automation, live trading (T-020), pre-existing tooling-drift sweep.

## Context
- **Last session (Session B, 2026-07-02):** T-031 (`Dockerfile`, 502 MB) + T-032 (`docker-compose.yml` + `.dockerignore`) closed in working tree, pending commit. `.env.example` gained `POSTGRES_*` keys. T-031 image-size AC amended <300→<650 MB (operator-approved; scipy/numpy/py-clob-client are load-bearing). `docker build` / `docker compose config` / `docker compose build` all validated. No Python source changed.
- **Branch / tree:** `feature/postgres-docker`; `da2a13f` pushed (Session A); Session B changes uncommitted.
- **Refs:** ADR-005 (+ 2026-07-02 addendum), `docs/design.md` §8.5, T-036 in `docs/TRACKER.md`.

## Success Criteria for This Session
- [ ] T-036: stack boots, both services `(healthy)` <60s, `\dt` shows the tables, one cycle writes a row, `metrics.py` reads it back.
- [ ] `docs/evidence/t-036-compose-smoke.md` captured (commands + output).
- [ ] `docs/TRACKER.md` T-036 → ✅ with evidence; cluster marked fully complete.
- [ ] `docs/handoff.md` refreshed at session end (§4).

## Time Boxing
- Pre-flight (`.env`, perms, daemon): 10 min
- `run_once` / `--run-once` decision + impl: 30 min
- Smoke run + capture evidence: 30 min
- `down` / `down -v` volume checks: 15 min
- Tracker + handoff + commit: 25 min
- **Total:** ~2 h (≤1 day).

## Notes & Reminders
- This is the **first time the bot talks to Postgres.** If the `_execute()` translation or the PG migration has a bug, it surfaces here — that's the point of the smoke test.
- `health.py` will report `unhealthy` until the compose `.env` + postgres are up; in the full stack it should reach `ready`/`degraded`.
- Keep `DRY_RUN=true` throughout — T-036 validates plumbing, not trading.
- Session end: refresh `docs/handoff.md` (§4); if the cluster is fully done, consider a follow-up task list (T-020 live trading pre-reqs, runbook T-023, tooling-drift sweep).
