Run tests for a specific file or pattern.

Usage: /test-file $ARGUMENTS

Steps:
1. If $ARGUMENTS is a test file path (e.g. `tests/test_config.py`), run it directly
2. If $ARGUMENTS is a source file (e.g. `app/services/seed/`), find and run the corresponding test file(s)
3. If $ARGUMENTS is a test name pattern, run with `pytest -k "$ARGUMENTS"`
4. Run with `-v --tb=long` for detailed output
5. Report pass/fail summary

Do NOT run tests from the `screen_naming/` folder.
