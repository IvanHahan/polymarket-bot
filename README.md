# Weather Forecast Trading Bot

Automated trading system for weather prediction markets on Polymarket. Fetches ensemble forecasts from Open-Meteo, detects mispriced markets, and executes trades when statistical edge exceeds threshold.

## Quick Start

```bash
# 1. Clone and enter directory
cd weather-forecast

# 2. Create virtual environment
python3.12 -m venv .venv
source .venv/bin/activate

# 3. Install dependencies
pip install -e ".[dev]"

# 4. Copy environment config
cp .env.example .env
# Edit .env with your wallet key and settings

# 5. Run tests
pytest

# 6. Run health check
python scripts/health.py

# 7. Start the bot (dry-run mode by default)
python -m weather_forecast
```

## Historical weather backtest

Replay resolved Celsius temperature markets with public Polymarket trades and archived
Open-Meteo forecasts. The city argument is the city portion of the Gamma event slug.
Use the settlement station's coordinates and IANA time zone.

```bash
python scripts/backtest.py historical --city london --start 2026-11-18 --end 2026-11-18 \
  --latitude 51.5053 --longitude 0.0553 --timezone Europe/London --fee-rate 0.05 \
  --output data/historical-backtest.json
```

Each market is evaluated once on the previous local day. The simulation uses one
share per selected market, a configurable forecast publication lag, and the most
recent trade per token within the staleness limit. Set the fee rate to the assumed
rate for your sample period. The price penalty accounts for adverse execution in
the estimate. Historical trades do not show available order-book depth.
Markets whose rules explicitly round to the nearest whole degree use centered
Celsius buckets. Other markets use the existing half-open degree boundaries.

Add `--production-scoring` to retrieve the configured ECMWF, GFS, and Best Match
archive runs and use the live strategy's market scorer and ranking. The report
lists archive coverage and execution assumptions, including proxy trade prices,
unavailable point-in-time bias corrections, and the per-city replay cap.

Use `python scripts/backtest.py historical --help` for thresholds and timing.
The original backtest command without `historical` uses synthetic inputs.

## Project Structure

```
weather-forecast/
├── src/weather_forecast/    # Main source code
│   ├── fetcher/              # Weather and market data fetching
│   ├── engine/               # Forecast processing and signal generation
│   ├── trader/               # Order placement and position monitoring
│   ├── models/               # Pydantic data models
│   └── db/                   # Database schema and queries
├── tests/                    # Unit and integration tests
├── scripts/                  # Backtesting and utilities
├── config/                   # City configs and defaults
├── data/                     # Forecast cache and database
└── docs/                     # Project documentation
```

## Documentation

- [Plan](docs/PLAN.md) — Original project plan and research
- [Scope](docs/SCOPE.md) — Project boundaries and success criteria
- [Design](docs/DESIGN.md) — Technical architecture and decisions
- [Tracker](docs/TRACKER.md) — Task tracking and progress

## Architecture

```
Scheduler (APScheduler)
  └── Pipeline (every 6h)
        ├── Fetcher: Open-Meteo forecasts + Polymarket markets
        ├── Engine: Bias correction → Ensemble → Probabilities → Edge
        └── Trader: Position sizing → Order placement → Monitoring
```

## Configuration

Edit `.env` for environment-specific settings:

| Variable | Default | Description |
|----------|---------|-------------|
| `DRY_RUN` | `true` | If true, validates but does not submit orders |
| `MIN_EDGE` | `0.08` | Minimum probability edge to trade (8%) |
| `KELLY_FRACTION` | `0.25` | Quarter-Kelly position sizing |
| `MAX_POSITION_SIZE` | `5.0` | Max USDC per position |

Cities and coordinates are configured in `config/cities.yaml`.

## Safety

- **Dry-run mode is default** — no real orders until you explicitly set `DRY_RUN=false`
- No testnet exists — paper trade for 2 weeks before live trading
- Start with $1-2 micro-bets for first 100 trades
- Review `docs/PLAN.md` §6 for risk mitigation strategies

## License

MIT
