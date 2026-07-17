# ADR-016: Service Operational States + Self-Owned Position Refresh

**Status:** Accepted
**Date:** 2026-07-17
**Related tasks:** T-053 (supersedes watcher split), T-061
**Related docs:** `docs/adrs/adr-008-service-abstraction.md`, `docs/adrs/adr-009-position-resolution.md`, `docs/design.md`

## Context

T-053 introduced a forwarding-only `PositionWatcher` service whose sole
job was to subscribe to `position_opened` / `position_closed` and call
`PositionMonitorService.refresh()` (later also
`PositionResolverService.refresh()`). That kept the monitor/resolver
lifecycle simple at the cost of an extra always-on service that:

1. Appeared in the operator Services screen with no independent
   operational meaning.
2. Owned the only bus subscription that woke the monitor/resolver,
   so pausing the watcher silently froze refresh.
3. Forced those services to flip their registry `ServiceStatus`
   between `STOPPED` and `RUNNING` whenever the watch list emptied
   or filled — conflating "process alive" with "actively working".

The operator wants the monitor (and resolver) to stay running while
distinguishing "alive but idle" from "actively monitoring positions",
and to remove the watcher entirely.

## Decision

1. **Keep `ServiceStatus` as the fixed registry lifecycle**
   (`stopped | starting | running | paused | failed`). Registry
   start/stop/pause/resume semantics are unchanged.

2. **Add optional `operational_state: str | None`** on `Service` /
   `ServiceSnapshot`, published via `_set_operational_state()`.
   Cleared automatically on `_mark_stopped` / `_mark_failed`.
   Services that do not need a custom mode leave it `None`.

3. **Service-local enums for position services:**
   - `PositionMonitorState.WAITING_FOR_POSITIONS` /
     `MONITORING_POSITIONS`
   - `PositionResolverState.WAITING_FOR_POSITIONS` /
     `MONITORING_POSITIONS`

4. **Each service owns its own bus subscriptions.** The monitor and
   resolver subscribe to `POSITION_OPENED` / `POSITION_CLOSED` in
   `start()`, refresh on each event, and unsubscribe in `stop()`.
   No cross-service forwarding.

5. **Delete `PositionWatcher`.** Remove its registration from
   `main._build_services` and its unit tests.

6. **Sub-tasks remain conditional.** WebSocket (monitor) and poll
   (resolver) start when the watch list becomes non-empty and stop
   when it empties; the parent service stays `RUNNING`.

## Consequences

- **Pros.** One fewer service in the registry; lifecycle status means
  "alive" consistently; operator UI can show `running` +
  `waiting_for_positions` / `monitoring_positions`; no silent freeze
  if a forwarding service is paused; each service's event ownership
  is local and obvious.
- **Cons.** Two listeners per event type instead of one (cheap).
  Services that previously stayed `STOPPED` when idle now appear
  `RUNNING` in status screens — intentional, documented via
  operational state.
- **Follow-ups.** Operator status screen already renders
  `operational_state` when present. Future services with modes
  (e.g. reconnecting / degraded) can reuse the same field.

## Alternatives Considered

- **Add custom values to `ServiceStatus`.** Rejected: the registry
  compares exact enum members for start/stop/pause idempotency;
  service-specific values would break that contract.
- **Keep `PositionWatcher` and only add operational states.**
  Rejected: the watcher adds no value once each consumer owns its
  subscription.
- **Monitor forwards refresh to the resolver.** Rejected: couples
  unrelated services; self-subscription keeps ownership local.
