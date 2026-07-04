# todo.md — T-054 complete; T-055 (next) operator's call

**Session Date:** 2026-07-04
**Branch:** `feature/price-monitor-service` (T-052 / T-053 / T-054 landed; pending commit + push per operator)
**Session Goal:** T-054 — add a Services status view in the Telegram operator bot alongside the existing Jobs (scheduler) view. **DONE.**

---

## Completed This Session

### T-054 — [feature] Services status in Telegram operator bot

**Status:** ✅ Closed 2026-07-04

**User-visible change:**
- Status submenu now shows two buttons: `🤖 Jobs` (renamed from `Scheduler`) and `🛎 Services`. Plus the existing back-to-main-menu button.
- The Services view lists every registered service (one per line) with an icon (⏸️ paused / 🟢 running / 🔄 starting / ❌ failed / ⚪ stopped), name, effective status word, `service_id`, `started_at`, and a truncated `last_error` if the service is `FAILED`. Read-only — no per-service control buttons (see "Decisions" below).

**Architectural change:**
- `ServiceRegistry` is now injected into the dispatcher via `dp.workflow_data["registry"]` (same pattern as the scheduler). Handlers receive it as a typed parameter and remain fully mockable in tests.
- `OperatorBot.__init__` and `OperatorBotService.__init__` each gained a `registry: ServiceRegistry` parameter; `main._build_services` passes the registry when constructing `OperatorBotService`.

**Decisions:**
1. Read-only Services view (no per-service Start/Stop/Restart). Killing a service out-of-band would bypass the bus wiring. Pause/resume is a process-wide "maintenance mode" concept — deferred.
2. Renamed `🤖 Scheduler` → `🤖 Jobs`. The callback action stays `scheduler` so deployed bots keep working.
3. `GlobalScheduler` appears in both the Jobs view and the Services view (intentional — the registry is the single source of truth for "what is the process currently running").

**Files (working tree, pending commit):**
- New: `src/weather_forecast/operator_bot/handlers/services.py` (~80 LoC), `tests/unit/operator_bot/test_services_handlers.py` (6 tests)
- Modified: `operator_bot/callbacks.py` (StatusCallback `action="services"`), `operator_bot/formatting.py` (`format_services`), `operator_bot/keyboards.py` (`services_keyboard` + Status submenu + label rename), `operator_bot/handlers/__init__.py` (re-export), `operator_bot/bot.py` (`build_dispatcher` + `OperatorBot.__init__` registry param), `services/telegrambot.py` (`OperatorBotService.__init__` registry param), `main.py` (passes registry), plus 5 test files (callback, formatting, keyboards, bot, main).

**Verification:**
- 825 unit tests pass (was 811, +14 new).
- `ruff check` + `ruff format` clean on every changed file.
- `mypy src/weather_forecast/operator_bot/ src/weather_forecast/main.py src/weather_forecast/services/telegrambot.py` — 0 errors.
- Coverage on new code: `format_services` 100%, `services_keyboard` 100%, `on_services_view` 100% (6 tests, all branches).

---

## Next Steps (operator's call)

1. **Commit + push T-054** on `feature/price-monitor-service`. Suggested:
   ```bash
   git add -A
   git commit -m "feat(operator_bot): add Services status view alongside Jobs (T-054)"
   git push
   ```
   Note: the rename of `🤖 Scheduler` → `🤖 Jobs` is the only user-visible behavior change; the `callback_data` wire format (`status:scheduler`) is unchanged so deployed bots keep working.
2. **T-020** — Live micro-trading mode: enable `DRY_RUN=false` only after operator is satisfied with dry-run signals and paper trading.
3. **Optional:** add a "maintenance mode" process-wide flag (R2 in handoff) — deferred until a real operational need surfaces.
4. **Optional:** filter `GlobalScheduler` out of the Services view (R4) — defer until operator feedback.
5. **Optional:** a "show full error" callback for failed services (R6) — defer until needed.

---

## Context

- **T-052 / T-053 ✅** — Position-lifecycle refactor (working tree, pending commit; see handoff R1). Split into `PositionMonitorService` (refresh-driven) + `PositionWatcher` (bus subscriber). Standardised the `Service` start/stop shape: subscriber/worker services override `start`/`stop`; loop-owner (bot) uses the base `_run` task.
- **T-054 ✅** — Services status in Telegram operator bot. The Services view is the natural follow-up to T-047/048/049 (services architecture) — exposes the `ServiceRegistry` in the operator interface.
- **Validation:** 825 unit tests; `ruff`/`ruff format` clean on changed files; `mypy` clean on changed source files (14 pre-existing errors in `engine/`, `health.py`, `fetcher/`, `models/market.py` are unrelated).
