---
name: dev-guidelines
description: >
  Use when the user asks to start new work, begin a task, implement a feature,
  fix a bug, or make any code changes. Trigger before the agent writes or edits
  code to ensure the work is on the correct branch. Also trigger when the user
  says "let's work on", "start", "begin", "create", "add", "fix", or "implement"
  followed by a task or feature name.
tools: [Bash]
---

Development guidelines: before making any code changes, classify the work, ensure the right git branch is checked out, and establish a test baseline.

Steps:
1. Run `git rev-parse --abbrev-ref HEAD` and `git status --porcelain` to see the current branch and whether it has uncommitted work.
2. Read the user's request and classify it as one of:
   - **new feature** — adds functionality the project didn't have
   - **bugfix** — fixes broken/incorrect existing behavior
   - **continuation** — extends or refines the work already in progress on the current branch
   - **chore/refactor/docs/test** — tooling, restructure, docs, or tests only
3. Decide the branch:
   - **continuation** → stay on the current branch. Do nothing.
   - **new feature** on a protected branch (`main`, `master`, `development`, `dev`) → create `feature/<kebab-case-name>` from the current branch.
   - **bugfix** on a protected branch → create `fix/<kebab-case-name>`.
   - **chore/refactor/docs/test** on a protected branch → create `chore/<kebab-case-name>` (or `refactor/`, `docs/`, `test/`).
   - If already on a feature/fix branch but the new request is **unrelated** to the in-flight work → stop and ask the user whether to branch off `development` instead.
4. Branch name rules:
   - Lowercase, kebab-case (hyphens, not underscores or camelCase).
   - 2–5 words, descriptive of the outcome (`feature/cluster-cohesion-graph`, not `feature/changes`).
   - Match existing repo style: see `git for-each-ref --sort=-committerdate refs/heads/ --count=10 --format='%(refname:short)'`.
5. If uncommitted changes exist on the current branch and you're about to switch, ask the user whether to commit first, stash, or carry them over with `git checkout -b` (which preserves the working tree).
6. Create the branch with `git checkout -b <name>` (do NOT push until the user asks or the `commit` skill runs).
7. **Before implementing**, run the existing test suite (`pytest` or the project's test command) to establish a green baseline. If tests are already failing, surface that to the user and ask whether to fix them first or proceed regardless — do not silently inherit a red baseline.
8. Report: classification, chosen branch name, whether the branch was created or you stayed put, and the pre-implementation test status.

After implementation, before reporting the task complete:
- Run the test suite again. All previously-passing tests must still pass.
- **Every new feature must be covered by new tests.** Add tests in the appropriate location (see `tests/` and `tests/README.md`) that exercise the new behavior — happy path plus the edge cases that motivated the feature. A feature without tests is not done.
- For bugfixes, add a regression test that fails on the unfixed code and passes after the fix.
- If the post-implementation run is red, do not claim completion — fix the failures or explicitly flag them to the user.

Refuse and ask if:
- The classification is genuinely ambiguous between feature and bugfix.
- The current branch has unrelated uncommitted work that would get pulled into a new branch.
