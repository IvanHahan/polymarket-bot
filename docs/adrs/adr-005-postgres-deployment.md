# ADR-005: PostgreSQL via Docker Compose for Production Deployment, SQLite Retained for Tests

- **Status:** Accepted (Decision 4 retired 2026-07-06 — see Addendum 2026-07-06; all other decisions remain in force)
- **Date:** 2026-06-11
- **Supersedes:** Partially supersedes ADR-002 ("SQLite as Primary Database") for the production deployment target only. ADR-002's choice of SQLite remains valid for the test environment.
- **Related tasks:** T-026 → T-032, T-034, T-035, T-036, T-059, T-060, T-060a
- **Related docs:** `docs/scope.md` (In Scope, SLOs), `docs/design.md` (§1.3, §7.3, §8)

---

## Context

The weather-forecast trading bot currently stores all persistent state — pipeline runs, forecasts, markets, trades, positions — in a single SQLite file at `data/trades.db` (see `docs/design.md §3.2 Database Layer` and `src/weather_forecast/db/connection.py`). ADR-002 explicitly chose SQLite because the project is "single operator, local or VPS", and SQLite's zero-config story matched that constraint.

The constraint has shifted. The operator is now preparing for **production deployment to a VPS** where the bot runs continuously via APScheduler (every 6h, indefinitely). Several properties of the current SQLite-only design become liabilities at that scale:

1. **No concurrent write safety across processes.** A future "run once and exit" CLI (`scripts/run_once.py`, planned in T-036) and a long-running scheduler process would both write to the same file. SQLite's writer-serialization is fine for low-frequency, single-process use, but becomes a foot-gun the moment a second process touches the file.
2. **No durable backup path.** A single `data/trades.db` file on the host filesystem has no incremental backup story without operator-side scripting (`pg_dump` cron, `litestream`, etc.). A managed database is one built-in solution; the other is operator configuration that the methodology (§8 secrets/operational hygiene) currently doesn't document.
3. **No multi-reader observability.** If the operator wants to run `scripts/metrics.py` or `scripts/health.py` ad-hoc while the scheduler is running, every read competes with writes for the file lock. A network-accessible database decouples this trivially.
4. **Schema migrations are coupled to the binary.** `db/connection.py` calls `executescript()` on the SQLite-only `migrations/001_initial.sql` at first connection. There is no migration framework, no version table, and the DDL uses SQLite-specific syntax (`AUTOINCREMENT`, `PRAGMA foreign_keys = ON`, `CURRENT_TIMESTAMP`). Any future change forces a synchronous schema swap.
5. **No reproduction guarantee across machines.** `data/trades.db` is gitignored. An operator's local DB and a VPS's DB drift apart silently.

The methodology (§14) requires that binding architectural decisions — those with non-obvious tradeoffs that future auditing will need to answer "why was this built this way?" — be recorded as ADRs. The decision to migrate the production database to PostgreSQL via Docker Compose is binding: it changes the deployment topology, adds a runtime dependency, and partially supersedes ADR-002.

**Test environment stays on SQLite.** The existing 392 unit tests use `sqlite3.connect(":memory:")` and a `monkeypatch` fixture (`tests/unit/db/test_queries.py:22-30`). Keeping tests on SQLite gives the test suite deterministic, hermetic, sub-second startup with no container dependency. There is no test-side reason to migrate.

---

## Decision

1. **Production deployment uses PostgreSQL 16** inside a Docker Compose stack, alongside the bot container. The named volume `weather_pgdata` persists the database across container restarts.
2. **Tests continue to use SQLite in-memory.** No change to the unit test suite's database backend. SQLite is the test DB; Postgres is the prod DB.
3. **A thin per-driver abstraction** in `src/weather_forecast/db/` exposes the same `get_connection()` public API but dispatches to either `sqlite_backend.py` (extracted from the current `connection.py`) or `postgres_backend.py` (new, uses `psycopg[binary]>=3.1,<4`) based on the `DATABASE_URL` scheme.
4. **Two migration files exist in parallel**:
   - `migrations/001_initial.sql` — SQLite (existing, unchanged in content)
   - `migrations/001_initial.postgres.sql` — Postgres-flavored translation (new, T-030)
   A `migrations/README.md` documents which file applies to which backend and the "never edit an applied migration" rule.
5. **A single `docker-compose.yml`** orchestrates two services: `postgres` (image `postgres:16-alpine`, healthcheck via `pg_isready`, `env_file: .env`) and `bot` (built from local multi-stage `Dockerfile`, `env_file: .env`, `depends_on: postgres: condition: service_healthy`, bind mount for the Open-Meteo forecast cache). One `.env` file holds all secrets and config — operator decision locked in 2026-06-11.
6. **The Docker image is multi-stage and non-root** (`python:3.12-slim` builder, runtime layer with uid 1000, `HEALTHCHECK CMD python scripts/health.py || exit 1`, no dev extras in the runtime layer).
7. **Implementation tasks are sequenced into three sessions** (≤1 day each per methodology §3):
   - **Session A — Backend refactor (no behavior change):** T-026, T-027, T-028, T-029, T-030
   - **Session B — Containerize + ADR + docs:** T-031, T-032, T-034, T-035
   - **Session C — Smoke test:** T-036 (manual, on operator's Docker host)
8. **No Postgres testcontainers integration test.** T-033 was proposed and dropped on operator decision (2026-06-11). End-to-end verification happens via the manual compose smoke test in T-036.

---

## Consequences

**Pros**
- Real production database with proper concurrency, durability, and backup primitives (`pg_dump`, managed PG, point-in-time recovery if the operator ever moves off self-host).
- Tests stay fast and hermetic — no Docker dependency in CI for the unit suite.
- Clean deployment topology: one `docker compose up` brings up the full stack.
- The driver abstraction in `db/connection.py` future-proofs the codebase: adding MySQL, a managed Postgres, or a connection pool later is a new backend file, not a refactor.
- Docker healthcheck on the bot ties into the existing `scripts/health.py` and gives the operator a single liveness signal.
- Named volume for Postgres data survives container restarts; bind mount for the forecast cache survives restarts and is inspectable from the host.

**Cons / costs**
- Adds a runtime dependency: `psycopg[binary]>=3.1,<4` (already in `pyproject.toml` plan, T-027).
- ~~Two migration files to maintain when the schema evolves.~~ Mitigation ~~: `migrations/README.md` is explicit about the rule, and any new migration gets a Postgres translation in the same commit~~ **Retired 2026-07-06 (T-060a) — see Addendum.** The schema is now a single file translated in-place by `db/postgres_backend.py:31`, so the dual-file maintenance cost no longer applies.
- Docker is a hard prerequisite for the operator's VPS. Mitigation: existing `pip install -e ".[dev]"` flow still works for local development (uses SQLite). Docker is required only for production deployment.
- The named volume `weather_pgdata` is a single point of failure. If the VPS dies, the data dies. Mitigation: document `pg_dump` cron as a follow-up; not in scope for the initial rollout.
- First-time `docker compose build` adds ~60-90s to setup. Negligible after that.
- The driver abstraction has a small ongoing maintenance cost: any new query function must work on both backends. Mitigation: T-029 adds a regression test per query function, locking the abstraction.

**Out of scope (explicit non-consequences of this decision)**
- CI pipeline for the new Docker image (no `.github/workflows/` exists; deferred to a separate task).
- Postgres backup automation (`pg_dump` cron) — flagged as a follow-up; not blocking.
- Postgres tuning (`shared_buffers`, `work_mem`, etc.) — default `postgres:16-alpine` settings are adequate for a single-operator bot polling every 6h.
- HA / read replicas — single instance is correct for the operator's scale (see `docs/scope.md` "single operator" constraint).
- T-020 (live trading) — unaffected by this decision; live mode still requires explicit `DRY_RUN=false` and a funded wallet.

---

## Alternatives Considered

**A. All-SQLite (status quo, with backup via `litestream` or `pg_dump`-equivalent).**
Rejected because it preserves the concurrent-writer liability and requires operator-side replication tooling that the methodology doesn't currently document. The methodology §6 ("Definition of Done") values durable, reproducible deployments, and a network-accessible Postgres is a better default for that.

**B. MySQL 8.**
Considered. Rejected because (a) `docs/design.md §1.3` already gestures at Postgres as the future direction; (b) `AUTOINCREMENT` / `INTEGER PRIMARY KEY` semantics in MySQL are a worse fit for the existing SQLite-style schema (would need deeper translation); (c) `psycopg` v3 has cleaner `row_factory` support than `mysqlclient` / `PyMySQL`.

**C. Managed Postgres (RDS, Supabase, Neon, etc.).**
Considered. Rejected for the initial rollout because it requires the operator to provision an external account, store a connection string with a password or IAM role, and pay a recurring cost. The methodology favors zero-cost, locally-runnable infrastructure for a single-operator project. A managed Postgres is a clean follow-up if/when the operator wants HA, backups, or multi-region.

**D. SQLite with WAL mode + a network-accessible bridge (e.g. `litestream` to S3, `rqlite`).**
Considered. Rejected because it adds operational complexity (replication target, encryption at rest, IAM) that exceeds the value of staying on SQLite.

**E. Drop the abstraction; require all code to use the Postgres backend.**
Rejected. The unit test suite's 392 tests would either need a Postgres testcontainer (rejected — operator decision 2026-06-11) or be rewritten to mock at a different layer. The abstraction is the cheapest way to keep tests on SQLite and prod on Postgres.

**F. Different driver abstraction: SQLAlchemy Core.**
Considered. Rejected because the existing codebase explicitly avoids ORMs (`docs/design.md §1.3`: "❌ No ORM (SQLAlchemy) — raw SQL or `sqlite3` stdlib for simplicity"). A hand-rolled thin abstraction in `db/connection.py` matches the project's house style and adds zero new third-party surface.

---

## Notes for Future Auditors

- ~~The schema-translation decisions (T-030) are mechanical but dialect-correct. They live in `migrations/001_initial.postgres.sql`. Any future migration **must** add a `.postgres.sql` sibling in the same commit, per `migrations/README.md`.~~ **Retired 2026-07-06 (T-060a) — see Addendum.** The translation logic now lives in `db/postgres_backend.py:31` (`_translate_sqlite_to_postgres`); the `migrations/` directory and the `.postgres.sql` sibling are gone. Any future schema change edits `src/weather_forecast/db/schema.sql` (additive only — see `docs/DESIGN.md §7.3`).
- The "no testcontainers" decision (rejected T-033) is reversible: if the operator later wants Postgres integration tests in CI, the abstraction in `db/connection.py` already supports it — just instantiate a container and pass `DATABASE_URL` pointing at it.
- The `Settings.database_url` field was unused before T-026; the wiring is now honest. The 5 test sites in `tests/unit/test_pipeline.py` that set `DATABASE_URL` via `monkeypatch.setenv` continue to work because T-026 retains env-var read as a fallback. This is intentional, not a workaround.
- If the operator moves to a managed Postgres in the future, this ADR should be **superseded** by ADR-NNN with `Status: Superseded by ADR-NNN` set here, and the new ADR's Context must reference this one.

### Addendum 2026-07-02 — realized image size (T-031)

The multi-stage `Dockerfile` (T-031) lands at **~502 MB**, not the `<300 MB` the planning-phase AC assumed. This is a dependency-floor reality, not a Dockerfile deficiency: `scipy` (~149 MB, load-bearing — `engine/probabilities.py:9` uses `scipy.stats.norm`) + `numpy` (~66 MB) + the Ethereum stack `py-clob-client` pulls in (cytoolz, pycryptodome, eth-account/abi/rlp…) already exceed 300 MB before the slim base (~150 MB) is counted. The T-031 acceptance criterion was amended (operator-approved 2026-07-02) to `<650 MB`; evidence recorded in `docs/TRACKER.md`. A future `T-038` (scipy removal via a hand-rolled normal CDF on `math.erf`) could cut ~150 MB but is a numerical-accuracy-sensitive change, deferred.

A second, related constraint discovered during T-031: the bot must run its package from `/app/src` (via `PYTHONPATH=/app/src`), **not** from a pure site-packages install. `db/postgres_backend.py:21` derives its migration path as `Path(__file__).parent.parent.parent.parent / "migrations/001_initial.postgres.sql"`, which only resolves when `weather_forecast` lives at `<root>/src/weather_forecast`. The `Dockerfile` header documents this; a site-packages-only image would `raise FileNotFoundError` on first Postgres connect. Verified at build time (`_MIGRATION_PATH.exists() == True`).

### Addendum 2026-07-06 — `migrations/` directory retired (T-060a)

The dual-migration-file model in **Decision 4** is retired. The schema is now a single file at `src/weather_forecast/db/schema.sql` (3 tables: `bias_factors`, `positions`, `position_legs`). The `migrations/` directory, `migrations/README.md`, and the parallel `.postgres.sql` sibling all no longer exist; the `db/postgres_backend.py:31` `_translate_sqlite_to_postgres` function applies a mechanical SQLite→Postgres translation at load time, making the per-dialect migration files redundant. T-060a dropped the 3 write-only tables (`runs`, `forecasts`, `markets`) and the `trades` table was already replaced by `position_legs` in T-059, so the schema is now small enough that the in-place translation is the right tradeoff.

**What is unchanged:** Decisions 1, 2, 3, 5, 6, 7, 8 — Postgres-in-prod, SQLite-in-tests, the per-driver dispatch facade, the multi-stage non-root Dockerfile, the implementation sequencing, and the no-testcontainers decision all remain in force. The `db/connection.py` shape (URL-scheme dispatch to `sqlite_backend.py` / `postgres_backend.py`) is unchanged; only the schema source-of-truth moved inside `src/`.

**What this means for operators:** the only build-time path that no longer needs updating is the `Dockerfile`'s `COPY migrations/ ./migrations/` (also retired 2026-07-06). The schema is now shipped inside `COPY src/`. Nothing in the runtime path or the operator-facing scripts is affected.
