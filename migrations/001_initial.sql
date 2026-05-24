-- Migration: 001_initial
-- Description: Initial schema for weather forecast trading bot
-- Created: 2026-05-24

-- Enable foreign key constraints
PRAGMA foreign_keys = ON;

-- ---------------------------------------------------------------------------
-- Pipeline runs: one row per pipeline execution
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS runs (
    id TEXT PRIMARY KEY,           -- UUID v4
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
-- Trades: orders placed via CLOB API
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS trades (
    id TEXT PRIMARY KEY,           -- UUID v4
    run_id TEXT NOT NULL,
    condition_id TEXT NOT NULL,
    token_id TEXT NOT NULL,
    side TEXT NOT NULL
        CHECK (side IN ('BUY', 'SELL')),
    price REAL NOT NULL,
    size REAL NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending', 'submitted', 'filled', 'partially_filled', 'cancelled', 'failed', 'dry_run')),
    order_id TEXT,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (run_id) REFERENCES runs(id) ON DELETE CASCADE
);

-- ---------------------------------------------------------------------------
-- Positions: open and closed positions tracked by the monitor
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS positions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    trade_id TEXT NOT NULL,
    condition_id TEXT NOT NULL,
    token_id TEXT NOT NULL,
    entry_price REAL NOT NULL,
    current_price REAL,
    size REAL NOT NULL,
    status TEXT NOT NULL DEFAULT 'open'
        CHECK (status IN ('open', 'closed')),
    opened_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    closed_at TIMESTAMP,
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
    bias REAL NOT NULL,
    sample_size INTEGER NOT NULL,
    std REAL NOT NULL,
    computed_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (city, model_name)
);

-- Look up open positions
CREATE INDEX IF NOT EXISTS idx_positions_status ON positions(status);
CREATE INDEX IF NOT EXISTS idx_positions_trade_id ON positions(trade_id);
CREATE INDEX IF NOT EXISTS idx_positions_condition_id ON positions(condition_id);
CREATE INDEX IF NOT EXISTS idx_positions_token_id ON positions(token_id);
