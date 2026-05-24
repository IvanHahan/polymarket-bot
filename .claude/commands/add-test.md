Generate tests for a specific module or function.

Usage: /add-test $ARGUMENTS

$ARGUMENTS should be a file path or module name (e.g. `app/services/seed/seed_service.py` or `SeedService.process`)

Steps:
1. Read the target source file to understand the code
2. Check if a test file already exists; if so, read it to avoid duplicates
3. Generate tests following project patterns from `tests/conftest.py`:
   - Use `build_test_app()` for router/endpoint tests with `httpx.AsyncClient`
   - Use `dependency_overrides` for DI mocking in FastAPI tests
   - Use `_env_file=None` when instantiating `AppConfig` in tests
   - Stub external modules (transformers, toon, sl_models) — already done in conftest.py
   - Use helper builders: `make_screenshot_identifier()`, `make_screen_result()`, `make_stage_i_result_item()`
4. Cover these paths:
   - ✅ Happy path (success case)
   - ❌ Validation failure (bad input)
   - ⚠️ Error paths (HTTP errors, timeouts, missing data)
   - 🔄 Edge cases (empty lists, boundary values, None handling)
5. Run the new tests to verify they pass
6. Keep tests deterministic — no real network calls
