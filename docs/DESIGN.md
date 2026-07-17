# design.md

**Version:** 1.0
**Last updated:** 2026-05-24
**Status:** Living document — updated as architecture evolves
**Authority:** Technical decisions source of truth; must align with `scope.md`

---

## Purpose

This document defines the technical architecture, design patterns, and implementation guidelines for the Weather Forecast Trading Bot. It answers "how are we building this?" and serves as the reference for all code decisions during implementation and PR reviews.

---

## 1. Architecture Overview

### 1.1 System Context

- **Primary purpose**: Automated trading bot that fetches weather forecasts, detects mispriced prediction markets on Polymarket, and executes market orders (FOK) when statistical edge exceeds threshold
- **Serves**: Single operator running locally or on a VPS
- **Integrates with**: Open-Meteo API (forecasts), Polymarket Gamma API (market discovery), Polymarket CLOB API (order book + trading), NOAA station data (calibration), Polygon blockchain (settlement)
- **Does not handle**: Non-weather markets, real-time HFT, multi-user management, web dashboards, on-chain smart contracts

---

### 1.2 High-Level Architecture

Architecture style: **Event-driven pipeline** with scheduled cron-like triggers

```
┌─────────────────────────────────────────────────────────────────────────┐
│                           Operator / VPS                                 │
│                                                                          │
│  ┌─────────────┐    ┌─────────────┐    ┌─────────────┐    ┌──────────┐  │
│  │  Scheduler  │───▶│   Fetcher   │───▶│   Engine    │───▶│  Trader  │  │
│  │(APScheduler)│    │             │    │             │    │          │  │
│  └─────────────┘    └──────┬──────┘    └──────┬──────┘    └────┬─────┘  │
│                            │                  │                 │       │
│                            ▼                  ▼                 ▼       │
│                      ┌──────────┐      ┌──────────┐      ┌──────────┐  │
│                      │Open-Meteo│      │  SQLite  │      │Polymarket│  │
│                      │  NOAA    │      │  / PG    │      │  CLOB    │  │
│                      └──────────┘      └──────────┘      └──────────┘  │
│                                                                          │
│  ┌─────────────────────────────────────────────────────────────────┐    │
│  │                     Monitor (WebSocket)                          │    │
│  │  Tracks open positions, exits on price target hit                │    │
│  └─────────────────────────────────────────────────────────────────┘    │
│                                                                          │
└─────────────────────────────────────────────────────────────────────────┘
```

Component responsibilities:
- **Scheduler**: Triggers pipeline every 6 hours at 00:15, 06:15, 12:15, 18:15 UTC (15 min after model update)
- **Fetcher**: Retrieves forecasts from Open-Meteo (GFS, ECMWF, HRRR, best_match), fetches historical station data for bias correction
- **Engine**: Applies bias correction, fits probability distribution, maps to market buckets, calculates edge vs live prices
- **Trader**: Places market orders (FOK) via CLOB API, manages open positions, handles exits
- **Database**: Logs all forecasts, edges, orders, and outcomes for analysis and audit
- **Monitor**: WebSocket listener tracks position prices in real-time and triggers exit orders

---

### 1.3 Technology Stack

| Layer | Technology | Version | Rationale |
|-------|-----------|---------|-----------|
| Runtime | Python | 3.12+ | Ecosystem for data science, async, web APIs |
| HTTP Client | `httpx` | Latest | Async-capable, modern replacement for requests |
| WebSocket | `websockets` | >=12,<14 | Async-native CLOB real-time price streaming; lets the `PriceMonitorService` run as a single coroutine (no worker thread). See `src/weather_forecast/trader/service.py`. |
| Blockchain | `py-clob-client` | Latest | Official Polymarket CLOB SDK |
| Math/Stats | `numpy`, `scipy` | Latest | Probability distributions, ensemble statistics |
| Scheduling | `APScheduler` | Latest | Cron-like job scheduling with timezone support |
| Database | `sqlite3` (stdlib, tests) · `psycopg[binary]>=3.1` (prod) | stdlib / latest | SQLite in-memory for tests (fast, hermetic); PostgreSQL 16 via Docker Compose for production deployment. See ADR-005. |
| Config | `pydantic-settings` | Latest | Type-safe environment/config management |
| Testing | `pytest` | Latest | Standard Python testing framework |
| Lint/Format | `ruff` | Latest | Fast, unified linter and formatter |

Constraints:
- ✅ Use `httpx` for all HTTP calls (async where beneficial)
- ✅ Use Pydantic models for all API request/response validation
- ✅ Use type hints throughout; run `mypy` in CI
- ❌ No heavy web frameworks (FastAPI/Django) — this is a CLI/service bot, not a web app
- ❌ No ORM (SQLAlchemy) — raw SQL or `sqlite3` stdlib for simplicity
- ❌ No cloud-specific services (AWS/GCP) — runs on any VPS or local machine

---

## 2. Design Principles

### 2.1 Core Principles

**1. Fail Safe**
- What it means: Any error in the pipeline must not place unintended trades or corrupt state
- How we apply it: All trading actions require explicit `dry_run=False` flag; orders are validated before submission; exceptions in any stage abort the pipeline with logged error
- Example: If forecast fetch fails for one city, skip that city but continue processing others

**2. Explicit over Implicit**
- What it means: Configuration and behavior should be visible and modifiable, not hidden in defaults
- How we apply it: All thresholds (edge minimum, Kelly fraction, max position size) are config values with no hardcoded "magic numbers" in business logic
- Example: `min_edge = settings.MIN_EDGE` not `min_edge = 0.08`

**3. Defense in Depth**
- What it means: Multiple independent checks prevent a single bug from causing loss
- How we apply it: Edge check + liquidity check + position size check + total exposure check all gate an order
- Example: Even if edge detection has a bug, max position size and daily loss limits prevent catastrophic loss

**4. Audit Everything**
- What it means: Every decision the bot makes must be reconstructable from logs
- How we apply it: Database records contain raw forecast data, computed probabilities, market prices, and the exact edge calculation
- Example: A trade row links to the forecast row that generated it, enabling post-hoc analysis

**5. Configuration over Code**
- What it means: Behavior changes should be possible without code changes
- How we apply it: Cities, markets, thresholds, and model weights are all in config files or environment variables
- Example: Adding a new city requires only a config entry, not a code deploy

---

### 2.2 Error Handling Strategy

**Error types:**
- **Operational**: External API failure, network timeout, rate limit → Strategy: Retry with exponential backoff (max 3 attempts), then skip and log
- **Data**: Missing forecast field, unexpected market structure → Strategy: Log detailed context, skip affected item, alert operator
- **Validation**: Insufficient funds, order too small, price out of bounds → Strategy: Log reason, skip order, continue pipeline
- **Programmer**: Type error, import failure, logic bug → Strategy: Crash immediately with full traceback, do not catch blindly

**Error response format:**
```json
{
  "timestamp": "2026-05-24T12:15:00Z",
  "stage": "fetcher|engine|trader|monitor",
  "error_type": "operational|data|validation|programmer",
  "message": "Human-readable description",
  "context": {
    "city": "London",
    "market_id": "...",
    "raw_response": "..."
  }
}
```

**Never expose:**
- Private keys or API credentials in any log
- Full wallet addresses in logs (truncate to first/last 4 chars)
- Stack traces in operational alerts (write to debug log only)

---

### 2.3 Logging Strategy

**Format:** Structured JSON

**Log levels:**
- **ERROR**: Pipeline abort, order failure, unhandled exception — Example: "CLOB API returned 401, order aborted"
- **WARN**: Retryable failure, skipped item, near-threshold condition — Example: "Open-Meteo ECMWF endpoint timed out, falling back to GFS"
- **INFO**: Pipeline start/end, trade decisions, position changes — Example: "Edge detected: London 18C bucket, forecast 32%, market 18%, placing BUY_YES"
- **DEBUG**: Raw API responses, full probability distributions, order book snapshots — Example: Full JSON of forecast response

**Always log:**
- ✅ Pipeline start and completion per cycle
- ✅ Every external API call (URL, status code, response time)
- ✅ Every trade decision (buy/no-buy, with reasoning)
- ✅ Every submitted order (token_id, price, size, side)
- ✅ Position opens and closes

**Never log:**
- ❌ Private keys or wallet private key material
- ❌ Full API credentials (CLOB API key)
- ❌ Full wallet addresses

**Correlation:** Each pipeline run generates a UUID `run_id` propagated through all log entries and database records for that cycle.

---

## 3. Module Design

### 3.1 Directory Structure

```
weather-forecast/
├── src/
│   ├── __init__.py
│   ├── config.py              # Pydantic settings, env vars
│   ├── main.py                # Process entry point (scheduler + services)
│   ├── service/               # Service abstraction for long-lived procs (T-047; ADR-008)
│   │   ├── __init__.py
│   │   ├── service.py         # Service ABC (async), ServiceStatus, ServiceSnapshot
│   │   └── registry.py        # ServiceRegistry (async start_all/stop_all/pause/resume/get_status)
│   ├── scheduler/             # GlobalScheduler + Job base (T-044)
│   │   ├── __init__.py
│   │   ├── job.py             # Job ABC, JobStatus, JobResult, JobContext, Schedule
│   │   ├── scheduler.py       # GlobalScheduler (APScheduler-backed)
│   │   └── jobs/
│   │       └── trading_pipeline.py
│   ├── pipeline.py            # Orchestrates fetch → engine → trade
│   ├── fetcher/
│   │   ├── __init__.py
│   │   ├── open_meteo.py      # Open-Meteo API client
│   │   ├── noaa.py            # NOAA station data client
│   │   └── gamma.py           # Polymarket Gamma API client
│   ├── engine/
│   │   ├── __init__.py
│   │   ├── bias.py            # Bias correction from historical data
│   │   ├── ensemble.py        # Multi-model ensemble computation
│   │   ├── probabilities.py   # Distribution fitting, bucket mapping
│   │   └── edge.py            # Edge detection, signal generation
│   ├── trader/
│   │   ├── __init__.py
│   │   ├── clob.py            # CLOB API client, order placement
│   │   ├── sizing.py          # Kelly criterion position sizing
│   │   └── monitor.py         # WebSocket position monitor
│   ├── models/
│   │   ├── __init__.py
│   │   ├── forecast.py        # Forecast data models
│   │   ├── market.py          # Market, order book models
│   │   └── trade.py           # Trade, position models
│   └── db/
│       ├── __init__.py
│       ├── connection.py      # SQLite/PostgreSQL connection (sync)
│       ├── async_connection.py  # SQLite/PostgreSQL connection (async, T-043)
│       ├── sqlite_backend.py
│       ├── sqlite_async_backend.py
│       ├── postgres_backend.py
│       ├── postgres_async_backend.py
│       ├── _sql_translation.py   # Shared qmark->pyformat helper
│       ├── schema.sql         # Table definitions
│       └── queries.py         # SQL queries for logging (sync)
│       └── queries_async.py   # Async queries (T-043; 5 queries the operator needs)
├── operator/                  # UI-agnostic operator service (T-043)
│   ├── __init__.py
│   ├── models.py              # Pydantic: PositionView, CloseResult, CloseResults
│   └── service.py             # OperatorService (async; reads + closes positions)
├── operator_bot/              # Telegram bot (T-043; aiogram v3)
│   ├── __init__.py
│   ├── bot.py                 # Bot + Dispatcher assembly
│   ├── auth.py                # Chat-id allowlist middleware
│   ├── service.py             # OperatorBotService — Service adapter (T-048)
│   ├── callbacks.py           # Typed CallbackData factories
│   ├── formatting.py          # MarkdownV2 message rendering
│   ├── keyboards.py           # Inline keyboard builders
│   └── handlers/
│       ├── __init__.py
│       ├── start.py           # /start, /help
│       ├── positions.py       # /positions + the "list" callback
│       ├── scheduler.py       # Scheduler status screen (T-046)
│       └── close.py           # Single + batch close, with FSM confirmation
├── config/
│   ├── default.yaml           # Default configuration values
│   └── cities.yaml            # City coordinates, station mappings
├── tests/
│   ├── unit/                  # Unit tests mirror src/ structure
│   ├── integration/           # API client integration tests
│   └── fixtures/              # Sample API responses
├── scripts/
│   ├── backtest.py            # Historical backtest runner
│   └── paper_trade.py         # Manual paper trading helper
├── data/
│   ├── forecasts/             # Cached forecast JSON
│   └── historical/            # Downloaded NOAA station data
├── .env.example               # Environment variable template
├── pyproject.toml             # Dependencies, tool configs
└── README.md                  # Setup and operation guide
```

**Conventions:**
- Test files mirror source structure: `tests/unit/fetcher/test_open_meteo.py` tests `src/fetcher/open_meteo.py`
- Each module exposes a clean public API via `__init__.py`
- Pydantic models validate all external data at boundaries
- Pure functions preferred; side effects (DB writes, API calls) isolated in explicit I/O modules

---

### 3.2 Layer Responsibilities

**Fetcher Layer:**

Purpose: Retrieve external data (forecasts, market data, station history)

Responsibilities:
- ✅ Fetch forecasts from Open-Meteo endpoints
- ✅ Fetch NOAA station historical data for bias calibration
- ✅ Fetch active weather markets from Gamma API
- ✅ Fetch live order book prices from CLOB API
- ❌ Perform any calculation or trading decision
- ❌ Write to database directly

Code pattern:
```python
async def fetch_forecast(
    lat: float, lon: float, models: list[str]
) -> Forecast:
    """Fetch and return raw forecast data."""
    ...
```

---

**Engine Layer:**

Purpose: Transform raw data into trading signals

Responsibilities:
- ✅ Apply bias correction to model forecasts
- ✅ Compute ensemble mean and standard deviation
- ✅ Fit probability distribution and map to market buckets
- ✅ Calculate edge between forecast probability and market price
- ❌ Place orders or manage positions
- ❌ Access database (receives data from pipeline)

Code pattern:
```python
def compute_edge(
    forecast: Forecast,
    market: Market,
    bias_correction: BiasCorrection,
) -> EdgeResult | None:
    """Return edge if signal exceeds threshold, else None."""
    ...
```

---

**Trader Layer:**

Purpose: Execute trading decisions and monitor positions

Responsibilities:
- ✅ Place market orders (FOK) via CLOB API
- ✅ Calculate position size via Kelly criterion
- ✅ Monitor open positions via WebSocket
- ✅ Submit market orders (FOK) for exits when price targets are hit
- ❌ Make trading decisions (receives decisions from engine)
- ❌ Fetch forecast data

Code pattern:
```python
def place_order(
    client: ClobClient,
    signal: TradeSignal,
) -> OrderResult:
    """Submit order and return result."""
    ...
```

---

**Database Layer:**

Purpose: Persist all data for audit and analysis

Responsibilities:
- ✅ Write forecast records
- ✅ Write trade/order records
- ✅ Write pipeline run metadata
- ✅ Provide queries for backtesting and analysis
- ❌ Contain business logic
- ❌ Initiate API calls

---

### 3.3 Testing Strategy

**Unit Tests:**
- Purpose: Test pure functions in isolation
- Scope: Single function or method
- Mocking: All external APIs and database calls mocked
- Coverage target: >= 80% for engine/ and trader/sizing.py
- Run: `pytest tests/unit/`

**Integration Tests:**
- Purpose: Test real API clients against live (read-only) endpoints
- Scope: Fetcher modules hitting actual Open-Meteo and Gamma APIs
- Environment: Live APIs, no database required
- When to run: Manual or CI with network access; never place orders
- Run: `pytest tests/integration/ -m "not live_trade"`

**Backtest Tests:**
- Purpose: Validate edge detection on historical data
- Scope: Full pipeline with historical forecast archive + known outcomes
- Environment: Local SQLite, cached historical data
- When to run: Before any live trading parameter change
- Run: `python scripts/backtest.py --months 6`

---

## 4. Security Guidelines

### 4.1 Authentication & Authorization

**Authentication:**
- Mechanism: Wallet-based EIP-712 signatures via `py-clob-client`
- Private key: Stored only in environment variable `POLYMARKET_PRIVATE_KEY`, never committed
- API credentials: Derived L2 key from `py-clob-client`, stored in `.env` after first run
- Invalidation: Rotate by generating new wallet or revoking API credentials

**Authorization:**
- Model: Single operator — no RBAC needed
- Permission checks: None beyond wallet ownership

**Implementation:** See `src/config.py` for env var loading; see `src/trader/clob.py` for client initialization.

---

### 4.2 Input Validation

**Validation library:** Pydantic v2 models

**Where:** API boundary (all external JSON parsed into Pydantic models)

**Validate:**
- ✅ All Open-Meteo response fields (temperatures are numeric, dates are ISO format)
- ✅ All Polymarket market structures (condition_id, token_ids, outcome prices)
- ✅ All order parameters (price in [0.01, 0.99], size > 0)
- ✅ Config values (lat/lon in valid ranges, positive thresholds)

**Sanitize:**
- Trim all string inputs from APIs
- Normalize city names to lowercase for keys
- Round all prices to 2 decimal places (Polymarket precision)

**Example:**
```python
from pydantic import BaseModel, Field

class OrderParams(BaseModel):
    token_id: str = Field(min_length=1)
    price: float = Field(ge=0.01, le=0.99)
    size: float = Field(gt=0)
    side: Literal["BUY", "SELL"]
```

---

### 4.3 Data Protection

**Secrets:**
- Storage: `.env` file local only; never committed
- Access: Loaded via `pydantic-settings` at runtime
- Rotation: Manual — generate new wallet, update `.env`, delete old

**Sensitive data:**
- Private key: Never logged, never printed, never serialized
- Wallet address: Log truncated (`0x1234...abcd`)
- API credentials: Same protection as private key

**Database:**
- Use parameterized queries in all SQL (prevents injection)
- Database file permissions: `chmod 600` on SQLite file
- No PII stored (operator identity not recorded)

---

### 4.4 Security Headers

Not applicable — this is a CLI/service application, not a web server.

---

## 5. Performance Guidelines

### 5.1 Database Optimization

**Query patterns:**
- ✅ Index on `forecasts.run_id`, `forecasts.city`, `forecasts.timestamp`
- ✅ Index on `trades.market_id`, `trades.status`
- ✅ Use LIMIT on analysis queries
- ❌ No N+1 queries — batch inserts for pipeline run records
- ❌ No SELECT * in analysis scripts

**Connection management:**
- SQLite: Single connection per pipeline run, closed on completion
- Connection timeout: 30 seconds

**Example:**
```sql
-- Good: indexed lookup
SELECT * FROM forecasts WHERE run_id = ? AND city = ?;

-- Good: batch insert
INSERT INTO forecasts (run_id, city, model, temperature, timestamp)
VALUES (?, ?, ?, ?, ?), (?, ?, ?, ?, ?);
```

---

### 5.2 Caching Strategy

**What to cache:**
- ✅ Historical NOAA station data (changes rarely, expensive to fetch)
- ✅ Market metadata from Gamma API (valid for hours)
- ✅ Bias correction factors (recalculated daily at most)
- ❌ Live order book prices (stale within seconds)
- ❌ Forecast data (new every 6 hours, cache only within a pipeline run)

**Cache layers:**
1. **In-memory**: ``ForecastCache`` owned by ``OpenMeteoClient`` and ``NoaaClient``
   (see ``fetcher/cache.py``). Process-local, TTL-bounded, thread-safe. Replaced
   the previous filesystem caches under ``data/forecasts/`` and
   ``data/historical/`` — those broke in Docker when the container user
   (uid 1000) could not write to a host-owned bind mount.
2. **In-memory** (per-instance): ``GammaClient`` caches market metadata for the
   pipeline run duration.
3. **Database**: Bias correction factors with ``computed_at`` timestamp.

**TTL strategy:**
- Open-Meteo responses: 6 hours (refetch each pipeline cycle; Open-Meteo
  forecasts refresh every ~6h)
- NOAA station observations: 7 days (refetch weekly; historical data does
  not change once published)
- Market metadata: 6 hours (refetch each cycle)
- Bias corrections: 24 hours (recalculate daily)

**Invalidation:**
- The in-memory cache is process-local and naturally invalidated on
  container restart (one extra API call per restart — acceptable).
- The previous filesystem caches required manual deletion; with the move
  to in-memory this is no longer applicable.

---

### 5.3 Rate Limiting

**Limits:**
- Open-Meteo: No explicit limit documented; use polite delays (max 10 req/sec)
- Polymarket Gamma API: No auth required; be respectful
- Polymarket CLOB API REST: 60 requests/minute per IP
- Polymarket CLOB API WebSocket: Subscribe to markets, don't poll

**Response when exceeded:**
- Retry with exponential backoff: 1s, 2s, 4s
- After 3 failures: skip and log error, continue pipeline

**Implementation:** See `src/fetcher/_client.py` for shared retry decorator.

---

## 6. Observability

### 6.1 Monitoring Metrics

**Key metrics:**
- Pipeline runs per day (should be 4)
- Pipeline run duration (fetch → trade completion)
- Forecast fetch success rate per model
- Edge detection count per cycle
- Orders placed per cycle
- Open positions count
- Position PnL (unrealized and realized)

**Tools:** Structured logging to stdout/file; metrics computed from database queries

**Dashboards:** `scripts/metrics.py` outputs summary tables; future: Grafana via PostgreSQL

---

### 6.2 Alerting

**Alert on:**
- 🚨 Pipeline fails 2+ consecutive runs
- 🚨 Order placement fails with non-retryable error
- 🚨 WebSocket connection drops for > 5 minutes while positions open
- 🚨 Forecast fetch fails for all models for a configured city

**Channels:** Log file + operator manual review (no paging — this is not a 24/7 critical service)

**Don't alert on:**
- Single failed model (fallback exists)
- No edge detected (normal operating condition)
- Minor price movements

---

### 6.3 Health Checks

**Liveness probe:**
- Endpoint: Log file timestamp check
- Checks: Process is running and logging
- Response: `python scripts/health.py` returns 0 if process alive within last hour

**Readiness probe:**
- Checks: Database writable, Open-Meteo reachable, CLOB API reachable
- Response: JSON with per-dependency status

**Example response:**
```json
{
  "status": "ready",
  "checks": {
    "database": "ok",
    "open_meteo": "ok",
    "clob_api": "ok",
    "wallet_balance": "ok"
  }
}
```

---

## 7. Deployment & Operations

### 7.1 Environment Strategy

| Environment | Purpose | Deploy Trigger | Data |
|-------------|---------|----------------|------|
| **Local** | Development, manual testing | Code change | SQLite, fake/test wallet |
| **Paper** | Paper trading validation | Operator decision | SQLite, real market data, no orders |
| **Live** | Real trading | Operator decision after paper validation | SQLite/PostgreSQL, real wallet, real orders |

**Config differences:**
- Local: `DRY_RUN=true`, log level DEBUG, test cities only
- Paper: `DRY_RUN=true`, log level INFO, full city list
- Live: `DRY_RUN=false`, log level INFO, full city list, max position limits enabled

---

### 7.2 Deployment Process

**Pipeline steps:**
1. Lint (`ruff check .`)
2. Type check (`mypy src/`)
3. Unit tests (`pytest tests/unit/`)
4. Build: package install (`pip install -e .`)
5. Integration tests (`pytest tests/integration/ -m "not live_trade"`)
6. Deploy: `git pull` on VPS, restart systemd service or Docker container
7. Smoke test: Run `python scripts/health.py`

**Rollback:**
- Git-based: `git checkout <previous-tag>`, restart service
- Config rollback: Restore `.env` from backup

**Artifacts:**
- Source code in Git repository
- SQLite database file (backed up daily)

---

### 7.3 Database Schema

**Tool:** Single schema file + per-backend loaders

**Source of truth:** `src/weather_forecast/db/schema.sql` (3 tables: `bias_factors`, `positions`, `position_legs`)

**Per-backend loaders:**
- `db/sqlite_backend.py` — runs the file via `sqlite3.Connection.executescript` on first connect (tests + local dev).
- `db/postgres_backend.py` — reads the same file, applies a mechanical SQLite→Postgres translation (`INTEGER PRIMARY KEY AUTOINCREMENT` → `SERIAL`, `TIMESTAMP` → `TIMESTAMPTZ`, `CURRENT_TIMESTAMP` → `NOW()`, `REAL` → `DOUBLE PRECISION`, drops `PRAGMA` lines), then executes on first connect (production).

**Why no separate `migrations/` directory:** the dual-migration model (separate `.sql` files per backend) was retired in T-060a (2026-07-06) when the `runs` / `forecasts` / `markets` tables were dropped and the remaining 3 tables consolidated. With a single schema and `CREATE TABLE IF NOT EXISTS` everywhere, the in-place translation in `db/postgres_backend.py` is the single source of truth — see ADR-005 Addendum 2026-07-06.

**Process (schema changes):**
1. Edit `src/weather_forecast/db/schema.sql` (additive only — see Rules below).
2. Test on fresh local SQLite (`pytest`).
3. Verify the translation is dialect-correct (`db/postgres_backend.py:31` covers the mechanical cases).
4. Apply to live Postgres during maintenance window (the bot re-runs `_ensure_schema()` on first connect).

**Rules:**
- ✅ Migrations must be backward-compatible (only additive changes)
- ✅ Never rename columns; add new and deprecate old
- ❌ Never drop data in a schema change
- ❌ Never edit the schema while a position is open (additive changes are safe; destructive ones are not)

---

## 8. Decision Log (ADRs)

### 8.1 ADR-001: Python 3.12 as Primary Language

**Date:** 2026-05-24
**Status:** Accepted

**Context:**
Need a language with strong ecosystem for HTTP APIs, data science, and blockchain interaction. Bot runs as a scheduled service, not a web server.

**Decision:**
Use Python 3.12+ with modern tooling (ruff, httpx, Pydantic v2).

**Consequences:**
- ✅ Polymarket provides official `py-clob-client` Python SDK
- ✅ Excellent data science libraries (numpy, scipy)
- ✅ Fast development velocity
- ❌ GIL limits true parallelism (acceptable — bot is I/O bound)
- ❌ Type safety weaker than Rust/Go (mitigated by mypy + Pydantic)

**Alternatives Considered:**
- **TypeScript/Node**: Strong async, but `py-clob-client` is Python-only; would need to reimplement CLOB client
- **Rust**: Excellent performance, but much slower development; overkill for I/O-bound bot

---

### 8.2 ADR-002: SQLite as Primary Database

**Date:** 2026-05-24
**Status:** Accepted

**Context:**
Single operator, single instance, moderate data volume (hundreds of forecasts/day, dozens of trades/day). Need zero-config setup.

**Decision:**
Use SQLite (stdlib) as primary database. Provide upgrade path to PostgreSQL via shared SQL abstraction.

**Consequences:**
- ✅ Zero setup, single file, easy backups
- ✅ Sufficient for expected data volume
- ✅ Portable across local and VPS environments
- ❌ Not suitable for concurrent writes (acceptable — single process)
- ❌ Harder to query externally than PostgreSQL

**Alternatives Considered:**
- **PostgreSQL**: Better for querying, but requires setup and running server
- **JSON files**: Too unstructured for relational queries needed for backtesting

---

### 8.3 ADR-003: APScheduler for Pipeline Orchestration

**Date:** 2026-05-24
**Status:** Accepted

**Context:**
Pipeline must run 4 times daily at specific UTC times (00:15, 06:15, 12:15, 18:15). Need reliable scheduling within a long-running Python process.

**Decision:**
Use APScheduler with CronTrigger for UTC-based scheduling.

**Consequences:**
- ✅ Python-native, integrates cleanly
- ✅ Cron syntax for complex schedules
- ✅ Handles timezone correctly
- ❌ Adds dependency (acceptable — well-maintained)

**Alternatives Considered:**
- **systemd timers**: Linux-only, requires systemd knowledge
- **cron**: Simple but less visibility into job state and failures

---

### 8.4 ADR-004: Direct API Clients over py-clob-client Abstraction

**Date:** 2026-05-24
**Status:** Accepted

**Context:**
Polymarket provides `py-clob-client` but it's opinionated and may not expose all needed functionality (e.g., specific WebSocket endpoints, batch operations).

**Decision:**
Use `py-clob-client` for order placement and authentication (complex, well-tested). Implement custom lightweight clients for Open-Meteo and Gamma APIs using `httpx`.

**Consequences:**
- ✅ Leverages official SDK for critical trading paths
- ✅ Custom clients are simpler and easier to debug for read-only APIs
- ✅ `httpx` provides async where beneficial
- ❌ More code to maintain for custom clients

**Alternatives Considered:**
- **Use py-clob-client for everything**: Gamma/market discovery not covered by this SDK
- **Implement raw CLOB client**: Too complex, risk of signing bugs

### 8.5 ADR-005: PostgreSQL via Docker Compose for Production Deployment, SQLite Retained for Tests

**Date:** 2026-06-11
**Status:** Accepted (partially supersedes ADR-002 for production deployment; ADR-002's SQLite choice remains valid for the test environment)

**Summary:** Production deployment moves to PostgreSQL 16 inside a Docker Compose stack; tests continue to use SQLite in-memory. A thin per-driver abstraction in `db/connection.py` dispatches to `sqlite_backend.py` (extracted) or `postgres_backend.py` (new, `psycopg[binary]>=3.1,<4`) by `DATABASE_URL` scheme. The schema is a single file (`src/weather_forecast/db/schema.sql`); the postgres backend applies a mechanical SQLite→Postgres translation at load time. No Postgres testcontainers integration test (operator decision 2026-06-11); end-to-end verification via the manual compose smoke test (T-036). **The dual-migration-file model in Decision 4 was retired 2026-07-06 (T-060a) — see Addendum 2026-07-06.**

**Full record:** `docs/adrs/adr-005-postgres-deployment.md`

**Related tasks:** T-026 → T-032, T-034, T-035, T-036

### 8.6 ADR-006: Telegram Operator Interface via aiogram (Separate Compose Service)

**Date:** 2026-07-03
**Status:** Superseded by ADR-007 (2026-07-03)

**Summary:** Operator-only Telegram interface (`aiogram` v3) for listing and manually closing positions, running as a third service (`operator-bot`) in the Docker Compose stack alongside `bot` and `postgres`. Calls into a new UI-agnostic `OperatorService` that uses a new async DB layer in parallel with the existing sync one (`psycopg.AsyncConnection` for prod, `asyncio.to_thread` over sync `sqlite3` for tests). Authorization is a `chat_id` allowlist; `DRY_RUN` gates order submission exactly like the existing pipeline. **Superseded by ADR-007:** the bot now runs in-process with the scheduler (one `bot` service) so it can read the in-memory `GlobalScheduler` singleton without a DB table.

**Full record:** `docs/adrs/adr-006-telegram-operator-interface.md`

**Related tasks:** T-040, T-041, T-042, T-043

---

### 8.7 ADR-007: Operator Bot Runs In-Process with the Scheduler

**Date:** 2026-07-03
**Status:** Accepted

**Summary:** Supersedes ADR-006's separate-service decision. The Telegram operator bot runs in the same process as the `GlobalScheduler` (T-044), sharing the `bot` compose service. `weather_forecast.main.main()` (the package entry point) starts the scheduler and, when `settings.operator.enabled`, starts the `OperatorBot` in the main thread's asyncio loop; the bot reads scheduler state directly via `get_global_scheduler()` (no DB table). The `operator-bot` compose service and `scripts/operator_bot.py` are removed; signal handling is owned by `main()`. The scheduler subpackage is a library; bootstrap lives in `weather_forecast/main.py`.

**Full record:** `docs/adrs/adr-007-in-process-operator-bot.md`

**Related tasks:** T-044, T-045, T-046

---

### 8.8 ADR-008: Service Abstraction for Long-Lived Processes

**Date:** 2026-07-03
**Status:** Accepted

**Summary:** Introduces a `Service` ABC + `ServiceRegistry` as a peer of `Job` + `GlobalScheduler`. The new code lives in `src/weather_forecast/service/` (a new subpackage, sibling of `scheduler/`, not inside it). `Service` is the abstraction for unscheduled, long-lived processes (e.g. the Telegram operator bot, the WebSocket price monitor); `Job` remains the abstraction for scheduled (cron) work. The two are independent: the scheduler owns jobs, the registry owns services, and `main.py` composes them. The `Service` interface is **fully async**: `start()` / `stop()` / `pause()` / `resume()` are `async def`; the base class owns the `asyncio.Task` for asyncio-native loop-owners (subclasses implement `async _run()`), and subclasses with non-asyncio backends (e.g. thread-based workers) override `start()` / `stop()` directly. The registry's `start_all()` / `stop_all()` are `async` — they schedule / cancel + await each service's task and return; service tasks run in the background on the active event loop, and `main.py` waits on a shutdown event. No auto-restart on failure (Docker's `restart: unless-stopped` handles process-level recovery); the registry surfaces failures in `get_status()`. The Telegram operator bot was the first concrete `Service` (via `OperatorBotService` in T-048); the WebSocket price monitor follows in T-049.

**Full record:** `docs/adrs/adr-008-service-abstraction.md`

**Related tasks:** T-047, T-048, T-049

---

### 8.9 ADR-009: Position Resolution Architecture (T-061)

**Date:** 2026-07-07
**Status:** Accepted (lifecycle gating superseded in part by ADR-016)

**Summary:** A new `PositionResolverService` (`src/weather_forecast/services/position_resolver.py`) detects Polymarket market resolution and finalises open positions via DB writes + on-chain token redemption. The service is a `Service` (ADR-008). Original gating used `PositionWatcher` + `STOPPED`-when-empty; ADR-016 supersedes that path — the resolver stays `RUNNING` and publishes `waiting_for_positions` / `monitoring_positions` while owning its own bus subscriptions. The resolver owns its own on-chain action via a `Redeemer` Protocol + `MockRedeemer` (a real `web3.py` UMX/CTF implementation is a focused follow-up; `py-clob-client` does not expose a `redeem()` method). Idempotent at every layer (poll re-runs are no-ops, `mark_resolved_leg` has `AND status='open'`, position-level check short-circuits). Telegram notifier gains three new handlers (`POSITION_RESOLVED`, `POSITION_RESOLUTION_UNKNOWN`, `POSITION_REDEEM_FAILED`) so the operator is alerted for every resolution path. Shipped as 6 small PRs (T-061 PR 1–6) for reviewability. The position-monitor leak fix (T-061 PR 3) — symmetric WS `unsubscribe` for any condition whose refcount drops to 0 — is bundled per the plan.

**Full record:** `docs/adrs/adr-009-position-resolution.md`

**Related tasks:** T-061 (PR 1–6)

---

### 8.10 ADR-014: Global Opportunity Discovery with Settlement-Gated City Registry

**Date:** 2026-07-09
**Status:** Accepted

**Summary:** Inverts the trading pipeline from city-centric to **market-first**: fetch all Gamma weather markets, gate on cities with a known NOAA settlement station in `config/cities.yaml`, score every eligible market, rank globally, and emit only the top-N signals (respecting `max_open_positions` and `position_budget`). Forecasts are cached per `(city, target_date)` within a run. Unknown cities are logged and skipped until the operator adds a registry entry (lazy expansion in T-065). The registry remains the auditable source of settlement truth — fully city-agnostic geocoding without station mapping is rejected.

**Full record:** `docs/adrs/adr-014-global-opportunity-discovery.md`

**Related tasks:** T-062, T-063, T-064, T-065 (superseded by T-071)

---

### 8.11 ADR-015: Gamma-Sourced Settlement Registry and City Discovery

**Date:** 2026-07-09
**Status:** Accepted

**Summary:** Replaces manual `cities.yaml` as the runtime settlement source with Gamma-driven extraction: parse ICAO from `resolutionSource`, map to NOAA ISD via `station_registry.py`, persist the top-N liquid cities in the `cities` DB table, and recompute bias in `CityDiscoveryJob` (daily @ 03:00 UTC). YAML seeds the DB once on empty bootstrap. Cities without extractable or mappable settlement are skipped with Telegram alerts.

**Full record:** `docs/adrs/adr-015-gamma-settlement-city-discovery.md`

**Related tasks:** T-066, T-067, T-068, T-069, T-070, T-071

---

### 8.12 ADR-016: Service Operational States + Self-Owned Position Refresh

**Date:** 2026-07-17
**Status:** Accepted

**Summary:** Extends ADR-008 with an optional service-defined `operational_state` on `Service` / `ServiceSnapshot` (registry `ServiceStatus` unchanged). Removes the forwarding-only `PositionWatcher`; `PositionMonitorService` and `PositionResolverService` each own their `POSITION_OPENED` / `POSITION_CLOSED` subscriptions, stay `RUNNING` once started, and publish `waiting_for_positions` / `monitoring_positions` while gating their WebSocket / poll sub-tasks on the watch list. Operator Services view renders `operational_state` when present.

**Full record:** `docs/adrs/adr-016-service-operational-states.md`

**Related tasks:** T-072

---

## 9. Coding Standards

### 9.1 Language-Specific Conventions

**Naming:**
- Modules/files: `snake_case.py`
- Classes: `PascalCase`
- Functions/methods: `snake_case`
- Variables: `snake_case`
- Constants: `UPPER_SNAKE_CASE`
- Private methods: `_leading_underscore`

**Language features:**
- ✅ Use: `from __future__ import annotations` for forward references
- ✅ Use: `dataclasses` or Pydantic models for data containers
- ✅ Use: `async`/`await` for I/O-bound operations
- ❌ Avoid: `Any` type — use `object` or proper generics
- ❌ Avoid: bare `except:` — always catch specific exceptions

**Formatting:**
- Configured in `pyproject.toml`: `ruff` for lint and format
- Line length: 100 characters
- Import sorting: `ruff` isort rules

---

### 9.2 Comments & Documentation

**Comment when:**
- ✅ Non-obvious "why" decisions (e.g., why 15-minute delay after model update)
- ✅ Gotchas and warnings (e.g., Polymarket has no testnet)
- ✅ Complex probability calculations
- ❌ Not for: obvious "what" code does

**Documentation format:**
- Public APIs: Google-style docstrings
- Inline: Brief comments explaining rationale, not restating code

**Example:**
```python
def kelly_fraction(p_win: float, odds: float, fraction: float = 0.25) -> float:
    """Calculate fractional Kelly position size.

    Uses quarter-Kelly (0.25) by default to limit drawdown.
    Full Kelly is too aggressive for prediction markets with model uncertainty.

    Args:
        p_win: Estimated probability of winning (0-1)
        odds: Decimal odds, i.e. (1 - price) / price
        fraction: Kelly fraction multiplier (default 0.25)

    Returns:
        Fraction of bankroll to allocate (0 if no edge)
    """
```

---

### 9.3 Git Commit Messages

**Format:** Conventional Commits

```
<type>(<scope>): <subject>

<body>

<footer>
```

**Types:**
- `feat`: New functionality (new fetcher, new strategy)
- `fix`: Bug fix (wrong probability calculation, API timeout handling)
- `docs`: Documentation changes
- `refactor`: Code restructuring without behavior change
- `test`: Adding or updating tests
- `config`: Configuration or dependency changes

**Examples:**
```
feat(engine): add ECMWF model to ensemble

fix(fetcher): handle missing temperature field in Open-Meteo response

docs(readme): add wallet setup instructions
```

---

## 10. Extensibility & Future Work

### 10.1 Extension Points

**Designed for extension:**
- **Forecast models**: Plugin system in `src/fetcher/` — add new model client by implementing `ForecastClient` protocol
- **Trading strategies**: `src/engine/edge.py` accepts strategy functions; easy to add mean-reversion, momentum, etc.
- **Position sizing**: `src/trader/sizing.py` accepts sizing functions; can replace Kelly with fixed-size or risk-parity
- **Output formats**: Database abstraction allows swapping SQLite for PostgreSQL, or adding webhook alerts

**How to extend:**
- Add new fetcher: Create module in `src/fetcher/`, register in `src/fetcher/__init__.py`
- Add new strategy: Implement `EdgeStrategy` protocol, configure in `config/default.yaml`

**Planned extensions:**
- Grafana dashboard via PostgreSQL backend
- Additional prediction markets (Kalshi, Betfair) via adapter pattern
- Machine learning calibration layer (train on historical forecast errors)

---

### 10.2 Tech Debt Tracking

**Document debt:**
- In code: `# TODO(T-XXX): [Description]` — reference tracker.md task IDs
- In tracker.md: Tasks with type "tech-debt"
- In handoff.md: If blocking future work

**Review cadence:** Weekly during active development, monthly during maintenance

**Priority criteria:**
- Blocks a feature or market expansion
- Security risk (dependency CVE, secret handling)
- Performance degradation (API latency increasing, DB bloat)

---

## 11. Changelog

| Date | Version | Changes | Author |
|------|---------|---------|--------|
| 2026-05-24 | 1.0 | Initial design document from PLAN.md | AI Assistant |

---

## Appendix A: Useful References

**Official Documentation:**
- Open-Meteo API: https://open-meteo.com/en/docs
- Open-Meteo ECMWF: https://open-meteo.com/en/docs/ecmwf-api
- Open-Meteo GFS: https://open-meteo.com/en/docs/gfs-api
- Open-Meteo Historical: https://open-meteo.com/en/docs/historical-forecast-api
- Polymarket API Docs: https://docs.polymarket.com
- py-clob-client: https://pypi.org/project/py-clob-client/

**Security:**
- OWASP Top 10: https://owasp.org/www-project-top-ten/
- Polygon Bridge: https://portal.polygon.technology/bridge

**Design Patterns:**
- Strategy pattern for trading strategies
- Adapter pattern for prediction market integrations
- Repository pattern for database access

**Internal:**
- Scope: `docs/SCOPE.md`
- Plan: `docs/PLAN.md`
- Tracker: `docs/TRACKER.md`
- Methodology: `docs/METHODOLOGY.md` (if exists)

---

**End of design.md**
