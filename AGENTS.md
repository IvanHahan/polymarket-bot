# AGENTS.md

This bot trades Polymarket weather prediction markets from forecast-derived probabilities. Use the `methodology` skill for task lifecycle, handoff, and validation rules.

## Stack and commands

Python 3.12, async HTTP and WebSockets, Pydantic, SQLite and PostgreSQL.

- Setup — See [README.md](README.md#quick-start) for the local virtual environment and `.env`. Create `data/` for the default SQLite URL with `mkdir -p data`.
- Unit tests — `pytest tests/unit`. Run `pytest` for the full suite, including integration tests that call external APIs.
- Lint and format check — `ruff check . && ruff format --check .`
- Type check — `mypy src`
- Run — `python -m weather_forecast` defaults to dry run. See `scripts/` for health, paper trading, backtesting, and metrics commands.

## Conventions

- Gate order placement with `settings.dry_run` and keep `DRY_RUN=true` by default. Keep `.env.example` redacted and leave wallet credentials and funding to the operator. Do not add VPN or geo-restriction bypass logic.
- Put trading thresholds in `config/default.yaml` with environment overrides. Read them through `get_settings()`. City and station mappings live in `config/cities.yaml`.
- Use Pydantic models in `src/weather_forecast/models/` for API payloads and raw SQL for database access. Edit `src/weather_forecast/db/schema.sql` for both database backends. PostgreSQL translates that schema at load time.
- Preserve per-city failure isolation in the trading pipeline. Keep tests deterministic and record any required seeds in the handoff.
- `scripts/health.py` is the CLI entry point. `src/weather_forecast/health.py` holds the library logic.

## Jira

Not used.

## GitHub Issues

- Backlog — `is:issue is:open`

## Branching

- Integration branch — `main`
- Release branch — `main`

## Docs

- [docs/SCOPE.md](docs/SCOPE.md) for goals, requirements, and operating constraints.
- [docs/DESIGN.md](docs/DESIGN.md) and [docs/adrs/](docs/adrs/) before changing architecture, data models, or interfaces.
- [docs/handoff.md](docs/handoff.md) and [docs/todo.md](docs/todo.md) for the repo's session notes and plan. On a task branch, use the PR's Handoff section for current context.
- [docs/PLAN.md](docs/PLAN.md) for the original research and design.
