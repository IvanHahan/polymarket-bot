Run the full test suite and report results.

Steps:
1. Run `pytest tests/ -v --tb=short` to execute all tests
2. Summarize: total passed, failed, errors, warnings
3. If any failures, show the failing test names and a 1-line root cause for each
4. If all pass, confirm the count matches expectations (currently ~298 tests across 27 files)

Do NOT run tests from the `screen_naming/` folder — only `tests/`.
