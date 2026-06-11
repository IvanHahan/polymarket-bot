# todo.md

**Session Date:** 2026-06-12 (next session)
**Time Budget:** 1-2 hours
**Session Goal:** Land the bootstrapped doc changes on `main`, ship the T-025 CLI fix as a PR, and decide on T-026.

---

## Purpose

Session-specific subset of `tracker.md` for the next session. The previous session (2026-06-11) finished T-025 on a local branch, bootstrapped `AGENTS.md` / `docs/handoff.md` / `docs/todo.md`, and surfaced a pre-existing bug. This todo picks up from there.

---

## Active Tasks for This Session

### T-025 — Wire up empty CLI entry points (carry-over: ship it)

**From tracker.md:**
- Acceptance criteria: ✅ all met on `fix/cli-entry-point` @ `c453c62`
- Status: ✅ 100% locally, but unmerged into `main`, uncommitted AGENTS.md + doc bootstraps

**Session-specific notes:**
- Local branch `fix/cli-entry-point` is clean, committed, and tests pass.
- `AGENTS.md` and the doc bootstraps are sitting in the working tree on `main` (uncommitted).
- Decision: commit doc bootstraps on `main` first, then merge / rebase T-025, then push.

**Expected progress this session:**
- Commit the doc bootstrap on `main` (small).
- Push `fix/cli-entry-point` and open a PR (or merge directly if operator prefers).
- Close T-025 fully.

### T-026 — Make `polymarket_private_key` optional in dry-run (operator decision)

**From tracker.md:**
- Not yet in `tracker.md`; needs to be added.
- Acceptance criteria (proposed):
  - `Settings.polymarket_private_key: Optional[str] = None` (with `min_length` removed)
  - `trader/clob.py` and any other consumer handle `None` cleanly (no order submission path executed) when key is missing
  - `scripts/health.py` reports wallet key status without crashing
  - `.env.example` documents the key as "required only when `DRY_RUN=false`"
  - Unit + integration tests for both branches
  - Bot boots on fresh checkout with just `DRY_RUN=true`

**Session-specific notes:**
- Out of scope of T-025 — operator's call whether to start this session.
- This is a design change: it changes the contract between config and trader. Worth a short ADR if accepted.
- Risk: hidden consumers of the key (search for `polymarket_private_key` across `src/`).

**Expected progress this session:**
- Decide: start T-026, or defer to a later session.
- If starting: add it to `tracker.md` as `🔵 0%`, audit consumers, propose patch.

---

## Session Priorities

**Must complete (P0):**
- T-025 ship: commit doc bootstrap, push branch, open PR (or merge).

**Should complete (P1):**
- Decide T-026 scope: in-session vs. later.

**Could complete if time (P2):**
- T-026 implementation (audit + patch + tests).

---

## Context for This Session

**What happened last session:**
- T-025 finished: `cli.py` + `__main__.py` wired up; `tests/unit/test_cli.py` adds 2 regression tests; 392 unit tests pass.
- AGENTS.md created at repo root (lean, large-project shape).
- docs/handoff.md and docs/todo.md bootstrapped from methodology templates.
- T-025 changelog row added to docs/TRACKER.md.
- Pre-existing bug surfaced during smoke test: `Settings.polymarket_private_key` is required even when dry-run is on.

**Current blockers/dependencies:**
- None blocking T-025 ship.
- T-026 has no dependencies but should not start without operator sign-off (design change).

**Environment notes:**
- Working tree currently has uncommitted changes (AGENTS.md, handoff.md, todo.md, tracker.md edits). Commit before switching branches.
- No `.env` on disk; integration tests that hit live APIs skip on this machine (conftest gates them).

---

## Success Criteria for This Session

By end of session, we should have:
- [ ] Doc bootstrap committed on `main`
- [ ] `fix/cli-entry-point` pushed and PR opened (or merged)
- [ ] T-026 added to `tracker.md` with status `🔵` (if starting) or documented as deferred
- [ ] `docs/handoff.md` updated with this session's outcome
- [ ] Fresh `docs/todo.md` for the session after

If we don't complete everything:
- Minimum viable: commit doc bootstrap + push T-025. Everything else is optional.

---

## Time Boxing

- Commit doc bootstrap on `main`: 10 min
- Push + PR for T-025: 15 min
- Operator decision on T-026: 5 min
- T-026 implementation (if started): 60-90 min
- Buffer: 20 min

**Total:** ~2 hours budget; minimum viable path is 25 min.

---

## Notes & Reminders

**Before starting:**
- [ ] Read `docs/handoff.md` (this file's sibling) for full context
- [ ] `git status` to confirm working tree state
- [ ] Confirm operator's intent on T-026 (start or defer)

**During session:**
- [ ] Run `pytest --ignore=tests/integration` after any code change
- [ ] Run `ruff check . && ruff format --check .` and `mypy src` after any code change
- [ ] Update `docs/TRACKER.md` as tasks progress
- [ ] Flag any new risks or decisions inline in `docs/handoff.md`

**After session:**
- [ ] Generate Closing Report (in `docs/handoff.md` per §4)
- [ ] Update `docs/TRACKER.md` with status / evidence
- [ ] Commit and push changes
- [ ] Create fresh `docs/todo.md` for next session
