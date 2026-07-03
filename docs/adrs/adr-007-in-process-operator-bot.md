# ADR-007: Operator Bot Runs In-Process with the Scheduler

**Status:** Accepted
**Date:** 2026-07-03
**Supersedes:** ADR-006 (Telegram Operator Interface via aiogram — Separate Compose Service)
**Related tasks:** T-044, T-045, T-046
**Related docs:** `docs/adrs/adr-006-telegram-operator-interface.md`, `docs/design.md` (§1.2, §3.1, §8)

## Context

ADR-006 decided the Telegram operator interface would run as a **separate
Docker Compose service** (`operator-bot`) alongside `bot` and `postgres`, with
the justification that two processes with separate failure domains are more
robust than one. The operator surface was read-only/positions-close and had no
need for live scheduler state.

That assumption changed. T-044 introduced a **global scheduler** (`GlobalScheduler`)
that owns a registry of jobs with in-memory pause/resume, last-run, and
next-run state. The operator now wants this state surfaced in Telegram
(`Status → Scheduler`) and to be able to pause/resume/run-now from the phone.
The scheduler state is in-memory — the operator explicitly rejected a `jobs`
DB table — so a separate process cannot read it. Cross-process state sharing
(a DB table, a small HTTP endpoint, or Redis) was rejected as needless
machinery for a single-operator bot.

## Decision

The operator bot runs **in-process** with the global scheduler, sharing one
Python process (and the `bot` compose service). `weather_forecast.main`
starts the `GlobalScheduler` (a `BackgroundScheduler`, jobs in its own thread pool) and,
when `settings.operator.enabled` is true, starts the `OperatorBot` in the main
thread's asyncio loop. The bot reads scheduler state directly via
`get_global_scheduler()`. Process-level signal handling (SIGTERM from
`docker stop`, SIGINT) is owned by `main()`, which shuts down both the bot
and the scheduler cleanly.

The separate `operator-bot` compose service and the standalone
`scripts/operator_bot.py` entry point are removed.

## Consequences

- **Pros.** The bot reads the in-memory scheduler singleton directly — no DB
  table, no HTTP endpoint, no cross-process serialization. Pause/resume and
  run-now are instant and authoritative. One fewer compose service, one
  fewer process to keep healthy, one fewer `DATABASE_URL`/`OPERATOR__*` env
  duplication. The `AsyncConnection`/`OperatorService` async layer from T-042
  stays valid (the bot is still async).
- **Cons.** A bot handler that raises an uncaught exception now shares the
  process with the scheduler — mitigated by the existing `ErrorMiddleware`
  (T-043) which catches per-handler exceptions and replies generically, so a
  bad update cannot crash the scheduler. A scheduler crash kills the bot too,
  and vice versa — acceptable for a single-operator bot with `restart:
  unless-stopped`. Signal handling moved from the scheduler library into
  `main()` so the asyncio loop and the scheduler shut down together.
- **Follow-ups.** T-046 adds the `Status → Scheduler` screen. The async DB
  layer (`psycopg.AsyncConnection`) remains the bot's persistence path.

## Alternatives Considered

- **Keep ADR-006's separate service + DB table for scheduler state.** Rejected
  by the operator: needless machinery for one operator; pause/resume state
  surviving restarts was deemed not worth a new table.
- **Separate service + tiny HTTP endpoint on the `bot` service.** Adds a web
  server, against the "no heavy web framework" spirit; rejected.
- **`AsyncIOScheduler` instead of `BackgroundScheduler`.** Would run pipeline
  jobs in the bot's event loop, risking bot latency during a pipeline run;
  rejected. `BackgroundScheduler` keeps the scheduler's threads isolated.
