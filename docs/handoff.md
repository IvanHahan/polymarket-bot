# handoff.md

> Methodology §4 — exactly 6 sections, in order, no additions. Status lives in
> `docs/tracker.md`; decisions live in ADRs / `docs/design.md` / module docstrings.

## Context Snapshot
- New direction this session: replace the T-015 APScheduler wrapper with a **global scheduler + Job base class** so future jobs can be registered, paused/resumed, and inspected. The Telegram operator bot will move **in-process** (reads the in-memory scheduler singleton) — this revisits ADR-006's separate-service decision.
- Operator decision: **no DB table for job state**. Pause/resume is in-memory only; the Telegram bot reads the `GlobalScheduler` singleton directly because it runs in the same process.
- Branch: `feature/global-scheduler` (branched off `main`). **T-044 ✅ complete and uncommitted in the working tree** (pending operator sign-off to commit).
- The operator bot (aiogram v3) from T-040..T-043 still exists as a separate compose service; T-045 will merge it in-process. T-046 adds the scheduler status screen.
- 585 unit tests pass (was 569, +31 new scheduler tests / -16 migrated). The pipeline and async DB layers are untouched.

## Active Task(s)
- **T-045 — [refactor] Run Telegram operator bot in-process with the scheduler.** Start the bot inside `scheduler.main()`'s asyncio loop when `settings.operator.enabled`; remove the standalone `scripts/operator_bot.py` and the `operator-bot` compose service; supersede ADR-006 with ADR-007. Graceful shutdown for both scheduler and bot.
- **T-046 — [feature] Scheduler status in Telegram bot.** Main menu `Status` → `Scheduler` submenu; list jobs with status/last-run/next-run/paused; Pause/Resume + Run now buttons. All reads come from `get_global_scheduler()`.

## Changes Since Last Session
- **`src/weather_forecast/scheduler/`** (new package, 4 files): `__init__.py` re-exports public API; `job.py` (`Job` ABC, `JobStatus` StrEnum, `JobResult`, `JobContext`, `Schedule`, `run()` wrapper); `jobs/trading_pipeline.py` (`TradingPipelineJob` wraps `run_pipeline()`); `scheduler.py` (`GlobalScheduler`, `JobSnapshot`, singleton accessors, `start_scheduler`, `main`).
- **`src/weather_forecast/scheduler.py`** (deleted): replaced by the package above. Old `Scheduler` class, `DEFAULT_TRIGGER_TIMES`, `start_scheduler`, `main` all superseded.
- **`tests/unit/scheduler/`** (new): `test_job.py` (6), `test_scheduler.py` (22), `jobs/test_trading_pipeline.py` (3). Old `tests/unit/test_scheduler.py` removed.
- **`pyproject.toml`** (+4): `[[tool.mypy.overrides]]` for `apscheduler.*` with `ignore_missing_imports = true`.
- **`docs/tracker.md`**: T-044 ✅, T-045/T-046 ⚪ added under new "Phase 8"; changelog row.

## Validation & Evidence
- `pytest --ignore=tests/integration` → **585 passed** in ~22s (was 569).
- `ruff check src/weather_forecast/scheduler tests/unit/scheduler` → clean; `ruff format --check` → clean (both files reformatted).
- `mypy src/weather_forecast/scheduler` → "Success: no issues found in 4 source files".
- Coverage on the new package: `__init__.py` 100%, `job.py` 99%, `jobs/trading_pipeline.py` 100%, `scheduler.py` 85%; **total 89%** (≥80% §6 gate). Uncovered lines are the `main()` blocking loop, defensive `ValueError` raises, and signal-handler body.
- Entry-point smoke: `python -c "from weather_forecast.scheduler import main; from weather_forecast.cli import main as c"` → imports OK; both callables resolve.

## Risks & Unknowns
- **R1. T-044 is uncommitted.** Working tree on `feature/global-scheduler` has the new package + deleted module + tests + `pyproject.toml`. Awaiting operator go-ahead to commit (Conventional Commit `refactor(scheduler): …`). Owner: operator.
- **R2. Pause/resume lost on restart (by design).** In-memory only per operator decision. If the operator later wants pause state to survive restarts, a small `scheduled_jobs` table or a JSON sidecar would be added — out of scope for now. Owner: operator. Review: if it becomes operationally painful.
- **R3. ADR-006 still says "separate compose service".** T-045 will supersede it with ADR-007 (in-process). Until then, docs/design.md and docker-compose.yml are slightly out of step with the T-044 direction — but T-044 doesn't touch the bot, so no live inconsistency yet. Owner: AI Assistant. Review: at T-045.

## Next Steps
1. **Commit T-044** on `feature/global-scheduler` (operator sign-off needed). Suggested message: `refactor(scheduler): global scheduler + Job base class (T-044)`.
2. **T-045** — merge the operator bot in-process: update `scheduler.main()` to start `OperatorBot` when `settings.operator.enabled`, remove `scripts/operator_bot.py` + the `operator-bot` compose service, author ADR-007 superseding ADR-006.
3. **T-046** — add the scheduler status screen to the Telegram bot (Status → Scheduler submenu; Pause/Resume/Run-now buttons) reading `get_global_scheduler()`.
