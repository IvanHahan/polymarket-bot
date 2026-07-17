# ADR-009: Position resolution architecture

- **Status:** Accepted (watcher gating / STOPPED-when-empty lifecycle superseded by ADR-016)
- **Date:** 2026-07-07
- **Supersedes:** none
- **Superseded in part by:** ADR-016 (self-owned bus subscriptions + operational states; resolver stays `RUNNING` and publishes `waiting_for_positions` / `monitoring_positions`)
- **Related:** T-061 (`docs/TRACKER.md`); ADR-008 (service abstraction); ADR-016

## Context

The trading bot can open positions, monitor them via the CLOB WebSocket for take-profit / stop-loss exits, and close them via CLOB SELL. But Polymarket markets **resolve** — a weather market on "Will London be ≥ 22°C on July 10?" settles to YES=1 / NO=0 the moment the day ends, and the order book is frozen. Until this ADR, the bot had no detection of resolution:

- A resolved market whose position never crossed the take-profit / stop-loss threshold would sit forever with frozen prices (leg.current_price = 1.0 or 0.0).
- The only way out was the operator manually closing via Telegram, which is fragile and easy to forget.
- Winning tokens were never redeemed — the bot was leaving USDC on the table every time a market resolved.

The fix needs to:

1. **Detect** market resolution quickly (within minutes, not hours) so positions don't sit in a zombie state.
2. **Finalize** positions via the right on-chain action — **redeem** winning tokens (1 token = $1 USDC), not SELL them on a frozen order book.
3. **Survive transient failures** (RPC timeouts, gas estimation failures) with exponential-backoff retry, and surface permanent failures to the operator.
4. **Alert the operator** for non-happy-path cases (UMA disputes, redeem failures) so they can decide.

## Decision

A new `PositionResolverService` (T-061) detects resolution and finalises positions, structured as **six small PRs** (PR 1 schema + CRUD, PR 2 event types + models, PR 3 service skeleton + monitor unsubscribe fix, PR 4 decision logic, PR 5 redeem integration, PR 6 Telegram notifier + this ADR). The service is:

- **A `Service`, not a `Job`** — its poll cadence (15 min) is independent of the trading pipeline's 6h cadence, and the future WS fast-path is continuous, not cron-shaped. Same `Service` shape as the price monitor (ADR-008's "sub-task" pattern).
- **Gated on TWO conditions** for `RUNNING`: `config.enabled` (operator opt-in via `RESOLVER__ENABLED=true`) AND a non-empty watch list. The `PositionWatcher` calls `refresh()` on every `POSITION_OPENED` / `POSITION_CLOSED` event so the resolver transitions to `RUNNING` within one event-bus round-trip when the first position opens, and back to `STOPPED` when the last closes. This is the user's request: *"no need to run position resolver when we have no open positions."*
- **WS-first + poll-as-safety-net** for resolution detection. PR 4 ships the poll path (Gamma `/markets/{condition_id}` every 15 min); the CLOB WS fast-path is a future PR.
- **Owner of its own on-chain action.** The resolver calls `Redeemer.redeem(token_id, shares)` directly — it does NOT route through `TradingService._handle_close` (which is CLOB SELL and fails on a frozen order book). The redeem path is independent so the existing close pipeline is unchanged.
- **Idempotent.** The `mark_resolved_leg` CRUD call has `AND status = 'open'` so a re-run of the resolver (on a fresh poll) cannot overwrite a prior resolution. The position-level `_check_position` short-circuits if `position.status != "open"`.

The on-chain action is a **`Redeemer` Protocol** with a `MockRedeemer` shipped today. `py-clob-client` does not expose a `redeem()` method (verified at T-061 PR 5: the SDK is order-focused), so a real `web3.py`-based UMX/CTF implementation is a focused follow-up. The Protocol contract is fixed today so the substitution is one line in `main._build_services`.

The Telegram notifier gains three new event handlers — `POSITION_RESOLVED`, `POSITION_RESOLUTION_UNKNOWN`, `POSITION_REDEEM_FAILED` — so the operator is alerted for every resolution path (happy path, voided/disputed, redeem failure).

## Alternatives considered

**1. Extend the price monitor instead of a separate service.**
Rejected. Different I/O shape (WebSocket ticks vs. REST Gamma + on-chain redeem), different cadence (sub-second vs. 15-min), different event types, different test surface. Mixing them would conflate two responsibilities in one class with a 200+ line method.

**2. Route resolution through `TradingService._handle_close`.**
Rejected. The existing close path places a CLOB market SELL on a frozen order book — wasted work that fails. The resolver must call `clob.redeem` directly, not SELL.

**3. Use a `Job` with cron, not a `Service`.**
Rejected. The resolver is event-driven (it reacts to market resolution on a schedule shorter than the 6h trading pipeline) and a future WS fast-path is continuous, not cron-shaped. The `Service` abstraction (ADR-008) is the right home.

**4. Buy / sell winning tokens on CLOB instead of redeeming on-chain.**
Rejected. The CLOB order book is frozen at resolution. Even if a fill were possible, the price would be 0.99–1.00 with no taker fees on the winning side, vs. exactly $1.00 via redemption with no slippage. Redemption is strictly better.

**5. Skip the Telegram notifier and rely on logs.**
Rejected. The operator is a single person running this locally; Telegram push is the primary operator interface (ADR-006). Critical events (UMA disputes, redeem failures) MUST be loud.

**6. Ship a `web3.py`-based redeemer in the same PR as the resolver skeleton.**
Rejected. The web3.py integration involves ABI sourcing, gas estimation, transaction broadcasting, receipt waiting — meaningfully larger work than the resolver itself. Shipping the Protocol + mock first means the resolver's full flow is testable today; the real on-chain integration is a focused, reviewable follow-up.

## Consequences

**Positive:**
- The bot's full position lifecycle is now covered: open → monitor (take-profit / stop-loss) → resolve (new) → close / redeem.
- Operator is alerted for every resolution path (won, lost, mixed, invalid, redeem-failed) via Telegram.
- DRY_RUN parity out of the box (`MockRedeemer(simulated=settings.clob.dry_run)`) so the bot can be safely tested end-to-end before live mode.
- The `Redeemer` Protocol decouples the resolver from the on-chain implementation — swapping in a real `web3.py` backend is a one-line change in `main._build_services`.
- Idempotent at every layer: poll re-runs are no-ops, double-resolution is no-op, monitor leak fix handles WS subscription cleanup.

**Negative:**
- The bot still has 6+ open PRs' worth of work to be production-ready (the real `web3.py` redeemer, the CLOB WS fast-path, integration tests against a real resolved market).
- The Telegram notifier duplicates some payload-extraction logic across 5 handlers; a refactor to a single payload-dispatch table would be cleaner. Deferred — not worth the diff churn in this PR.
- The position-level `resolution_outcome` aggregate is derived at read time (via the `@property` on `Position`). A real production bot at scale may want a denormalised column for fast reporting; deferred until metrics show the bottleneck.
- The schema is "additive columns, wipe to migrate" — same as T-060a. A real migration framework is a future task.

## Implementation

- T-061 PR 1 (`769ebcf`): schema + CRUD foundation.
- T-061 PR 2 (`d9aac39`): event types + Pydantic models.
- T-061 PR 3 (`ee73406`): service skeleton + symmetric WS unsubscribe fix in `PositionMonitorService`.
- T-061 PR 4 (`90612fc`): decision logic (poll-driven Gamma lookup, per-leg outcomes, DB writes, event emission).
- T-061 PR 5 (`6f22f76`): on-chain redeem integration via `Redeemer` Protocol + `MockRedeemer`, retry with exponential backoff, DRY_RUN gate, `POSITION_REDEEM_FAILED` event.
- T-061 PR 6 (this PR): Telegram notifier handlers + this ADR + `docs/design.md` update.

## Open follow-ups (deferred, not part of T-061)

1. **CLOB WS fast-path** for resolution detection. Subscribing to the market channel and watching for price >= 0.99 ticks would give sub-second resolution detection in addition to the 15-min poll. The resolver skeleton already has the lifecycle in place to add a WS sub-task; the decision logic just needs an additional trigger.
2. **Real `web3.py` redeemer.** Drop-in replacement for `MockRedeemer` in `main._build_services`. Requires ABI sourcing (CTF + UMX), gas estimation, transaction broadcasting, receipt waiting, and a forked-mainnet or testnet integration test.
3. **Integration test against a real resolved market.** The unit tests cover the resolver end-to-end with mocked Gamma + DB, but a real resolved market on Polymarket (one leg won, one lost, one invalid) would be the final validation. Per T-061 R6.
4. **Redeem-failed retry job.** A separate scheduled job that re-attempts failed redeems on a backoff schedule. Currently a permanent failure is operator-action-only.
5. **Telegram notifier payload-dispatch refactor.** Consolidate the 5 handlers' payload extraction into a single dispatch table.

## References

- T-061 in `docs/TRACKER.md`
- ADR-006 (Telegram operator interface) — the notifier pattern
- ADR-008 (Service abstraction) — the lifecycle shape
- T-060a (schema cleanup) — the project's "wipe to migrate" pattern
- `docs/design.md` §3.2 (Services) — updated with this service
- `docs/design.md` §8.5 (Decision Log) — adds the ADR-009 entry
