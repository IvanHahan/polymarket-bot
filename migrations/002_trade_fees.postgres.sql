-- Migration: 002_trade_fees (PostgreSQL dialect)
-- Description: Per-position commission/fee tracking for Polymarket taker fees.
--              Mirror of 002_trade_fees.sql (SQLite) — adds trades.fee_rate
--              (audit), positions.fee_rate (denormalized from trade), and
--              positions.fees_paid (cumulative USDC fees). All columns are
--              nullable / have safe defaults so pre-fee-tracking positions
--              contribute 0 to PnL aggregations.
-- Created: 2026-07-04
--
-- Translation rules applied (see docs/adrs/adr-005-postgres-deployment.md):
--   * REAL -> DOUBLE PRECISION
--   * ADD COLUMN IF NOT EXISTS is supported on PostgreSQL 9.6+

-- ---------------------------------------------------------------------------
-- Trades: rate that applied at trade time (audit; the fee amount itself
-- lives on the position row as ``positions.fees_paid``)
-- ---------------------------------------------------------------------------
ALTER TABLE trades ADD COLUMN IF NOT EXISTS fee_rate DOUBLE PRECISION;

-- ---------------------------------------------------------------------------
-- Positions: per-position fee economics
-- ---------------------------------------------------------------------------
ALTER TABLE positions ADD COLUMN IF NOT EXISTS fee_rate DOUBLE PRECISION;
ALTER TABLE positions ADD COLUMN IF NOT EXISTS fees_paid DOUBLE PRECISION NOT NULL DEFAULT 0.0;
