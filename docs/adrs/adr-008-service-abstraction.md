# ADR-008: Service Abstraction for Long-Lived Processes

**Status:** Accepted (revised 2026-07-03)
**Date:** 2026-07-03
**Related tasks:** T-047, T-048, T-049
**Related docs:** `docs/design.md` (§3.1, §8), `docs/adrs/adr-007-in-process-operator-bot.md`

> **Revision (2026-07-03, same day).** Original draft used a sync
> `start() -> Awaitable[None] | None` return-type contract (subclasses
> decided whether to return a coroutine or `None`). After T-048 was
> implemented, the operator requested a fully async API where the base
> class owns the `asyncio.Task` internally and the registry's
> `start_all` / `stop_all` are `async def`. The revision below
> documents the as-built shape. The decision (separate `Service`
> abstraction peer of `Job`) is unchanged.

## Context

The bot process now owns two kinds of long-lived, in-process entities
alongside the scheduled `Job` registry (T-044 / `GlobalScheduler`):

1. **Telegram operator bot** (T-045, ADR-007) — async, runs in the main
   asyncio loop, blocks on `Dispatcher.start_polling`, no cron.
2. **WebSocket price monitor** (`trader/monitor.py`, design.md §1.2) —
   thread-based, runs while there are open positions, dynamic
   add/remove of positions, no cron.

Both have a `start` / `stop` lifecycle and run until process shutdown, but
they are not scheduled work and do not fit the `Job` abstraction: a `Job`
has a `Schedule` (cron `(hour, minute)` tuples), one-shot `execute()`,
periodic re-fire, and `next_run` / `last_run` timestamps that don't apply
to a long-running process.

Two options were considered for unifying the lifecycle:

- **(a) Overload `Job` with a `mode: scheduled | unscheduled` flag** and
  conditional behavior in the scheduler. Keeps one registry and one base
  class; overloading forces `pause()` / `run_job_now()` to mean different
  things in each mode, and the scheduler must host two execution models
  (APScheduler thread pool + persistent asyncio loop).
- **(b) Introduce a sibling `Service` abstraction** with a `ServiceRegistry`
  that owns the long-lived entities. The two registries live in the same
  `scheduler/` package but are independent. `main.py` composes them.

## Decision

Adopt **(b)**: a `Service` ABC + `ServiceRegistry` as a peer of the
scheduler. The new code lives in a dedicated
`src/weather_forecast/service/` package (sibling of
`src/weather_forecast/scheduler/`, not inside it — the scheduler
manages scheduled work; the service package manages long-lived,
unscheduled work). The `Service` interface is **fully async** with
the base class owning the `asyncio.Task`:

- `start() -> None` (async) — the default implementation creates an
  `asyncio.Task` from the abstract `async _run()` body and registers
  a done-callback that updates `status` on completion / cancellation /
  crash. Subclasses with a non-asyncio backend (e.g. a thread-based
  worker) override `start()` directly to manage their backend; the
  default `_run` is unused and the `_task` slot stays `None`.
- `stop() -> None` (async) — the default implementation cancels the
  task and awaits it. Subclasses with extra cleanup (e.g. closing an
  aiogram session before the task is cancelled) override `stop()`,
  do their cleanup, and call `super().stop()` as a fallback.
- `pause()` / `resume()` (async) — default to `stop()` / `start()`
  and manage the `paused` state; subclasses may override for a
  cheaper soft-pause path.
- `status` (`ServiceStatus` enum: `stopped | starting | running |
  paused | failed`), `last_error`, `started_at`, `task` — for
  observability and `main.py` introspection. `STARTING` is
  transient (between `start()` and the work actually beginning);
  the registry treats it like `RUNNING` for idempotency.

`ServiceRegistry` (all lifecycle methods are `async`):

- `register` / `unregister` / `get` / `has_running`
- `await start_all()` / `await stop_all()` — `start_all` schedules
  every service's task and returns; `stop_all` cancels + awaits
  every service's task and returns. No awaitable collection —
  service tasks run in the background on the active event loop.
  `start_all` iterates in registration order; `stop_all` iterates
  in reverse.
- `await start(id)` / `await stop(id)` / `await pause(id)` /
  `await resume(id)`
- `get_status() -> list[ServiceSnapshot]`

The registry does **not** auto-restart on failure (Docker's
`restart: unless-stopped` handles process-level recovery; the
registry surfaces failures in `get_status` for the operator).

The existing `Job` / `GlobalScheduler` is unchanged.

### Why async-everything (the revision)

The original draft used sync methods that returned
`Awaitable[None] | None`. The as-built shape is fully async. The
reasons:

1. **The base class owns the task.** Making the lifecycle methods
   `async` lets the default `start()` do `asyncio.create_task` and
   the default `stop()` do `task.cancel(); await task` — subclasses
   that want the common pattern get it for free; subclasses with
   non-asyncio backends override `start()`/`stop()` and just declare
   them `async def` (no return value). The "loop-owner vs. worker"
   split the original draft tried to encode via the return type
   disappears: both shapes present the same async API.
2. **The registry API stays uniform.** With sync start/stop, the
   registry had to introspect the return value to decide whether to
   collect awaitables (`start_all` → list of awaitables) or treat it
   as fire-and-forget. With async start/stop, the registry just
   `await`s each call.
3. **`main.py` simplifies.** The async main can `await services.start_all()`
   (each service's task runs in the background) and then `await
   shutdown_event.wait()` until a signal. No `asyncio.gather` of
   service coroutines in `main.py` — the services own their work.

The cost: workers (thread-based) declare `async def start` /
`async def stop` that are essentially sync. That's a minor style
tax for a much cleaner internal model.

The existing `Job` / `GlobalScheduler` is unchanged (it was already
sync because the work it supervises is sync — APScheduler's thread
pool).

## Consequences

- **Pros.** Clean per-type semantics: `Job.pause()` skips the next cron
  fire; `Service.pause()` stops the process. No overloaded methods. The
  scheduler internals stay simple (cron + thread pool); the registry
  handles the asyncio-loop owner. Status screen grows a second section
  ("Services") with its own buttons. Easy to add a third service
  (e.g. a future HTTP health server) without touching `Job`. The
  async-everything API means the base class handles the common
  pattern (asyncio task lifecycle) for free; subclasses that need a
  different backend just override `start()`/`stop()` and keep the
  same async shape.
- **Cons.** Two registries across two peer packages (`scheduler/`
  and `service/`); `main.py` wires both (5 LoC). The Telegram status
  screen and the Telegram handlers need to render two different
  snapshot shapes. The pattern is now "process has a `Job` registry
  and a `Service` registry" — one more concept to teach (mitigated
  by the `Service` interface being recognisably the same shape as
  `Job` minus the schedule). The async API means workers (thread-
  based) declare `async def` methods that are essentially sync — a
  minor style tax for a cleaner internal model.
- **Follow-ups.** T-048 wraps `OperatorBot` as `OperatorBotService`
  and wires it through `main.py` (replacing the inline
  `_run_operator_bot` in `main.py:24-39`). T-049 wraps `PriceMonitor`
  as `PriceMonitorService` with lazy trigger from the pipeline /
  trader. The status screen gains a "Services" section that mirrors
  the existing "Jobs" section (T-046).

## Alternatives Considered

- **Overload `Job` with a `mode` flag.** Rejected: `pause()` and
  `run_job_now()` would have to mean different things per mode, and
  the scheduler would need to host both APScheduler's thread pool and
  a persistent asyncio loop. The user-facing model becomes "one
  class, two semantics" which is harder to reason about than "two
  classes, one shape."
- **Drop the abstraction; instantiate services directly in
  `main.py`.** Rejected at N=2: `main.py` already owns signal
  handlers, the scheduler, the bot, and the asyncio loop. Adding the
  monitor and a future health service as direct instantiations
  pushes `main.py` to 80+ lines of imperative code. The status
  screen still needs `get_status()` regardless, so a registry
  primitive pays for itself at N=2.
- **Use a single third-party supervisor library (e.g. `supervisor`,
  `honcho`).** Rejected: out-of-process, defeats the in-process
  precedent set by ADR-007, and adds an OS-level dependency for a
  single-operator bot.
