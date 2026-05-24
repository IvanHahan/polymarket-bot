Read and fully understand the target code before doing anything else: $ARGUMENTS

Then follow the process below exactly.

---

## Step 1 — Analyse

Before writing a single line of test code:

1. Identify the **public contract** being tested: inputs, outputs, side effects, error paths.
2. Identify all **external dependencies** (HTTP clients, config, numpy arrays, Pydantic models) that must be isolated.
3. List the **test cases** you intend to write, grouped by behaviour:
   - Happy path(s)
   - Edge cases (empty collections, zero-length embeddings, unicode, None values)
   - Error / exception paths
4. State which test style applies (see Style Rules below) and why.
5. **Stop and present the plan.** Wait for approval before writing code.

---

## Step 2 — Write tests (after approval)

### Framework & runner
- **pytest** with `asyncio_mode = "auto"` (configured in `pyproject.toml`).
- Test files live in `tests/`. Name them `test_<module_under_test>.py`.
- Run a single file: `pytest tests/test_<name>.py`
- Run by name: `pytest tests/test_<name>.py -k "test_name"`
- Integration tests require a live environment — mark them `@pytest.mark.integration` and skip them in unit runs.

### Choosing a test style

| Situation | Style |
|---|---|
| Pure logic / algorithms / data transformation | `unittest.TestCase` subclass with `setUp` |
| Async service methods | Plain `async def test_…` functions (no class); `asyncio_mode = "auto"` handles the event loop |
| Config / timeout wiring | Plain pytest functions with `monkeypatch` |
| Integration (real HTTP) | `@pytest.mark.integration` + `@pytest.mark.asyncio` |

### Isolating external dependencies

**Never** mock at the attribute level with `MagicMock` for async clients — use inline stub classes instead (matches existing project pattern):

```python
class GlobalDictionaryStub:
    def __init__(self, global_dictionary_url: str, timeout: httpx.Timeout):
        ...

    async def __aenter__(self): return self
    async def __aexit__(self, *_): return False

    async def get_new_screenshots(self, *, scope, screenshot_ids): ...
```

Then inject via `monkeypatch.setattr(module, "GlobalDictionaryClient", GlobalDictionaryStub)`.

**Config** is a singleton at `app.config.config`. Patch individual fields with `monkeypatch.setattr(app_config.config, "field_name", value)` — never construct a new `AppConfig` in tests.

**Numpy embeddings** — use short fixed-length vectors (e.g. `[0.1] * 8`) in unit tests; only use realistic dimensions (1024 / 768) when the algorithm is dimension-sensitive.

### Pydantic models
Import DTOs from `app/models/` and construct them directly — they are the correct contract boundary. Do not use raw dicts where a Pydantic model exists.

### Async tests
```python
# Correct — asyncio_mode="auto" picks this up automatically
async def test_something():
    result = await service.method(...)
    assert result == expected

# Wrong — do not use @pytest.mark.asyncio explicitly unless the file
# mixes sync and async tests and you need the marker for clarity.
```

### Assertions
- Prefer specific assertions (`assertEqual`, `assertAlmostEqual`, `assertIsInstance`) inside `TestCase`; prefer plain `assert` with `pytest.approx` for floats in functional tests.
- One logical concept per test. Do not combine multiple unrelated assertions.

### Docstrings (required)
- Module-level docstring listing what the suite covers.
- Class-level docstring naming the component under test.
- Method-level one-liner describing the specific behaviour being verified (not "test that it works").

```python
"""
Tests for StageIIService._step2_clustering.

Covers:
- Per-context-group isolation (cross-app non-merging)
- Threshold selection per PlaneType
- Guard against None superembeddings
- Single-entry groups
- Empty plane short-circuit
"""

class TestStep2Clustering(unittest.TestCase):
    """Unit tests for the _step2_clustering private method."""

    def test_cross_app_entries_are_not_merged(self):
        """Entries from different parent apps stay in separate clusters."""
```

### Error path conventions
Test that errors are surfaced, not swallowed. If the code under test logs via `loguru`/`logging` and continues (e.g. the superembedding guard), assert the **return value is still valid** and optionally capture the log with `caplog` or `capfd`.

### What NOT to do
- Do not test private implementation details — only observable behaviour.
- Do not over-mock: if a helper is pure Python with no I/O, call it directly.
- Do not use `asyncio.run()` inside tests.
- Do not import from `screen_naming/` — that package is obsolete and unused in the FastAPI service.
