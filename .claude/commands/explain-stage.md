Explain the architecture and data flow of a processing stage.

Usage: /explain-stage $ARGUMENTS

$ARGUMENTS should be one of: `seed`, `stage-i`, `stage-ii`, `commit`, `registration`, or `full-pipeline`.

For the requested stage:
1. Read the corresponding worklet doc from `functionalities/worklets/`
2. Read the router in `app/routers/`
3. Read the service in `app/services/<stage>/`
4. Read the relevant DTOs in `app/models/`
5. Trace the full request lifecycle: API entry → router → service → integration clients → response
6. Identify which external services are called and in what order
7. Explain error handling and edge cases
8. Note any concurrency patterns (asyncio.gather, etc.)

If `full-pipeline`, explain all stages in sequence: seed → stage-i → stage-ii → commit, including how data flows between them.

Output a clear, concise technical summary suitable for onboarding a new team member.
