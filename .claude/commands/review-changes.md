Run `git diff development...HEAD -- app/ pyproject.toml` to get the current changes (exclude `screen_naming/` — obsolete, unused code), then review the diff for:

1. **Error handling** — Are exceptions logged with loguru and re-raised or returned gracefully?
2. **Type hints** — All function signatures must have full type annotations (typing module)
3. **Embedding consistency** — Are text/visual embeddings handled through the correct service client?
4. **Filter injection** — Check for SQL/filter expression injection in Milvus filter strings
5. **Environment variables** — Are env vars accessed exclusively through `AppConfig`? Flag any direct `os.environ` or `os.getenv` usage.
6. **Async correctness** — Are all async calls properly awaited? No `asyncio.run()` inside an async context? Concurrent calls use `asyncio.gather`?
7. **Docstrings** — Public API methods and complex functions must have Google-style docstrings with Args/Returns sections.

8. **Version bump** — Has the `version` field in `pyproject.toml` been incremented relative to `development` branch?
9. **OpenAPI spec** — Are all new/modified endpoints, request models, and response models reflected in `openapi/` YAML? Flag any drift between code and spec.
10. **Comments on complex logic** — Does newly added non-trivial logic (algorithms, multi-step transformations, non-obvious conditionals) have inline comments explaining the intent?

Flag any violations as ❌ and suggestions as 💡
