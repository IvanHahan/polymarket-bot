-- Schema: positions + position_legs
-- Source of truth for the trading bot's database. The bot persists only
-- the operator's exposure (positions and their per-token legs); orders
-- are transient events handled in memory by the trading service.
--
-- A position is the risk-management unit opened by one strategy signal.
-- It carries the aggregate exit config (target_delta, stop_loss_delta)
-- and the run that opened it. A position contains one or more legs;
-- today every position has exactly one leg, but the data model supports
-- a single position opening multiple token orders (e.g. a YES+NO lock,
-- a cross-bucket weather bet) without a schema change.
--
-- A position leg is one token we hold: a single (token_id, direction)
-- with its own entry, size, fees, and order_id. The leg's P&L is
-- computed from (current_price - entry_price) * size (YES) or
-- (entry_price - current_price) * size (NO); the position's P&L is the
-- sum of its leg P&Ls minus aggregate fees.
--
-- Syntax note: this file is written in SQLite-flavoured SQL. The
-- PostgreSQL backends (``db/postgres_backend.py``,
-- ``db/postgres_async_backend.py``) apply a small mechanical
-- translation at load time: AUTOINCREMENT → SERIAL, TIMESTAMP →
-- TIMESTAMPTZ, DEFAULT CURRENT_TIMESTAMP → DEFAULT NOW(), REAL →
-- DOUBLE PRECISION, and PRAGMA lines are dropped. The source of
-- truth is this file; the translations are invisible to the user.

-- ---------------------------------------------------------------------------
-- Pipeline runs: one row per pipeline execution
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS runs (
    id TEXT PRIMARY KEY,
    started_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    completed_at TIMESTAMP,
    status TEXT NOT NULL DEFAULT 'running'
        CHECK (status IN ('running', 'completed', 'failed')),
    error_message TEXT
);

-- ---------------------------------------------------------------------------
-- Forecasts: raw and ensemble forecasts fetched per run
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS forecasts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL,
    city TEXT NOT NULL,
    model TEXT NOT NULL,
    forecast_date DATE NOT NULL,
    temperature REAL NOT NULL,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (run_id) REFERENCES runs(id) ON DELETE CASCADE
);

-- ---------------------------------------------------------------------------
-- Markets: Polymarket weather markets discovered via Gamma API
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS markets (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    condition_id TEXT NOT NULL,
    question TEXT NOT NULL,
    city TEXT NOT NULL,
    bucket_temp REAL NOT NULL,
    token_ids_json TEXT NOT NULL,
    fetched_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- ---------------------------------------------------------------------------
-- Bias factors: per-city, per-model calibration offsets
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS bias_factors (
    city TEXT NOT NULL,
    model_name TEXT NOT NULL,
    bias REAL NOT NULL,
    sample_size INTEGER NOT NULL,
    std REAL NOT NULL,
    computed_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (city, model_name)
);

-- ---------------------------------------------------------------------------
-- Positions: the risk-management unit (one or more legs)
--   * ``status`` is open while any leg is open, closed when all legs
--     are closed.
--   * ``target_delta`` and ``stop_loss_delta`` are the aggregate exit
--     thresholds used by the position monitor.
--   * ``run_id`` is the pipeline run that opened the position (every
--     position is opened by exactly one strategy signal).
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS positions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'open'
        CHECK (status IN ('open', 'closed')),
    opened_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    closed_at TIMESTAMP,
    target_delta REAL NOT NULL DEFAULT 0.20,
    stop_loss_delta REAL NOT NULL DEFAULT 0.20,
    FOREIGN KEY (run_id) REFERENCES runs(id) ON DELETE CASCADE
);

-- ---------------------------------------------------------------------------
-- Position legs: one row per token we hold
--   * ``condition_id`` is the Polymarket market this leg is on.
--   * ``direction`` is YES or NO — which token of the market we hold.
--   * ``entry_price`` is the fill price at open; ``current_price`` is
--     the live midpoint; ``exit_price`` is set on close.
--   * ``fees_paid`` is the cumulative Polymarket taker fee (open leg
--     at insert time, close leg added at close time).
--   * ``order_id`` is the CLOB-assigned order id from the open.
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS position_legs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    position_id INTEGER NOT NULL,
    condition_id TEXT NOT NULL,
    token_id TEXT NOT NULL,
    direction TEXT NOT NULL
        CHECK (direction IN ('YES', 'NO')),
    entry_price REAL NOT NULL,
    current_price REAL,
    exit_price REAL,
    size REAL NOT NULL,
    fee_rate REAL,
    fees_paid REAL NOT NULL DEFAULT 0.0,
    order_id TEXT,
    status TEXT NOT NULL DEFAULT 'open'
        CHECK (status IN ('open', 'closed')),
    opened_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    closed_at TIMESTAMP,
    FOREIGN KEY (position_id) REFERENCES positions(id) ON DELETE CASCADE
);

-- ---------------------------------------------------------------------------
-- Indexes for common query patterns
-- ---------------------------------------------------------------------------

-- Forecast lookups (engine analysis)
CREATE INDEX IF NOT EXISTS idx_forecasts_run_id ON forecasts(run_id);
CREATE INDEX IF NOT EXISTS idx_forecasts_city ON forecasts(city);
CREATE INDEX IF NOT EXISTS idx_forecasts_forecast_date ON forecasts(forecast_date);
CREATE INDEX IF NOT EXISTS idx_forecasts_run_city_date ON forecasts(run_id, city, forecast_date);

-- Market lookups
CREATE INDEX IF NOT EXISTS idx_markets_condition_id ON markets(condition_id);
CREATE INDEX IF NOT EXISTS idx_markets_city ON markets(city);

-- Position lookups (open positions, run correlation)
CREATE INDEX IF NOT EXISTS idx_positions_status ON positions(status);
CREATE INDEX IF NOT EXISTS idx_positions_run_id ON positions(run_id);

-- Position leg lookups (by position, by status, by token for the monitor)
CREATE INDEX IF NOT EXISTS idx_position_legs_position_id ON position_legs(position_id);
CREATE INDEX IF NOT EXISTS idx_position_legs_status ON position_legs(status);
CREATE INDEX IF NOT EXISTS idx_position_legs_token_id ON position_legs(token_id);
CREATE INDEX IF NOT EXISTS idx_position_legs_condition_id ON position_legs(condition_id);
