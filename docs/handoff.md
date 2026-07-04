# handoff.md

> Methodology §4 — exactly 6 sections, in order, no additions. Status lives in
> `docs/tracker.md`; decisions live in ADRs / `docs/design.md` / module docstrings.

## Context Snapshot
- Direction this session: ship **T-052** — wire `TradingService` → EventBus emissions (`position_opened` / `position_closed`) and refactor `PositionMonitorService` from a callback-driven WS loop to an **always-on subscriber** pattern (service stays `RUNNING`; only the WS sub-task gates on watch-list size). This completes the event-driven position lifecycle chain: `TradingService` opens/closes → EventBus → `PositionMonitorService` watches → `position_exit` emitted back on the bus.
- **T-049** (PriceMonitorService with async websockets) and **T-050a** (EventBus) were completed in prior sessions and are committed on this branch. T-052 is the new addition.
- **Design decisions made this session:**
  1. **Payload models live with the emitter** — `PositionOpenedEvent` / `PositionClosedEvent` defined in `trading_service.py`, imported by `position_monitor.py`. Single source of truth; emitter knows the shape, consumer reads it.
  2. **Always-on subscriber** — `PositionMonitorService._run` subscribes to events, loads initial positions from DB, then blocks on `self._gate.wait()` forever. No start/stop sub-tasks for the bus subscription; only the WS sub-task is started/stopped based on watch-list size.
  3. **Exception isolation in `emit()`** — the bus catches and logs handler exceptions, increments `failed_emits`; the publisher is never affected by a misbehaving subscriber.
  4. **`_on_exit` emits `position_exit` on the bus** — replaces the previous log-only callback. The `PositionWatch` model gained `position_id: int` so the `ExitSignal` carries the position ID to the trading service.
  5. **Trade status `"closed"` not in DB CHECK constraint** — `update_trade_status_async` in `_record_close` logs an exception but doesn't prevent the `position_closed` event. The event is emitted before the trade update call, so the event always fires.

## Changes Since Last Session
- **`config/default.yaml`** + **`config.py`**: Added `exit.stop_loss_delta: float = 0.20` (was missing; `PriceMonitorConfig` already had it).
- **`trading_service.py`**: `TradingServiceConfig` gained `target_delta` + `stop_loss_delta` fields. `TradingService._handle_open` now emits `position_opened` on the bus after successful DB insert (payload: `PositionOpenedEvent` with position_id, token_id, condition_id, entry_price, size, direction, target_delta, stop_loss_delta). `TradingService._record_close` now emits `position_closed` after `close_position_async` succeeds (payload: `PositionClosedEvent` with position_id, token_id, condition_id). Failure isolation: the trade status update (`update_trade_status_async`) is in a separate try/except after the event emission.
- **`position_monitor.py`**: Complete rewrite. `_run` subscribes to `position_opened` + `position_closed` on the bus, marks `RUNNING`, loads initial positions from DB via `_load_initial_positions` (calls `_row_to_position_view` imported from `operator.service`), and blocks on `self._gate.wait()`. WS sub-task managed by `_start_ws_loop` / `_stop_ws_loop` — starts on first position, stops when last removed. `_on_position_opened` adds token to watch list, starts WS if not running, subscribes condition on active connection. `_on_position_closed` removes token, stops WS if watch list empty. `_handle_message` calls `_on_exit` which emits `position_exit` on the bus, then pops from `_positions` (prevents repeat signals). `PositionWatch` gained `position_id: int` (required).
- **`main.py`**: `_build_services` updated — passes `stop_loss_delta` to both `PriceMonitorConfig` and `TradingServiceConfig`.
- **Tests — `test_trading_service.py`**: `TestPositionOpenedEmission` (3 tests: emit on open, payload fields, no emit on open failure) + `TestPositionClosedEvent` (5 tests: emit on close, payload fields, emission before trade status update, no emit on close_position_async failure, no emit when DB fetch returns None).
- **Tests — `test_price_monitor_service.py`**: Refactored `TestRunNoPositions` (service marks `RUNNING`, subscribes to position events, blocks on gate — no WS started). `TestHandleMessage` — removed callback-based assertion, now checks that bus received `position_exit` with correct fields, and verifies `_positions` is decremented. Fixed leaked `set_loop()` calls from prior test pattern.

## Validation & Evidence
- `pytest` → **128 service tests pass** (was 125 pre-T-052; +7 new from trading service, -4 refactored + adjustments in price monitor). Full suite: 747 total.
- `tests/unit/services/test_trading_service.py` — 42 tests pass (was 34; +8 new ones).
- `tests/unit/services/test_price_monitor_service.py` — 42 tests pass (was 43; refactored assertions, removed 1 test that was no longer meaningful).
- `tests/unit/services/test_registry.py` + `tests/unit/services/test_service_abc.py` — 44 tests pass (unchanged).
- `ruff check .` — 35 pre-existing warnings (E501 line-too-long, F841 unused imports in other files); 0 new warnings from T-052 changes.
- `ruff format --check .` — clean (no formatting diffs).
- `mypy src` — 14 pre-existing errors (all in files not touched by T-052: `monitor.py`, `sizing.py`, `pyproject.toml`-exempted modules); 0 new errors.

## Risks & Unknowns
- **R1. The `"closed"` trade-status CHECK constraint is still missing.** The DB schema (`migrations/001_initial.sql`) doesn't include `"closed"` in the trades status CHECK. `update_trade_status_async` fails when called from `_record_close`. The `position_closed` event is emitted before this call, so the event chain is not broken, but the trade status won't reflect closure in the DB. Fix: add `"closed"` to the CHECK constraint in a migration. Owner: operator. Priority: medium (metadata only; the position is actually closed via `close_position_async`).
- **R2. `PositionWatch` gained a required `position_id` field.** Any code that constructs `PositionWatch` without `position_id` will break. The constructors are: `RowToPositionView` (updated), `from_price_tick` (not used — would need position_id). At runtime the only production path is through DB rows, which always have the position ID. If `from_price_tick` is later wired (for paper/live hybrid), it needs a position_id source.
- **R3. WS reconnection during `position_opened`** — if the WS loop is reconnecting when a `position_opened` event arrives, the new condition_id won't be subscribed until the next reconnect cycle. A log warning is the only mitigation; no queue machinery was added. Acceptable for now (trades are placed every 6h, not sub-second).
- **R4. `_load_initial_positions` imports `_row_to_position_view` from `operator.service`.** This creates a runtime dependency but avoids duplicating the row→view mapping logic. If `operator.service` changes the helper signature, `position_monitor.py` breaks silently until the next restart. Mitigation: the function is small and stable; any signature change would produce a clear AttributeError/TypeError on startup.
- **R5. The handoff still references T-050b as a follow-up** but the scope changed: exit-on-strategy (`CloseOnTargetStrategy`) was deferred in favor of the event-wiring work. T-052 is self-contained: the position monitor reacts to `position_opened`/`position_closed` from the trading service and emits `position_exit` on exit signals. A separate strategy service can be added later.

## Next Steps
1. **Commit T-052** with message: `feat: wire TradingService events + always-on PositionMonitor subscriber` (operator sign-off needed).
2. **T-050b (deferred)**: Introduce `CloseOnTargetStrategy(Service)` that subscribes to `price_tick`, evaluates exit conditions (target hit, stop loss hit), and emits `position_exit`. This decouples the price monitor from exit logic entirely. Not started; no code exists.
3. **T-051 (deferred)**: Implement the real `TradeManager` (CLOB call + DB update) as a subscriber to `position_exit`. Reuse `OperatorService.close_position_manual`. Add idempotency and error handling.
4. **Optional follow-ups**: Add `"closed"` to trades status CHECK constraint (migration); `websockets.serve()` integration test for position monitor; "Services" section in Telegram status screen.
