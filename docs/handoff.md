# handoff.md

> Methodology §4 — exactly 6 sections, in order, no additions. Status lives in
> `docs/TRACKER.md`; decisions live in ADRs / `docs/DESIGN.md` / module docstrings.

## Context Snapshot
- **Session B (Containerize) of the Docker+Postgres rollout is complete in the working tree** on `feature/postgres-docker`: T-031 (multi-stage `Dockerfile`) and T-032 (`docker-compose.yml` + `.dockerignore`) both closed. **Not yet committed** — operator's call.
- Branch `feature/postgres-docker` is clean at `da2a13f` (Session A), **up to date with `origin`**. This session's changes are uncommitted: 3 new files (`Dockerfile`, `docker-compose.yml`, `.dockerignore`) + 4 modified (`docs/TRACKER.md`, `docs/adrs/adr-005-postgres-deployment.md`, `.env.example`, this handoff + `todo.md`).
- Docker Engine 29.4.3 / Compose v5.1.4 are available on this host; `docker build`, `docker compose config`, and `docker compose build` all validated. **Docker Desktop was started this session** (daemon was down) — operator can quit it after committing.
- 400 unit tests unaffected (no Python source changed this session — infra files only). T-031 image is **502 MB** (AC amended <300→<650 MB, operator-approved).

## Active Task(s)
- **T-036** — [chore] End-to-end compose smoke test. ⚪ 0%. Acceptance: `docker compose up -d` boots both services; `ps` shows both `(healthy)` <60s; `\dt` lists 5 tables; one pipeline cycle writes a row to `runs`/`forecasts`/`trades`; `scripts/metrics.py` reads it back; `down` preserves volume, `down -v` re-bootstraps. Output → `docs/evidence/t-036-compose-smoke.md`. **Requires operator Docker daemon + a real `.env` with `POSTGRES_PASSWORD` set.**

## Changes Since Last Session
- `Dockerfile` *(new, multi-stage `python:3.12-slim`)* — builder installs deps into `/opt/venv` (then uninstalls the package itself; prunes `pip`/`__pycache__`/`tests/`), runtime is non-root uid 1000 (`USER app`), `WORKDIR /app`, `PYTHONPATH=/app/src`, `HEALTHCHECK CMD python scripts/health.py`, `ENTRYPOINT ["python","-m","weather_forecast"]`. Header documents the `/app/src` install-strategy constraint (`db/postgres_backend.py:21` `_MIGRATION_PATH`).
- `.dockerignore` *(new)* — excludes `.venv`, `data/`, `.env`, `.git`, `tests/`, `docs/`, all caches, `**/__pycache__`, `*.pyc`; explicit comment that `.env` is excluded on purpose (single-`.env` runtime strategy).
- `docker-compose.yml` *(new)* — `postgres` (`postgres:16-alpine`, `weather_pgdata` volume, `pg_isready` healthcheck) + `bot` (local build, `depends_on: postgres: condition: service_healthy`, `./data/forecasts` bind mount, `restart: unless-stopped`); single shared `.env`; bot `DATABASE_URL` interpolated from `${POSTGRES_*}`.
- `.env.example` (+POSTGRES keys) — added `POSTGRES_USER=bot`, `POSTGRES_PASSWORD=change-me`, `POSTGRES_DB=weather`; clarified `DATABASE_URL` (sqlite for local/test; compose overrides to postgres).
- `docs/TRACKER.md` — T-031, T-032 → ✅ with evidence; T-031 AC amended (<300→<650 MB) with full justification; cluster Session B marked done; changelog row added.
- `docs/adrs/adr-005-postgres-deployment.md` — dated addendum under "Notes for Future Auditors" (§7-compliant additive corrigendum): realized 502 MB size floor + `/app/src` install constraint. Does NOT touch Status/Context/Decision.
- `docs/handoff.md` + `docs/todo.md` — this refresh + Session C plan.

## Validation & Evidence
- **Dockerfile build:** `docker build -t weather-forecast:dev .` → success, image **502 MB** (<650 MB AC).
- **Runtime checks:** `_MIGRATION_PATH` → `/app/migrations/001_initial.postgres.sql` `exists()=True`; `id` → `uid=1000(app)`; `python scripts/health.py` emits JSON; `python -m weather_forecast` boots APScheduler (4 triggers 00:15/06:15/12:15/18:15 UTC, dry-run, clean shutdown). `from weather_forecast.engine.probabilities import ...; import scipy.stats, numpy` → OK (load-bearing after prune).
- **Compose:** `docker compose config` (against throwaway `.env` from `.env.example`) → parses OK; rendered `bot.DATABASE_URL` = `postgresql://bot:***@postgres:5432/weather`; `docker compose --env-file .env.example build` → success (501 MB). `.dockerignore` AC coverage verified via grep (all 11 entries present).
- **No Python changes** → unit suite untouched (400 passing baseline from Session A holds).
- **No commit made this session** — operator's call.
- External sync: N/A — `AGENTS.md` has no `## Jira` block.

## Risks & Unknowns
- **Session B work is uncommitted** on `feature/postgres-docker` — 3 new infra files + 4 doc/config edits live only locally until committed. — owner: operator — review: at commit time.
- **T-036 is the only postgres-path verification.** The bot has never actually written to Postgres yet — `docker compose up` + a pipeline cycle is the first real cross-driver run. The `_execute()` `?`→`%s` translation (T-029) and the PG migration (T-030) are unit-test-uncovered; a regression here surfaces only at T-036. — owner: AI Assistant + operator — review: at T-036.
- **`.env.example` ships `POSTGRES_PASSWORD=change-me`.** Operator MUST set a real password before `docker compose up` (the compose stack will otherwise run with the placeholder). — owner: operator — review: at T-036 start.
- **`./data/forecasts` bind mount** is created as root by Docker if absent; the non-root `app` (uid 1000) may not be able to write to it until `chown 1000:1000 ./data/forecasts` on the host. Flag for the runbook / T-036. — owner: operator — review: at T-036.
- **`health.py` reports `unhealthy` in a bare container** (no `.env`/network/db) — expected, not a bug; the compose stack's `pg_isready`-gated startup + shared `.env` is what makes it `ready`. — owner: AI Assistant — review: none (clarification).
- **Pre-existing tooling drift (unrelated to cluster):** ~39 mypy errors; `ruff format` drift in 6 test files; `TRACKER.md` uppercase-casing + stray `**End of tracker.md**` marker. — owner: AI Assistant — review: next sweep.
- **Docker Desktop was left running** this session (started to validate builds). — owner: operator — review: quit after commit.

## Next Steps
1. **Commit Session B** (operator's call). Suggested: `git add Dockerfile docker-compose.yml .dockerignore .env.example docs/TRACKER.md docs/adrs/adr-005-postgres-deployment.md docs/handoff.md docs/todo.md` then `git commit -m "feat(ops): add Dockerfile + compose stack (T-031, T-032)"` and `git push`. ~5 min.
2. **T-036** — End-to-end compose smoke test on operator's Docker host: set a real `POSTGRES_PASSWORD` in `.env`; `docker compose up -d`; verify both `(healthy)` <60s; `\dt` shows 5 tables; run one pipeline cycle; `metrics.py` reads the row; capture to `docs/evidence/t-036-compose-smoke.md`. Session C, ~60 min. **Needs operator** (real `.env` + decision on whether a `--run-once` shim is needed for the pipeline cycle).
