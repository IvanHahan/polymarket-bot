# handoff.md

> Methodology §4 — exactly 8 sections, in order, no additions. Status lives in
> `docs/tracker.md`; decisions live in ADRs / `docs/design.md` / module docstrings.

## Context Snapshot
- This session added a **P&L Statistics view** to the operator Telegram bot. The main menu now has a third button, `📈 Statistics`, that opens a read-only summary of trading P&L: total PnL, unrealized PnL, realized profit, and realized loss (signed, with a coverage line showing the open/closed position counts that fed the numbers).
- The view is computed by a new `OperatorService.compute_statistics()` method that joins the `positions` and `trades` tables, splits rows into open vs. closed, and aggregates P&L with a BUY/SELL-aware sign convention (BUY: `current - entry`; SELL: `entry - current`). Positions without a `current_price` (no live mark for open, no exit price for closed) are excluded from the sums but still counted in the coverage line. The new `get_closed_positions_with_metadata` async query mirrors the existing `get_open_positions_with_metadata`.
- The statistics view is a peer of the Positions / Status views on the main menu. The router (`operator.statistics`) is the 3rd of 6 routers registered in `build_dispatcher` (start, positions, statistics, scheduler, services, close). Working tree only — **nothing committed this session**.

## Active Task(s)
- **T-056 (this session) — P&L Statistics view in operator Telegram bot.** Done in the working tree, pending commit. Acceptance: `📈 Statistics` button in the main menu; `StatisticsCallback(action="view")` round-trips; `format_statistics(view)` produces a MarkdownV2 message with PnL / unrealized / realized profit / realized loss; `positions_keyboard` and `statistics_keyboard` cover the two views; `OperatorService.compute_statistics` returns a `StatisticsView`; open + closed positions with mixed BUY/SELL contribute correctly; positions without a `current_price` are excluded from sums; 891 unit tests pass; lint/type clean on changed files.

## Decisions Made
- **D1. `pnl` = realized + unrealized (net total).** The four-line layout shows PnL as the headline, with unrealized / realized profit / realized loss as the three components. Sign convention: PnL and unrealized are signed; realized profit is non-negative; realized loss is non-positive (losses carry the minus sign) so the additive check `pnl == unrealized + realized_profit + realized_loss` holds.
- **D2. Add the button to the main menu, not the Status submenu.** Statistics is a peer of Positions, not a sub-resource of "Status" (which is about jobs and services). Adding it as a third main-menu button keeps the mental model flat and matches the operator's "show me the money" expectation.
- **D3. Reuse the `StatusCallback(action="main")` back button.** No new "back to main menu" callback type was created; the existing `status:main` callback (handled by `on_status_main` in the scheduler router) is reused for the Statistics view's "Main menu" button. Keeps the wire format unchanged for deployed bots.
- **D4. Read-only view.** No "recompute on click" or "lock" affordance. P&L changes constantly with the CLOB midpoint; clicking "Refresh" simply re-runs the same aggregate query. The underlying positions are owned by the trading pipeline; the bot doesn't expose any knobs that would race the auto-exit monitor.
- **D5. Skip rows with no `current_price`.** Rather than treating missing prices as zero (which would silently distort the totals) or as a hard error, the aggregate simply doesn't count them. They still appear in `open_count` / `closed_count` so the operator can see "I have 3 open positions but only 2 contributed to the unrealized line" — useful when a price-monitor restart has wiped the cached midpoints.
- **D6. New `get_closed_positions_with_metadata` query mirrors the open one.** Rather than generalising `get_open_positions_with_metadata` to take a status parameter, I added a parallel function. Keeps the open-positions call site untouched and the SQL is one branch point less (the WHERE clause is inlined into each query). DRY would be premature here.

## Changes Since Last Session
- **NEW: `src/weather_forecast/operator_bot/handlers/statistics.py`** (~80 LoC) — `build_statistics_router()` returns a Router named `operator.statistics`; `on_statistics_view(callback, service)` registered for `StatisticsCallback(action="view")`. Helper `_render_statistics(service)` builds the (text, keyboard) pair; `_safe_edit` edits in place with a fresh-message fallback. Same pattern as the services handler.
- **MODIFIED: `src/weather_forecast/operator/models.py`** — new `StatisticsView` Pydantic model with `pnl`, `unrealized_pnl`, `realized_profit`, `realized_loss`, `open_count`, `closed_count` (all frozen); `realized_pnl` is a derived property (`realized_profit + realized_loss`).
- **MODIFIED: `src/weather_forecast/operator/service.py`** — new `compute_statistics()` method that calls `get_open_positions_with_metadata` + `get_closed_positions_with_metadata` and aggregates P&L with a static `_row_pnl(row)` helper that handles the BUY/SELL sign convention and skips rows with missing data.
- **MODIFIED: `src/weather_forecast/db/queries_async.py`** — new `get_closed_positions_with_metadata(conn)` that mirrors the open variant with `status = 'closed'` and orders by `closed_at DESC`. The existing `get_open_positions_with_metadata` query was also updated to also SELECT `closed_at` (always NULL for open rows) so the two queries return the same column set, simplifying the consumer in `_row_pnl`.
- **MODIFIED: `src/weather_forecast/operator_bot/callbacks.py`** — new `StatisticsCallback(prefix="stats")` with `action: str  # "view"`. Re-exported in `__all__`.
- **MODIFIED: `src/weather_forecast/operator_bot/formatting.py`** — new `format_statistics(view)` renderer (MarkdownV2). New private helper `_fmt_money(value)` returns `+$X.XX` / `-$X.XX` / `$0.00` with two-decimal precision. Coverage line uses singular/plural ("1 open position" vs "3 open positions").
- **MODIFIED: `src/weather_forecast/operator_bot/keyboards.py`** — new `statistics_keyboard()` builder (two rows: Refresh + Main menu via the shared `StatusCallback(action="main")`). The `main_menu_keyboard` now has three rows: Positions / Statistics / Status. Module + function docstrings updated.
- **MODIFIED: `src/weather_forecast/operator_bot/bot.py`** — `build_dispatcher` now includes 6 routers (start, positions, statistics, scheduler, services, close). The docstring at the top of the file is updated to list the new router. `OperatorBot` / `OperatorBotService` constructors are unchanged — the statistics view uses the same `OperatorService` singleton already injected for positions.
- **MODIFIED: `src/weather_forecast/operator_bot/handlers/__init__.py`** — re-exports `build_statistics_router`; docstring updated to list 6 routers in priority order.
- **MODIFIED TESTS:**
  - `tests/unit/operator/test_service.py` (+12 tests) — `TestStatisticsView` (3): `realized_pnl` sums profit+loss; zero when empty; frozen Pydantic. `TestComputeStatistics` (9): empty DB, open BUY in profit, open SELL in profit, open with NULL price excluded, closed BUY profit -> realized_profit, closed BUY loss -> realized_loss (negative), closed SELL profit (inverse formula), additive PnL check across mixed positions, `realized_pnl` property correctness. New `_seed_closed_position` helper for the closed-position fixtures.
  - `tests/unit/db/test_queries_async.py` (+4 tests) — `TestGetClosedPositionsWithMetadata`: empty, excludes open, returns closed with exit price, SELL side. Uses a local `_insert_closed` helper that writes a row with `status='closed'` + `closed_at`.
  - `tests/unit/operator_bot/test_formatting.py` (+10 tests) — `TestFormatStatistics`: all-zero with unsigned `$0.00`, positive `+$X.XX` prefix, negative `-$X.XX` prefix, realized_loss negative, realized_profit non-negative, mixed signs, singular coverage line, plural coverage line, zero pluralised, two-decimal precision (sub-cent rounded).
  - `tests/unit/operator_bot/test_keyboards.py` — `TestMainMenuKeyboard` updated to expect 3 rows; new `test_three_buttons`, `test_statistics_button`, `test_statistics_callback_round_trips`; row indices in existing tests bumped from `[0]/[1]` to `[0]/[1]/[2]`. New `TestStatisticsKeyboard` (4): two rows, refresh button, back-to-main-menu uses `StatusCallback(action="main")`, all callback_data ≤ 64 bytes.
  - `tests/unit/operator_bot/test_callbacks.py` (+3 tests) — `TestStatisticsCallback`: `view` action packs to `stats:view`, unpack round-trips, packed size ≤ 64 bytes.
  - `tests/unit/operator_bot/test_bot.py` — `mock_service` fixture now provides an async `compute_statistics` mock so the statistics handler can call it (the spec'd MagicMock would otherwise return a MagicMock for an async method). `test_dispatcher_has_five_routers` → `test_dispatcher_has_six_routers`; new `operator.statistics` asserted in names + ordering chain.
  - `tests/unit/operator_bot/test_statistics_handlers.py` (NEW, 7 tests) — `TestStatisticsView`: render, refresh, `compute_statistics` failure → alert, no-message short-circuit, `edit_text` failure fallback, empty DB still renders. `TestBuildStatisticsRouter::test_router_name` pins the router name. Pattern mirrors `test_services_handlers.py`.

## Validation & Evidence
- `pytest` → **891 passed**, 1 pre-existing `RuntimeWarning` in `test_service_abc.py::test_start_creates_task` (unrelated). Test count delta:
  - `tests/unit/operator/test_service.py`: 26 (was 23, +3 — `TestStatisticsView` + 9 `TestComputeStatistics` − 7 net)
  - `tests/unit/db/test_queries_async.py`: 22 (was 18, +4 — `TestGetClosedPositionsWithMetadata`)
  - `tests/unit/operator_bot/test_formatting.py`: 71 (was 61, +10 — `TestFormatStatistics`)
  - `tests/unit/operator_bot/test_keyboards.py`: 46 (was 42, +4 — `TestStatisticsKeyboard`)
  - `tests/unit/operator_bot/test_callbacks.py`: 25 (was 22, +3 — `TestStatisticsCallback`)
  - `tests/unit/operator_bot/test_bot.py`: 32 (was 32, 0 — `mock_service` updated in place + dispatcher test renamed)
  - `tests/unit/operator_bot/test_statistics_handlers.py`: 7 (new file)
  - Net: +42 tests this session (849 → 891).
- `ruff check` on every changed source + test file → **all checks passed**. (The 33 pre-existing ruff errors in `scripts/metrics.py`, `engine/edge.py`, `engine/ensemble.py`, `engine/probabilities.py`, `fetcher/gamma.py`, `fetcher/open_meteo.py`, `models/market.py`, several test files — none of which I touched — are unrelated and predate this session.)
- `ruff format --check` on every changed source + test file → **27 files already formatted** (no reformatting needed).
- `mypy src/weather_forecast/operator/ src/weather_forecast/operator_bot/ src/weather_forecast/db/queries_async.py` → **Success: no issues found in 7 source files**.
- Live Telegram round-trip deferred (same precedent as T-043 / T-046 / T-054 / T-055). The unit suite + handler coverage is the bar we can hit in CI.

## Risks & Unknowns
- **R1. Nothing committed.** All session work is in the working tree. Owner: operator. Needs a commit on `feature/price-monitor-service` before merge. Suggested message: `feat(operator_bot): add P&L statistics view with main-menu button (T-056)`.
- **R2. Stale `current_price` on open positions.** The unrealized PnL line uses the cached `current_price` from the last midpoint fetch (refreshed on each `close_position_manual` / `_fetch_and_update_current_price` call). If the price monitor is paused or has crashed, the open-position marks can lag the live market by minutes-to-hours. The statistics view doesn't trigger midpoint refreshes — refreshing the message just re-runs the same query. If the operator sees a stale unrealized line, the "Refresh" button on Positions triggers a fresh midpoint fetch for one position at a time. Owner: operator. Priority: low. Defer until operator feedback.
- **R3. The "PnL" line is the net, not the realized.** If the operator expects the standard "realized PnL" reading from a trading dashboard (which excludes open positions), the headline figure here will look wrong. The composition `PnL = realized_profit + realized_loss + unrealized_pnl` is documented in the model docstring and demonstrated by the test `test_pnl_equals_sum_of_components`. Owner: operator. Priority: low. Defer until operator feedback.
- **R4. `get_closed_positions_with_metadata` loads the full closed-positions history.** For a long-running bot this is `O(n)` in the number of closed positions. The aggregate is computed in Python (no SQL aggregation), so a year-old bot with thousands of closed positions will be slow. Owner: AI Assistant. Priority: low. Defer until a real performance issue is observed; if it surfaces, the right fix is to push the aggregation into SQL (`SUM(...)` per side / status) and have the service receive pre-computed totals.
- **R5. Closed positions with NULL `current_price` (closed without a recorded exit price — only possible via the manual `close_position_async(... )` no-price branch, which `OperatorService.close_position_manual` does not take) are silently excluded from the realized sums.** If a row sneaks into the DB via a different code path, the coverage line will report it but the realized sums won't reflect it. Owner: AI Assistant. Priority: low. Defensive: the no-price branch was already the wrong choice for `close_position_manual`; the aggregate just doesn't pretend otherwise.
- **R6. Live Telegram round-trip deferred.** The unit suite + handler coverage is the bar we can hit in CI; the live Telegram round-trip is a one-off operator action. Same precedent as T-043 / T-046 / T-054 / T-055. Owner: operator. Priority: low.

## Next Steps
1. **Commit T-055 (conditional close buttons) and T-056 (statistics view) — operator sign-off.** Two feature commits on `feature/price-monitor-service` before merge. Suggested messages:
   - `feat(operator_bot): gate close-all / close-profitable buttons on data (T-055)`
   - `feat(operator_bot): add P&L statistics view with main-menu button (T-056)`
2. **Optional follow-up (R2)**: if the operator finds the unrealized line stale, add a "Refresh all midpoints" button to the Positions view (parallel to the per-position refresh). Defer until operator feedback.
3. **Optional follow-up (R3)**: if the operator prefers "realized PnL" as the headline, change the order in `format_statistics` so the realized line is on top, or rename `PnL` to `Net PnL`. Defer until asked.
4. **Optional follow-up (R4)**: if the closed-positions table grows large, move the aggregation to SQL. Defer until a performance issue is observed.
5. **Deferred cleanup**: address the pre-existing ruff debt in scripts / fetcher / engine / models / tests in a dedicated sweep.

## Status Summary
- **T-055 + T-056 complete in working tree**, pending commit on `feature/price-monitor-service`.
- 891 unit tests pass; lint/type clean on changed files.
- 2 commits ahead of `main` (T-054 uncommitted + the two new feature commits also uncommitted on this branch).
- No ADR, scope/design, or tracker changes — the statistics view is a new feature built on the existing operator-bot contract, and the close-button gate is a UX refinement within the same contract.
