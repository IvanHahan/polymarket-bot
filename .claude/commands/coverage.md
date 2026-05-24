Run test coverage analysis and identify gaps.

Steps:
1. Run `coverage run -m pytest tests/ -v --tb=short`
2. Run `coverage report --show-missing --skip-covered --omit="screen_naming/*,tests/*"` to show only `app/` coverage
3. Highlight any files below 80% coverage
4. For uncovered files, list the specific missing line ranges and suggest what test cases would cover them
5. Focus on `app/services/`, `app/routers/`, and `app/integrations/` — these are the critical paths

Do NOT include `screen_naming/` in coverage analysis.
