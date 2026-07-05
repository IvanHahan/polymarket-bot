# handoff.md

> Methodology §4 — exactly 8 sections, in order, no additions. Status lives in
> `docs/tracker.md`; decisions live in ADRs / `docs/design.md` / module docstrings.

## Context Snapshot
- This session added **fee-aware take-profit logic to the position monitor**. The take-profit was previously price-only (`_should_exit` fired when price moved by `target_delta`, regardless of fees). The operator pointed out that under the conservative taker-fee model (weather 0.05, crypto 0.07), a small price move can be entirely consumed by the open + close fees — so a price-target hit could lock in a small net loss. The new logic requires **both** the price target AND a positive net P&L (after the open-leg fee already paid plus the estimated close-leg fee) before the take-profit fires.
- The position monitor's `PositionWatch` dataclass gains `fee_rate` (denormalized from the trade at open time) and `open_fee` (snapshotted from `positions.fees_paid` at refresh time). The new helpers `_gross_pnl` and `_estimated_net_pnl` compute the P&L the operator would actually realize if the position closed at the current price. Stop-loss stays price-only — we cut losses fast, we don't wait for fees to "recover".
- All other fee-accounting work from the previous sessions (T-057 v1 and v2: position-row fees, fee-aware P&L, statistics view) is unchanged. This session layers fee awareness on the exit-decision logic.

## Active Task(s)
- **T-058 (this session) — fee-aware position monitor take-profit.** Done in the working tree, pending commit. Acceptance: `_should_exit` requires positive net P&L after estimated close fee + open fee; stop-loss stays price-based; `PositionWatch` carries `fee_rate` and `open_fee`; `refresh` populates them from `PositionView`; 929 unit tests pass; lint/format/type clean on changed files.

## Decisions Made
- **D1. Two-check take-profit: price target AND positive net P&L.** The fee-aware check uses the **estimated** close leg fee (computed from `positions.fee_rate` and the current price) plus the **already-paid** open leg fee. If the position would close at a net profit (`_estimated_net_pnl > 0`), the take-profit fires when the price target is also hit. If the net P&L is negative, the price target alone doesn't trigger — we wait for the position to actually become profitable after fees.
- **D2. Stop-loss stays price-only.** When a position is moving against us, we want to cut losses fast. Waiting for fees to "recover" by holding the position would be a textbook error. The fee on the closing order is paid regardless and is recorded in `positions.fees_paid` at close time.
- **D3. Pre-fee-tracking positions (NULL `fee_rate`) skip the fee check.** These are dev artefacts from before the fee-tracking migration. For them, `_estimated_net_pnl` returns the gross P&L, so the existing price-target behavior is preserved. Real positions (fee-tracked since the migration) get the fee-aware check.
- **D4. The check uses `_estimated_net_pnl > 0`, not a configurable target.** The user's framing was "before profit appears" — so the bar is "is this position actually profitable right now?" Anything positive passes. This is a strict-but-correct interpretation; if the operator wants a higher net-P&L target (e.g. "exit only when net P&L >= 5% of size"), that's a future config field. Defer.
- **D5. Close-fee estimate uses the conservative-taker model** (`compute_taker_fee(size, current_price, fee_rate)`). This matches how the close fee is recorded at close time, so the position monitor's estimate equals the actual fee (assuming the order fills at the current price). If the CLOB ends up charging a different fee, the recorded `positions.fees_paid` reflects reality; the monitor's estimate was just a gate, not a P&L number.

## Changes Since Last Session
- **MODIFIED: `src/weather_forecast/services/position_monitor.py`**
  - New import: `from weather_forecast.engine.fees import compute_taker_fee`.
  - `PositionWatch` dataclass: new `fee_rate: float | None = None` and `open_fee: float = 0.0` fields. Docstring updated to explain the take-profit fee-aware semantics and the stop-loss price-only semantics.
  - New module-level helpers `_gross_pnl(position, current_price)` and `_estimated_net_pnl(position, current_price)`. The first returns the gross mark-to-market P&L (signed by direction); the second subtracts the open-leg fee + estimated close-leg fee. For pre-fee-tracking positions (`fee_rate is None`), the net P&L is just the gross P&L.
  - `_should_exit`: now two checks. First, the existing price target (`current >= entry + target_delta` for BUY_YES, `current <= entry - target_delta` for BUY_NO). Second, the new net P&L check (`_estimated_net_pnl > 0`) — only enforced when `fee_rate is not None`. Both must pass.
  - `_should_stop_loss`: unchanged. Still price-only.
  - `refresh`: the `PositionWatch` is now constructed with `fee_rate=view.fee_rate` and `open_fee=view.fees_paid` (both already surface on `PositionView` from the v2 refactor — no new query work needed).
- **MODIFIED TESTS:**
  - `tests/unit/services/test_price_monitor_service.py`:
    - `_watch` helper extended with `fee_rate: float | None = None` and `open_fee: float = 0.0` kwargs.
    - New `TestShouldExitFeeAware` class (5 tests):
      1. `test_price_target_hit_but_net_negative_does_not_exit` — entry 0.50, size 100, fee_rate 0.05, target 0.01, open fee 1.25. At 0.51, gross 1.00 < open 1.25 + close 1.25 = 2.50 → no exit. At 0.60, net positive → exit.
      2. `test_exit_fires_when_price_target_and_fees_both_covered` — happy path, target 0.20 hit at 0.70, net 17.70 → exit.
      3. `test_zero_fee_rate_skips_fee_check` — `fee_rate=None` and `fee_rate=0.0` paths both bypass the fee check.
      4. `test_buy_no_direction_also_fee_aware` — SELL-side (BUY_NO) positions use the same formula.
      5. `test_high_size_makes_fees_meaningful` — size 10000, target 0.01, open fee 125. At 0.51 net -149.95 → no exit; at 0.55 net 251.25 → exit. Demonstrates the fee check is meaningful at production sizes.

## Validation & Evidence
- `pytest` → **929 passed**, 1 pre-existing `RuntimeWarning` in `test_service_abc.py` (unrelated). Test count delta:
  - `tests/unit/services/test_price_monitor_service.py`: 47 (was 42, +5 `TestShouldExitFeeAware`).
  - Net: +5 tests this session.
- `ruff check` on `position_monitor.py` and `test_price_monitor_service.py` → **all checks passed**.
- `ruff format --check` on the same files → **already formatted** (auto-formatted during this session).
- `mypy src/weather_forecast/services/position_monitor.py` → **Success: no issues found in 1 source file** (after fixing a duplicate `_should_stop_loss` definition that was left over from the edit).
- Live WebSocket round-trip deferred (no live Polymarket connection in CI). The fee-aware exit logic is fully unit-tested via the new `TestShouldExitFeeAware` class.

## Risks & Unknowns
- **R1. Nothing committed.** All session work is in the working tree. Owner: operator. Needs a commit on `feature/price-monitor-service` before merge. Suggested message: `feat(position_monitor): fee-aware take-profit (T-058)`.
- **R2. The fee-aware check uses the current-price estimate.** If the close order fills at a worse price than the current tick (slippage), the actual realized net P&L is lower than the monitor's estimate. The conservative-taker model is already pessimistic (assumes full size as taker), but a slippage-aware variant is a future enhancement. For paper trading, the monitor's estimate equals the recorded fee.
- **R3. Stop-loss is still price-only.** A position that hits the stop-loss threshold will close even if the net loss is larger than the gross loss would suggest. The close fee is paid on the closing order (which is a taker fill in a stop-loss scenario) and recorded at close time. The user accepted this — the rationale is "cut losses fast". If the operator later wants a fee-aware stop-loss too, that's a separate change (deferred).
- **R4. The check is `> 0`, not `>= some_target`.** A position that closes at $0.01 net profit will trigger exit. The user said "before profit appears" — interpreted as "whenever it's actually profitable". If a higher net-P&L target is desired, that's a config field change (deferred).
- **R5. Live WebSocket round-trip deferred.** Same precedent as T-043 / T-046 / T-054 / T-055 / T-056 / T-057. The fee-aware take-profit will be live on the next bot restart with paper trading.

## Next Steps
1. **Commit T-058 — operator sign-off.** One feature commit on `feature/price-monitor-service` before merge. Suggested message: `feat(position_monitor): fee-aware take-profit (T-058)`.
2. **Optional follow-up (R2)**: make the close-fee estimate aware of slippage (track a short rolling price history per position and use the conservative price for the estimate). Defer until live trading.
3. **Optional follow-up (R3)**: add a fee-aware stop-loss (e.g. exit when the projected net loss exceeds a threshold, not just on price). Defer until the operator asks.
4. **Optional follow-up (R4)**: replace the `> 0` check with a configurable `target_net_pnl` field. Defer until the operator wants a higher profit target.
5. **Deferred cleanup**: address the pre-existing ruff debt (N806 in `test_clob.py`, B017 in test_bias / test_noaa / test_health / test_ensemble) in a dedicated sweep.

## Status Summary
- **T-058 complete in working tree** (fee-aware take-profit), pending commit on `feature/price-monitor-service`.
- 929 unit tests pass; lint/format/type clean on every file I touched this session.
- 1 commit ahead of `main` (T-054 landed, T-055 / T-056 / T-057 v1 / T-057 v2 / T-058 uncommitted on this branch).
- No ADR, scope/design, or tracker changes — the fee-aware exit is a refinement of the existing take-profit logic. The binding decision is now "take-profit requires positive net P&L after fees" (D1) and "stop-loss is price-only" (D2). If the operator wants this captured formally, an ADR can be written in a follow-up.
