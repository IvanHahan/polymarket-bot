Verify that the OpenAPI spec matches the actual FastAPI implementation.

Steps:
1. Read `app/openapi/openapi.yaml` — extract all defined paths, methods, request/response schemas
2. Read all routers in `app/routers/` — extract actual endpoints, methods, Pydantic models used
3. Read all DTOs in `app/models/` — extract field definitions
4. Compare and report:
   - ❌ **Missing from spec**: Endpoints that exist in code but not in OpenAPI
   - ❌ **Missing from code**: Endpoints defined in spec but not implemented
   - ⚠️ **Schema drift**: Request/response fields that differ between spec and Pydantic models
   - ⚠️ **Status code mismatch**: Different error codes in spec vs exception handlers
   - ✅ **In sync**: Endpoints that match correctly
5. For any discrepancies, provide the specific fix needed (spec change or code change)

This project follows OpenAPI-first: the spec is the contract, code must match.
