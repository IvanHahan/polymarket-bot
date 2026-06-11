# handoff.md (canonical schema v1.1)

## Context Snapshot
- Project fully scaffolded (T-001..T-022 marked ✅ in tracker); ~6.9k LOC across `src/weather_forecast/` and `scripts/`.
- `AGENTS.md` created at repo root, pointing to methodology skill for process rules.
- T-025 (CLI entry points) shipped on `fix/cli-entry-point` @ `c453c62`.
- 11 new tasks added (T-026..T-036) for the Docker + PostgreSQL rollout, organized as a single cluster in `docs/TRACKER.md` with three planned sessions.
- ADR-005 authored at `docs/adrs/adr-005-postgres-deployment.md`; `docs/design.md §8.5` references it.
- `docs/scope.md` and `docs/design.md §1.3` updated to reflect Postgres-for-prod / SQLite-for-tests and the new deployment SLO.
- Operator decisions locked in 2026-06-11: PostgreSQL 16, no testcontainers, 3-session rollout, single `.env`, branch off `fix/cli-entry-point`.
- Pre-existing bug still open: `Settings.polymarket_private_key` is required even in dry-run (T-025 follow-up, not yet in tracker as a T-###).
- Working tree contains the doc updates only; no code changes.

## Active Task(s)
- **T-037** — [bugfix] Make `polymarket_private_key` optional in dry-run. **Pre-flight for the Session A code work**: without this, the bot cannot boot on a fresh clone, and T-036's smoke test cannot actually run it. Operator flagged that this task had been dropped from the todo during the doc refresh and asked for it back. Status ⚪ 0%.
- **T-026** — Wire `Settings.database_url` as the single source of truth for DB connection. (Session A, first non-pre-flight task.)
- **T-027 → T-036** — Plan: see "Next Steps" below. None in flight; all ⚪ 0% pending the next session.

## Decisions Made
- **PostgreSQL 16 via Docker Compose for production; SQLite retained for tests.** (ADR-005; branch plan: `feature/postgres-docker` off `fix/cli-entry-point`.)
- **No testcontainers integration test.** End-to-end verification is the manual compose smoke test (T-036).
- **Single `.env` file** shared by `bot` and `postgres` services in `docker-compose.yml`. No split into `compose.env` + `.env`.
- **Three sessions, one branch.** Session A is the backend refactor with the test suite as the safety net; Session B is containerize + ADR + docs; Session C is the smoke test.
- **Branch off `fix/cli-entry-point`.** Doc updates (this commit) land on `fix/cli-entry-point` first; the future `feature/postgres-docker` branches from that tip.
- **T-025 stays on `fix/cli-entry-point`**, not moved into the new branch. Its history is preserved.
- **T-037 (private_key optional) is pre-flight for Session A**, not part of it. Operator flagged mid-session that the pre-existing bug from T-025 had been dropped from the todo during the doc refresh; re-added to both tracker and todo as T-037.

## Changes Since Last Session
- `docs/TRACKER.md` (+~155 lines): new `## Active — Dockerization & Postgres Migration (cluster)` section with T-026..T-036; `## Task Numbering` bumped to T-036; 2026-06-11 changelog row added.
- `docs/adrs/adr-005-postgres-deployment.md` (new, ~140 lines): full ADR per methodology §14 schema. Status Accepted, partial supersession of ADR-002 noted.
- `docs/DESIGN.md` §1.3: technology stack DB row updated to `sqlite3` (tests) + `psycopg[binary]>=3.1` (prod) with ADR-005 link.
- `docs/DESIGN.md` §8.5: new ADR-005 reference row pointing at `docs/adrs/adr-005-postgres-deployment.md`.
- `docs/SCOPE.md` In Scope: replaced the "SQLite or PostgreSQL" line with the explicit Postgres-for-prod / SQLite-for-tests policy; added "Multi-service container orchestration via Docker Compose" line.
- `docs/SCOPE.md` SLOs: added "Deployment stack readiness: <60s from `docker compose up` to healthy state on a fresh clone with a populated `.env`".
- `docs/handoff.md`: this file refreshed for the new state.
- `docs/todo.md`: refreshed for the new Session A plan (see file).
- `AGENTS.md` `## Docs` block: `docs/adrs/` line to be added in the same commit (see Risks).

## Validation & Evidence
- **No code changes this session.** No tests run; no lint/mypy required.
- Doc-only changes verified by manual review against methodology §4 (8 fixed handoff headings, in order), §14 (ADR schema), and tracker schema conventions.
- `git status` clean except for the staged doc updates at session end.

## Risks & Unknowns
- **The doc updates were committed on `fix/cli-entry-point`, not on a fresh `feature/postgres-docker` branch.** This is a deliberate, operator-approved decision (item 5 of the 2026-06-11 plan); flagged here so the next session knows the branch tip includes T-025 + doc bootstrap + ADR-005. — owner: operator — review: at start of Session A.
- **`Settings.polymarket_private_key` is still required**, blocking `python -m weather_forecast` on a fresh checkout. — owner: AI Assistant (T-037, pre-flight) — review: at start of next session.
- **`docs/TRACKER.md` "415 passing tests" claim vs. actual 392** (dated 2026-05-24). Stale figure not yet reconciled. — owner: AI Assistant (next session) — review: next session start.
- **Operator must have Docker daemon on VPS for T-036.** The smoke test is manual and requires local Docker. If the operator plans to deploy to a remote VPS, they need a Docker host (local machine or a managed container service) where they can run the smoke test before pushing to the VPS. — owner: operator — review: at T-036 start.
- **`pg_dump` cron / backup strategy not in scope.** Named volume `weather_pgdata` is a single point of failure. Flagged in ADR-005 §"Out of scope" as a follow-up. — owner: operator — review: post-M2.
- **`AGENTS.md` `## Docs` block still doesn't list `docs/adrs/`.** Will be added in this commit (see "Changes" in this commit) — confirm in the diff. — owner: AI Assistant — review: this commit.
- **No CI pipeline exists.** No `.github/workflows/`, no automated Docker build. The methodology §9 lists this as expected, but a real PR pipeline would be a separate task. Flag for next tracker sweep. — owner: operator — review: post-cluster.

## Next Steps
1. **Pre-flight — T-037 first.** Make `polymarket_private_key` optional in dry-run. Independent of the Postgres work; ~60-120 min. Without this, the bot cannot be smoke-tested at the end of Session C.
2. **Session A — T-026 → T-030.** Branch: create `feature/postgres-docker` off `fix/cli-entry-point`'s current tip (which now includes the doc updates + T-037 if landed on the same branch). Time-box: 4-6 hours after T-037. Done gate: 392 unit tests still pass; `ruff`/`mypy` clean.
3. **Session B — T-031, T-032, T-034, T-035.** ADR-005 is already written, so T-034's "author" half is done; only the `docs/design.md §8.5` row remains (also already done in this commit). Re-read T-034's acceptance criteria at the start of Session B to confirm.
4. **Session C — T-036** end-to-end compose smoke test on operator's Docker host. Capture output to `docs/evidence/t-036-compose-smoke.md`.

## Status Summary
- 🔵 — 100% (T-025 done; ADR-005 written; tracker populated; T-026..T-036 planned but not started; no in-flight code work).
