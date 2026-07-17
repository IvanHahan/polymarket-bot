# AGENTS.md

> **Operational pointer for AI agents working in this repo.**
> For process rules (handoff schema, DoD, coverage, branching, ADRs, etc.), see the
> methodology skill. This file holds **project-specific facts only**.

---

## Stack
Python 3.12 · `httpx` (async) · `pydantic`/`pydantic-settings` · `numpy`/`scipy` · `py-clob-client` · `apscheduler` · `websockets` (async) · `sqlite3` (stdlib) · `pyyaml` · `ruff` · `mypy` · `pytest`

## Commands
- test:   `pytest`                            # or `pytest --cov=src` for coverage
- lint:   `ruff check . && ruff format --check .`
- type:   `mypy src`
- run:    `python -m weather_forecast`        # dry-run by default
- ops:    `python scripts/health.py` · `python scripts/paper_trade.py` · `python scripts/backtest.py` · `python scripts/metrics.py`
- install (editable, dev): `pip install -e ".[dev]"`

## Repo layout
- `src/weather_forecast/` — package source; subpackages `fetcher/` (Open-Meteo, NOAA, Gamma), `engine/` (bias, ensemble, probabilities, edge), `trader/` (clob, sizing), `services/` (Service base, registry, trading_service, price_monitor/position_monitor, position_resolver, telegrambot), `jobs/` (Job base, scheduler, trading_pipeline), `operator/` (operator service), `operator_bot/` (Telegram bot), `db/`, `models/` (Pydantic).
- `scripts/` — operator-facing CLIs (paper trade, backtest, health, metrics). `scripts/health.py` and `src/weather_forecast/health.py` are **two different files** (CLI shim vs. library) — do not conflate.
- `src/weather_forecast/db/schema.sql` — the single source of truth for the database schema (3 tables: `bias_factors`, `positions`, `position_legs`); the postgres backend translates it to its dialect in-place. There is no separate `migrations/` directory.
- `config/` — `default.yaml` (thresholds) and `cities.yaml` (city/station mappings); `.env` overrides YAML.
- `data/` — forecast cache + SQLite DB; gitignored.
- `tests/` — `unit/` and `integration/`; integration tests hit real APIs (Open-Meteo, Gamma) and a mock WebSocket server.

## Session protocol
- Session start: read `docs/handoff.md` → `docs/todo.md` → this file
- Session end:   update `docs/handoff.md` per methodology §4
- Done gate:     methodology §6
- Full process:  `~/.config/opencode/skills/methodology/SKILL.md`

## Project context
Automated trading bot for **weather prediction markets on Polymarket**. Single operator, runs locally or on a VPS. Pipeline (every 6h, APScheduler at 00:15/06:15/12:15/18:15 UTC): Open-Meteo multi-model forecasts → NOAA-station bias correction → probability buckets → edge vs CLOB market price → Kelly-sized FOK market orders. **`DRY_RUN=true` is the default** and must remain so until operator explicitly enables live trading (no Polymarket testnet exists). See `docs/scope.md` for goals/SLOs/milestones and `docs/design.md` for architecture and ADRs.

## Docs
- Tasks:         `docs/tracker.md`
- Session plan:  `docs/todo.md`
- Handoff:       `docs/handoff.md`
- Scope:         `docs/scope.md`
- Architecture:  `docs/design.md`
- ADRs:          `docs/adrs/`         (binding architectural decisions; methodology §14)
- Plan:          `docs/PLAN.md`        (research / origin doc; not updated after v1.0)

## Conventions
- **Dry-run first**: any order placement must be gated by `DRY_RUN` (env) / `settings.dry_run`; never default to live. See `src/weather_forecast/trader/clob.py`.
- **No hardcoded thresholds**: `min_edge`, `kelly_fraction`, `position_budget`, and all other magic numbers live in `config/default.yaml` + `.env` and are read via `get_settings()`.
- **Pydantic everywhere on the wire**: API request/response shapes are Pydantic models in `src/weather_forecast/models/`; raw `dict` is not allowed at module boundaries.
- **No ORM**: raw SQL via `sqlite3` stdlib; schema lives in `src/weather_forecast/db/schema.sql` (single file, dialect-translated to Postgres at load time by `db/postgres_backend.py`).
- **One-city failure ≠ pipeline failure**: `pipeline.py` processes cities independently and continues on per-city errors.
- **Lint/format**: `ruff` is the only formatter/linter; line length 100; Google-style docstrings (`ruff.lint.pydocstyle`).
- **Type discipline**: `mypy --strict-ish` (disallow untyped/incomplete defs) on `src/`; `py_clob_client.*` and `websocket.*` are exempted in `pyproject.toml`.
- **Tests are deterministic**: `pytest-asyncio` in `auto` mode; record seeds in handoff if a test is non-seed-stable.
- **Secrets**: never commit `.env`; keep `.env.example` redacted. Wallet key + USDC bridge are operator responsibility.
- **Geo-restrictions**: do not add VPN/geo-bypass logic — Polymarket blocks Ukraine, France, Belgium, potentially USA per `docs/scope.md`.
