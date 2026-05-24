Review recent code changes for quality, correctness, and project convention adherence.

Usage: /review $ARGUMENTS

If $ARGUMENTS is empty, review uncommitted changes (`git diff` + `git diff --staged`).
If $ARGUMENTS is a file path, review that specific file.
If $ARGUMENTS is a branch name, review changes vs main.

Check against these project standards:
1. **Type hints** — all public functions must have explicit type hints
2. **Pydantic v2** — models use `model_validator`, `AliasChoices`, not v1 patterns
3. **Async consistency** — don't mix sync/async; use `httpx.AsyncClient` for HTTP calls
4. **Thin routers** — business logic must be in `app/services/`, not in routers
5. **Error handling** — use `ScreenNamingError`/`ConflictError` from `app/exceptions/`
6. **Test coverage** — any behavior change must have corresponding test updates
7. **No hardcoded secrets** — all config via env vars / `AppConfig`
8. **OpenAPI sync** — if endpoints/DTOs changed, flag that `openapi/openapi.yaml` needs updating
9. **Import hygiene** — clean, deterministic imports
10. **No `screen_naming/` changes mixed with `app/` changes** — these are separate concerns

Report findings as: ✅ Good, ⚠️ Warning, ❌ Must Fix
