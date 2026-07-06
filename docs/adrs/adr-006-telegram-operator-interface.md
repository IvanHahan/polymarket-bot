# ADR-006: Telegram Operator Interface via aiogram (Separate Compose Service)

**Status:** Superseded by ADR-007 (2026-07-03) — the operator bot now runs in-process with the scheduler so it can read the in-memory `GlobalScheduler` singleton.
**Date:** 2026-07-03
**Related tasks:** T-040 → T-043
**Related docs:** `docs/SCOPE.md` (In Scope, SLOs), `docs/design.md` (§1.2, §3.1, §6, §8), `docs/evidence/` (T-043 smoke)

## Context

The bot currently runs headless: an operator can only inspect state by reading
the database via `scripts/metrics.py` or by tailing logs. The auto-exit
monitor (`trader/monitor.py`) closes positions when prices move toward the
configured target, but there is no way for the operator to *manually* close a
position before the auto-exit threshold is hit — for example to lock in a
profit early, cut a loss, or react to breaking news. There is also no way to
see "what is open right now" from a phone, away from the VPS.

We need an operator-only interface for two read+write actions: (1) list open
positions, (2) close one, all, or only the profitable subset. The interface
must be reachable from a phone (the operator's primary device), must not
require running a web server (out of scope per `docs/SCOPE.md` "Out of Scope
— Mobile app or web dashboard for monitoring"), and must respect the
existing trust model (single operator, wallet-key is the auth boundary).

The codebase is async-first (`pipeline.py` uses `asyncio.run(run_pipeline())`,
`httpx` is the HTTP client, `apscheduler` runs the pipeline in the asyncio
loop). Any new operator surface should match this idiom rather than introduce
a sync/async impedance.

## Decision

We will build the operator interface as a **Telegram bot using `aiogram` v3**,
running as a **separate long-lived process** alongside the existing
`bot` and `postgres` services in the Docker Compose stack. The bot will
expose a small set of commands (`/start`, `/positions`) plus a custom inline
keyboard for close actions (one button per position, plus "Close all" and
"Close profitable" with a confirmation step). It calls into a new
`operator/OperatorService` (UI-agnostic business logic) that uses a new
**async DB layer** in parallel with the existing sync one (`psycopg.AsyncConnection`
for prod, `asyncio.to_thread` over sync `sqlite3` for tests — no new runtime
dependency). Authorization is a `chat_id` allowlist loaded from
`Settings.operator.telegram_allowed_chat_ids`; unauth requests are silently
ignored (no reply, to prevent info leakage).

The bot will gate order submission by `DRY_RUN` exactly like the existing
pipeline; in dry-run the close calls log the order but do not submit, and
the position is still marked closed in the DB so the UI does not keep
showing it. The service uses `asyncio.to_thread` to wrap the existing sync
`ClobClientWrapper` (CLOB client is process-local and stateless across calls;
the thread-pool overhead is acceptable for the 1-few operator actions per
session).

## Alternatives

- **`python-telegram-bot` v20+** — same async capability but heavier and with
  a sync-compat layer that leaks sync style; lost on idiomatic fit with the
  async codebase.
- **Raw `httpx` to the Telegram Bot API** — zero new deps, but no ergonomic
  `CallbackData` / Router / FSM primitives; would mean hand-rolling callback
  parsing and confirmation state. Rejected on ergonomics.
- **In-process task in the existing `bot` service** — would share the asyncio
  loop with the scheduler (good) but mixes hot-path and operator surface
  (bad — a Telegram bot update handler that raises would not crash the
  scheduler today, but two processes with separate failure domains are
  more robust and match the existing one-process-per-responsibility pattern
  in compose).
- **Web UI (FastAPI + reverse proxy)** — explicitly out of scope per
  `docs/SCOPE.md` ("Out of Scope — Mobile app or web dashboard for
  monitoring"). Rejected on scope.
- **Sync DB layer only** — would require `asyncio.to_thread` around *every*
  DB call from the bot, which is exactly the current async-incompatible path
  we are building. Rejected because a small async layer is cleaner than
  pervasive `to_thread` wrapping.

## Consequences

- **Pros.** Operator can list and close positions from a phone in two taps.
  Existing sync pipeline path is untouched (lowest regression risk on a
  smoke-tested release). The UI-agnostic `OperatorService` is reusable for
  future operator surfaces (CLI, web). Async DB layer is a foundation for
  any future async consumer (e.g. a websocket server for live PnL).
- **Cons / costs.** Adds a new runtime dependency: `aiogram>=3.4,<4`. Adds a
  new docker compose service (`operator-bot`), bringing the stack from 2
  services to 3. The `ClobClientWrapper` is wrapped in `asyncio.to_thread`
  from the bot — this is a stopgap, and a future task can promote the CLOB
  client to async if profiler evidence justifies it. The async DB layer
  duplicates the qmark→pyformat translation from `db/queries.py::_execute`;
  the SQL is extracted to `db/_sql_translation.py` to keep one source of
  truth.
- **Follow-ups.** Open order management was considered for the (currently
  un-tracked) case of an unfilled limit order on the CLOB. With the switch
  to FOK market orders (no resting orders), this is no longer a concern —
  orders either fill immediately or are cancelled. The `positions` table
  assumes a filled position exists. Add a `side` column
  to `positions` if the join to `trades` shows up on profiler metrics. A
  shared `DailyExposureTracker` via a DB row would let the operator and
  the pipeline enforce the same daily cap (currently each process has its
  own in-memory tracker — out of scope, noted as R6 in the handoff).
