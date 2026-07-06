# scope.md

**Version:** 1.0
**Last updated:** 2026-05-24
**Status:** Active — defines project boundaries and success criteria

---

## Purpose

This document defines what we're building, why we're building it, what success looks like, and what's explicitly out of scope for the Weather Forecast Trading Bot.

---

## Vision

Build an automated trading system that detects mispriced weather prediction markets on Polymarket by comparing ensemble weather forecasts (Open-Meteo) against live market prices. The core edge is information asymmetry: weather models update every 6 hours on a fixed schedule, while market prices adjust slowly.

The system fetches multi-model forecasts, applies bias correction against historical NOAA station data, converts forecasts to bucket probabilities, compares them to market-implied probabilities, and executes market orders (FOK) when edge exceeds a configurable threshold.

---

## Goals (what success looks like)

- **Automated 6-hour pipeline**: Bot fetches forecasts, computes probabilities, detects edge, and places trades without manual intervention
- **Statistical edge validation**: Backtested win rate on historical forecasts demonstrates positive expected value before live capital is deployed
- **Multi-model ensemble**: Integrates GFS, ECMWF, and HRRR models with disagreement-based confidence filtering
- **Bias-corrected forecasts**: Station-specific calibration reduces model-to-settlement error to < 1°C mean absolute error
- **Paper trading validation**: 2-week manual paper trading period records predictions vs market outcomes before automation
- **Risk-controlled position sizing**: Kelly criterion with fractional multiplier (default 0.25) limits drawdown exposure
- **Trade logging & observability**: All forecasts, edges, orders, and outcomes are logged to a queryable database

---

## Success Metrics (SLOs)

- **Forecast fetch success rate**: >= 99% per 6-hour cycle
- **Paper trade edge accuracy**: >= 60% predicted edge direction within 48h markets (measured over 100+ trades)
- **Backtest Sharpe ratio**: >= 1.0 on 6+ months of historical data
- **Live trade win rate**: >= 55% over first 100 micro-trades ($1-2 per trade)
- **System uptime**: >= 99% during model update windows (00:00, 06:00, 12:00, 18:00 UTC)
- **API rate limit compliance**: 0 rate-limit violations per week
- **Order placement latency**: <= 30 seconds from model update fetch to submitted order
- **Deployment stack readiness**: `docker compose up` reaches a healthy state (both `bot` and `postgres` services report `healthy`) in <60s on a fresh clone with a populated `.env`

---

## In Scope

- Multi-model weather forecast fetching (Open-Meteo: GFS, ECMWF, HRRR, best_match)
- Historical NOAA station data integration for bias correction
- Probability distribution fitting (normal) and bucket mapping
- Polymarket Gamma API integration for market discovery
- Polymarket CLOB API integration for order book reading and order placement
- WebSocket price monitoring for open positions
- Edge detection engine with configurable threshold
- Kelly criterion position sizing with fractional multiplier
- Trade logging database — **PostgreSQL via Docker Compose for production deployment; SQLite retained for tests** (see `docs/adrs/adr-005-postgres-deployment.md`)
- Paper trading / backtesting mode (no real orders)
- APScheduler or cron-based 6-hour pipeline orchestration
- Configuration-driven city/market targeting
- Wallet setup documentation and one-time approval automation
- Multi-service container orchestration via Docker Compose (`bot` + `postgres` services, single shared `.env`)
- **Telegram operator interface (T-043)** — aiogram v3 bot, separate compose
  service (`operator-bot`), chat-id allowlist, dry-run by default;
  see [ADR-006](adrs/adr-006-telegram-operator-interface.md)

---

## Out of Scope (for now)

- Real-time arbitrage across multiple prediction markets (focus is Polymarket only)
- Machine learning model training beyond simple ensemble averaging
- Non-weather Polymarket markets (politics, sports, crypto)
- Mobile app or web dashboard for monitoring (CLI/logs only)
- Multi-user or fund-management features (single operator)
- Advanced order types beyond market/limit orders (no stop-loss, trailing stops)
- Cross-exchange hedging or portfolio-level risk management
- On-chain smart contract development (uses Polymarket's existing CLOB)

---

## Constraints & Assumptions

**Constraints:**
- Polymarket has no sandbox/testnet; all order testing uses real USDC on Polygon
- Open-Meteo free tier: no API key, no cost for non-commercial use, rate limits apply
- CLOB API rate limit: 60 requests/minute for REST
- Operator must have MetaMask or compatible wallet with USDC on Polygon
- Operator must be in a jurisdiction where Polymarket is accessible (not Ukraine, France, Belgium, potentially USA)

**Assumptions:**
- Operator has basic Python proficiency and can run CLI commands
- Operator understands blockchain wallet basics (private keys, gas, approvals)
- Operator accepts financial risk of trading losses; bot provides edge, not guarantee
- Weather models remain freely available via Open-Meteo
- Polymarket weather markets maintain $500+ liquidity in target buckets

---

## Stakeholders

| Stakeholder | Role | Responsibility |
|-------------|------|----------------|
| Operator (You) | Owner | Funds wallet, runs bot, monitors performance, adjusts parameters |
| AI Assistant | Implementer | Writes code, debugs, documents per methodology |
| Polymarket | External Platform | Provides market, settlement, APIs (no direct relationship) |
| Open-Meteo | External Data Source | Provides free forecast data (no commercial SLA) |

---

## Risks (initial)

- **Model forecast error** → Mitigation: Multi-model ensemble, only trade 24-48h markets, skip high-disagreement forecasts
- **Settlement station mismatch** → Mitigation: Bias-correct to specific NOAA station using 30+ days historical data
- **Thin liquidity / slippage** → Mitigation: Only trade markets with $500+ order book depth; check midpoint spread
- **Sophisticated competition** → Mitigation: Focus on niche cities, faster execution, expect edges to compress over time
- **Regulatory change** → Mitigation: Monitor Polymarket restrictions page, do not use VPN to bypass geo-blocks
- **No testnet for validation** → Mitigation: Paper trade for 2 weeks, then micro-bets ($1-2) for 100+ trades
- **API downtime or breaking changes** → Mitigation: Retry logic with exponential backoff, version-pin API client libraries

---

## Milestones (target dates, adjust as needed)

- **M1**: Forecast fetcher + bias correction working for 2-3 cities — Target: 2026-05-31
- **M2**: Paper trading validation complete (100+ recorded predictions) — Target: 2026-06-14
- **M3**: Backtest pipeline passing on 6+ months historical data — Target: 2026-06-21
- **M4**: Live bot running with micro-bets ($1-2), 100+ trades logged — Target: 2026-07-05
- **M5**: Full position sizing enabled, monitoring dashboard operational — Target: 2026-07-19

---

## Dependencies

| Dependency | Status | Owner | Risk if unavailable |
|------------|--------|-------|---------------------|
| Open-Meteo API | Available, free | Open-Meteo | Low — multiple fallback models |
| Polymarket Gamma API | Available, public | Polymarket | Medium — blocks market discovery |
| Polymarket CLOB API | Available, wallet-auth | Polymarket | High — blocks all trading |
| py-clob-client | Available on PyPI | Polymarket | Low — can implement raw API calls |
| Polygon network | Operational | Polygon Labs | Medium — blocks settlement |
| Wallet with USDC | Required, user-provided | Operator | High — blocks all live trading |

---

## Non-Goals (what we explicitly won't do)

- This is not a general-purpose prediction market bot (weather-only, Polymarket-only)
- This is not a meteorology research project (uses existing models, no novel forecasting)
- This is not a financial advisory service (operator assumes all trading risk)
- This is not a high-frequency trading system (6-hour cycle, not sub-second)
- This is not a multi-tenant SaaS product (single operator, local/VPS deployment)

---

## Changelog

| Date | Version | Changes | Author |
|------|---------|---------|--------|
| 2026-05-24 | 1.0 | Initial scope defined from PLAN.md | AI Assistant |

---

**End of scope.md**
