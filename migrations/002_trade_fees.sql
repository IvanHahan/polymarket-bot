-- Migration: 002_trade_fees
-- Description: Per-position commission/fee tracking for Polymarket taker fees.
--              Adds trades.fee_rate (audit: the rate that applied at trade time),
--              positions.fee_rate (denormalized from the trade so the position
--              can compute its own close fee without re-joining), and
--              positions.fees_paid (cumulative USDC fees on the position — open
--              leg at insert time, close leg added at close_position time).
--              All columns are nullable / have safe defaults so pre-fee-tracking
--              positions contribute 0 to PnL aggregations.
-- Created: 2026-07-04

-- ---------------------------------------------------------------------------
-- Trades: rate that applied at trade time (audit; the fee amount itself
-- lives on the position row as ``positions.fees_paid``)
-- ---------------------------------------------------------------------------
ALTER TABLE trades ADD COLUMN fee_rate REAL;

-- ---------------------------------------------------------------------------
-- Positions: per-position fee economics
--   * ``fee_rate``     — the rate that applied at open time (denormalized
--                        from the trade so the close path can compute the
--                        close leg without re-joining the trade row)
--   * ``fees_paid``    — cumulative USDC fees: open leg (at insert) plus
--                        close leg (at close_position); P&L formulas read
--                        this to subtract the cost from gross P&L
-- ---------------------------------------------------------------------------
ALTER TABLE positions ADD COLUMN fee_rate REAL;
ALTER TABLE positions ADD COLUMN fees_paid REAL NOT NULL DEFAULT 0.0;
