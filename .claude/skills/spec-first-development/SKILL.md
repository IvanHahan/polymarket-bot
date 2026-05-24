---
name: spec-first-development
description: Use this skill whenever doing implementation work on the split-bill project. Enforces that work stays anchored to docs/SCOPE.md, docs/DESIGN.md, docs/PLAN.md, and docs/TRACKER.md — consult them before coding, raise drift with the user before deviating, and mark tasks done in TRACKER + PLAN when complete.
---

# Spec-first development

This project is documented before it is coded. Four files in `docs/` are the source of truth:

- `docs/SCOPE.md` — what we're building, what's in/out, success criteria, milestones.
- `docs/DESIGN.md` — architecture, data model, flows, technical decisions.
- `docs/PLAN.md` — ordered list of high-level tasks with dependencies and "done when" criteria.
- `docs/TRACKER.md` — low-level ADRs, file checklist, and progress for the current PLAN task.

Code follows the specs. Specs do not follow the code.

## Before you start any work

1. **Read the relevant spec sections first.** If the user asks for a feature, find it in SCOPE first, then DESIGN, then PLAN. If you can't find it, that's the first signal to surface.
2. **Confirm which PLAN task you're on.** Every coding change should map to a numbered task in PLAN.md. If it doesn't, ask before proceeding.
3. **Skim TRACKER.md** if one exists for the current task — its ADRs are binding decisions; don't relitigate them.

## When the spec is silent or ambiguous

The spec is not exhaustive — that's expected. Use judgment for genuinely small choices (variable names, helper extraction, internal module structure). For anything that affects the contract — data model fields, public commands, user-facing flows, dependencies, deployment shape — surface it before coding.

The line: *if a future reader of DESIGN.md would be surprised by what I did, I should have raised it first.*

## When you would drift from the spec

If you discover a need to deviate — a flow doesn't quite work as designed, a data field is missing, a dependency choice no longer fits — **stop and consult the user**. Don't silently "improve" the spec by writing different code.

The choices to offer the user are usually:

1. **Update SCOPE/DESIGN/PLAN to match the new reality**, then code to the updated spec. (Most common — specs are living documents.)
2. **Code to the original spec**, even though it's awkward, because the original constraint matters more than the local awkwardness.
3. **Defer the change** to a later milestone, leaving a follow-up note in TRACKER or PLAN.

Phrase it neutrally: "DESIGN.md says X, but implementing it I'd actually want Y because Z. Three options: (1) update the spec, (2) stick with X, (3) defer. Lean toward [your judgment]." Then let the user choose.

Never edit SCOPE/DESIGN unilaterally to back-rationalize a code change. ADRs in TRACKER are likewise binding — challenge them only by proposing a new ADR that supersedes the old one, with the user's sign-off.

## Marking work done

Progress lives in the spec files. Update them as work completes, not after the fact in a batch.

### Sub-items in TRACKER.md
The current task's TRACKER has a file checklist (and sometimes other checklists). As each item lands and is verified:

- Tick the checkbox: `- [ ]` → `- [x]`.
- If an item turned out unnecessary, leave it unticked and add a one-line note explaining why (and consider whether to remove it entirely — usually yes).
- Update the `Progress log` table at the bottom with a dated entry when something material happens (decision made, blocker hit, milestone reached).

### Completing a PLAN task
When a PLAN task is fully done (its "Done when" criterion is met and all TRACKER sub-items are ticked):

1. In `docs/TRACKER.md`, set the top-of-file `**Status**: in progress` → `**Status**: completed` and add the completion date.
2. In `docs/PLAN.md`, rewrite the task heading to mark it done. Use a strike-through or a clearly visible marker: `### 1. ~~Bootstrap project skeleton~~ ✅ (2026-05-21)`. Keep the body intact so future readers can see what was scoped.
3. If a TaskList exists for the work, also call `TaskUpdate` to mark its tasks completed.
4. Mention what's now unblocked in your reply so the user can pick the next task.

### Completing a SCOPE milestone
When a full milestone (v0.1, v0.2, etc.) is done — all its PLAN tasks are done — update SCOPE.md's `MVP scope` / `Roadmap` section to reflect the new state (mark the milestone shipped, link to the launch commit/tag) and the user moves on to the next milestone's tracker.

## Creating new ADRs

If during implementation you make a binding low-level decision that wasn't already in TRACKER, write it up as an ADR in TRACKER.md before merging:

- Number sequentially (`ADR-021`, `ADR-022`, …).
- One decision per ADR.
- Include `Status`, `Decision`, `Rationale`, `Alternatives`, and `Implication`.
- ADRs are immutable once accepted. To change a decision, write a new ADR that explicitly supersedes the old one (`Supersedes ADR-NNN`).

## Cadence

- **Before each session**: read SCOPE and the relevant DESIGN section + current TRACKER.
- **During work**: when in doubt, re-read; when the spec doesn't cover something, ask; when about to drift, stop and consult.
- **After each task**: tick the checklists, update PLAN status, log the entry in TRACKER, tell the user what's unblocked.

## Anti-patterns to avoid

- Writing code that contradicts DESIGN.md without flagging it.
- Adding dependencies, files, or modules not in the project layout without an ADR.
- Marking PLAN tasks done while TRACKER sub-items are still unticked.
- Silently editing SCOPE/DESIGN to make today's code "fit" — that defeats the point of having specs.
- Treating ADRs as suggestions instead of binding decisions.
- Batch-updating progress at the end of a session instead of as work completes (loses the granular history that makes the tracker useful).
