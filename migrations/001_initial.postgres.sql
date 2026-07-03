-- Migration: 001_initial (PostgreSQL dialect)
-- Description: Initial schema for weather forecast trading bot (PostgreSQL flavor)
-- Source: 001_initial.sql (SQLite)
-- Created: 2026-06-23
--
-- Translation rules applied (see docs/adrs/adr-005-postgres-deployment.md):
--   * PRAGMA foreign_keys = ON          -> removed (default in PostgreSQL)
--   * INTEGER PRIMARY KEY AUTOINCREMENT -> BIGSERIAL PRIMARY KEY (NOT NULL implied)
--   * TIMESTAMP                          -> TIMESTAMPTZ
--   * DEFAULT CURRENT_TIMESTAMP          -> DEFAULT NOW()
--   * REAL                               -> DOUBLE PRECISION
--   * Foreign keys, CHECK constraints, indexes, CREATE TABLE IF NOT EXISTS,
--     CREATE INDEX IF NOT EXISTS are standard SQL and work in both dialects.

-- ---------------------------------------------------------------------------
-- Pipeline runs: one row per pipeline execution
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS runs (
    id TEXT PRIMARY KEY,           -- UUID v4
    started_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    completed_at TIMESTAMPTZ,
    status TEXT NOT NULL DEFAULT 'running'
        CHECK (status IN ('running', 'completed', 'failed')),
    error_message TEXT
);

-- ---------------------------------------------------------------------------
-- Forecasts: raw and ensemble forecasts fetched per run
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS forecasts (
    id BIGSERIAL PRIMARY KEY,
    run_id TEXT NOT NULL,
    city TEXT NOT NULL,
    model TEXT NOT NULL,
    forecast_date DATE NOT NULL,
    temperature DOUBLE PRECISION NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    FOREIGN KEY (run_id) REFERENCES runs(id) ON DELETE CASCADE
);

-- ---------------------------------------------------------------------------
-- Markets: Polymarket weather markets discovered via Gamma API
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS markets (
    id BIGSERIAL PRIMARY KEY,
    condition_id TEXT NOT NULL,
    question TEXT NOT NULL,
    city TEXT NOT NULL,
    bucket_temp DOUBLE PRECISION NOT NULL,
    token_ids_json TEXT NOT NULL,
    fetched_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- ---------------------------------------------------------------------------
-- Trades: orders placed via CLOB API
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS trades (
    id TEXT PRIMARY KEY,           -- UUID v4
    run_id TEXT NOT NULL,
    condition_id TEXT NOT NULL,
    token_id TEXT NOT NULL,
    side TEXT NOT NULL
        CHECK (side IN ('BUY', 'SELL')),
    price DOUBLE PRECISION NOT NULL,
    size DOUBLE PRECISION NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending', 'submitted', 'filled', 'partially_filled', 'cancelled', 'failed', 'dry_run')),
    order_id TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    FOREIGN KEY (run_id) REFERENCES runs(id) ON DELETE CASCADE
);

-- ---------------------------------------------------------------------------
-- Positions: open and closed positions tracked by the monitor
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS positions (
    id BIGSERIAL PRIMARY KEY,
    trade_id TEXT NOT NULL,
    condition_id TEXT NOT NULL,
    token_id TEXT NOT NULL,
    entry_price DOUBLE PRECISION NOT NULL,
    current_price DOUBLE PRECISION,
    size DOUBLE PRECISION NOT NULL,
    status TEXT NOT NULL DEFAULT 'open'
        CHECK (status IN ('open', 'closed')),
    opened_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    closed_at TIMESTAMPTZ,
    FOREIGN KEY (trade_id) REFERENCES trades(id) ON DELETE CASCADE
);

-- ---------------------------------------------------------------------------
-- Indexes for common query patterns
-- ---------------------------------------------------------------------------

-- Look up forecasts by pipeline run and city (engine analysis)
CREATE INDEX IF NOT EXISTS idx_forecasts_run_id ON forecasts(run_id);
CREATE INDEX IF NOT EXISTS idx_forecasts_city ON forecasts(city);
CREATE INDEX IF NOT EXISTS idx_forecasts_forecast_date ON forecasts(forecast_date);
CREATE INDEX IF NOT EXISTS idx_forecasts_run_city_date ON forecasts(run_id, city, forecast_date);

-- Look up markets by condition_id and city
CREATE INDEX IF NOT EXISTS idx_markets_condition_id ON markets(condition_id);
CREATE INDEX IF NOT EXISTS idx_markets_city ON markets(city);

-- Look up trades by run and status
CREATE INDEX IF NOT EXISTS idx_trades_run_id ON trades(run_id);
CREATE INDEX IF NOT EXISTS idx_trades_status ON trades(status);
CREATE INDEX IF NOT EXISTS idx_trades_condition_id ON trades(condition_id);
CREATE INDEX IF NOT EXISTS idx_trades_token_id ON trades(token_id);
CREATE INDEX IF NOT EXISTS idx_trades_created_at ON trades(created_at);

-- ---------------------------------------------------------------------------
-- Bias factors: per-city, per-model calibration offsets
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS bias_factors (
    city TEXT NOT NULL,
    model_name TEXT NOT NULL,
    bias DOUBLE PRECISION NOT NULL,
    sample_size INTEGER NOT NULL,
    std DOUBLE PRECISION NOT NULL,
    computed_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (city, model_name)
);

-- Look up open positions
CREATE INDEX IF NOT EXISTS idx_positions_status ON positions(status);
CREATE INDEX IF NOT EXISTS idx_positions_trade_id ON positions(trade_id);
CREATE INDEX IF NOT EXISTS idx_positions_condition_id ON positions(condition_id);
CREATE INDEX IF NOT EXISTS idx_positions_token_id ON positions(token_id);
