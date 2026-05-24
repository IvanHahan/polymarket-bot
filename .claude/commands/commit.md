Stage current changes, generate a conventional-commit message, and push.

Steps:
1. Run `git status --porcelain` and `git diff HEAD` to see what changed. If there are no changes, stop and report.
2. Run `git rev-parse --abbrev-ref HEAD` to get the current branch. Refuse to proceed on `main`, `master`, or `development`.
3. Decide the conventional-commit type from the diff (NOT just the branch name — the diff is authoritative):
   - `feat` — new functionality, new commands, new endpoints, new modules
   - `fix` — bug fix, corrected behavior
   - `refactor` — restructure without behavior change
   - `perf` — performance improvement
   - `docs` — docs only
   - `test` — tests only
   - `chore` — tooling, deps, configs, build scripts
   - `style` — formatting only
   - `ci` / `build` — CI or build system
   If the branch name (e.g. `feature/`, `fix/`) clearly contradicts the diff, trust the diff.
4. Write a one-line subject: imperative mood, lowercase, no trailing period, ≤72 chars. Describe WHAT changed, not the file list. Match the terse style of recent `git log --oneline -10`.
5. Stage everything: `git add -A`.
6. Commit: `git commit -m "<type>: <subject>"`. Do NOT add a Claude/Co-Authored-By footer.
7. Push: `git push`. If it fails because no upstream is set, retry with `git push --set-upstream origin <branch>`.
8. Report the final commit hash and message.

Refuse and ask the user if:
- Staged changes contain `.env`, credentials, large binaries, or anything that looks like a secret.
- The diff spans unrelated concerns that should be split into multiple commits.
