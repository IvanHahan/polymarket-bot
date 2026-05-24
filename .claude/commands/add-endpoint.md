Scaffold a new FastAPI endpoint following project conventions.

Usage: /add-endpoint $ARGUMENTS

$ARGUMENTS should describe: the HTTP method, path, and purpose (e.g. "POST /stage-iii-portioned — batch processing for stage 3 results")

Follow these project patterns:
1. **Router** in `app/routers/` — thin handler, delegates to service. Use Pydantic models for request/response.
2. **Service** in `app/services/<stage_name>/` — business logic lives here.
3. **DTOs** in `app/models/` — Pydantic v2 models with `model_validator`, `AliasChoices` where needed.
4. **Tests** in `tests/` — router test using `build_test_app()` pattern from `conftest.py`, plus service unit tests.
5. **Register** the router in `app/main.py` (include_router).
6. **OpenAPI** — remind to update `app/openapi/openapi.yaml` after implementation.

Reference existing patterns:
- Router: `app/routers/seed_router.py`, `app/routers/stage_i_router.py`
- Service: `app/services/seed/`, `app/services/stage_i/`
- Tests: `tests/test_seed_router.py`, `tests/test_seed_service.py`
- DTOs: `app/models/seed_dtos.py`, `app/models/stage_i_dtos.py`
