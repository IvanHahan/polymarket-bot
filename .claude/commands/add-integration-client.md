Scaffold a new HTTP integration client following project conventions.

Usage: /add-integration-client $ARGUMENTS

$ARGUMENTS should describe the external service name and its purpose (e.g. "image-processor — sends images for OCR extraction")

Follow these project patterns:
1. **Client class** in `app/integrations/<service_name>_client.py`
   - Use `httpx.AsyncClient` with configurable timeouts (connect, read, write, pool)
   - Accept `AppConfig` for URL and timeout configuration
   - Include proper error handling with `ScreenNamingError`
   - Add logging with correlation ID context
2. **Config fields** in `app/config.py`
   - Add URL field (required) + 4 timeout fields (connect=20.0, read=0.0, write=0.0, pool=0.0)
   - Use `Field(..., validation_alias=AliasChoices("ENV_VAR_NAME"))` pattern
3. **Tests** in `tests/test_<service_name>_client.py`
   - Mock httpx responses
   - Test success, HTTP errors, timeouts, connection failures
4. **conftest.py** — add `os.environ.setdefault("<SERVICE>_URL", "http://<service>/")` to env stubs
5. **Documentation** — update CLAUDE.md external service list if needed

Reference existing: `app/integrations/global_dictionary_client.py`, `tests/test_global_dictionary_client.py`
