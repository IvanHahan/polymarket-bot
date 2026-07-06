# Weather prediction

# Polymarket Weather Trading — Complete Replication Plan

> **Verified May 2026** — All API links, market stats, and regulatory notes are checked against current sources.
> 

---

## Background: Who Are the Traders?

The "Chinese student" you heard about is most likely **Hans323** — actually a **23-year-old law student in Germany** — currently the **sixth-highest profit earner of all time** on Polymarket weather markets. His bets track daily temperatures across cities like London and New York. Other documented traders:

| Trader | Strategy | Result |
| --- | --- | --- |
| **Hans323** | Long-shot temperature bets at 8% odds | ~$1.11M profit on single position |
| **gopfan2** | Micro-bets at <$0.15, >$0.45, thousands of trades | $2M+ net profit |
| **neobrother** | Temperature laddering, fully automated | $20K+ profit |
| **meropi** | $1–$3 automated micro-bets, sometimes $0.01/share | ~$30K, payoffs up to 500x |

**The core edge is not meteorology skill — it's information asymmetry**: weather models update every 6 hours on a fixed schedule; Polymarket prices update slowly.

---

## Phase 1: Understand the Market Structure

### 1.1 How Polymarket Weather Markets Work

- Every outcome share is priced **$0.01–$0.99**, paying **$1.00** on resolution
- Price = implied probability (e.g., $0.18 share = 18% chance)
- Markets are structured as **discrete temperature buckets**, e.g.:
    - "Highest temperature in London on June 5 — will it be 18°C?"
    - You buy YES or NO shares in each bucket
- As of May 2026: **570+ active weather markets**, $16.5M+ cumulative volume; single daily temperature markets clear **$300K–$400K in 24h volume**

### 1.2 Settlement Sources

Every market's **Rules section** specifies the resolution data source — check it before trading. Common sources:

- **NOAA official station records** (most common)
- **Weather Underground** verified data
- **AccuWeather** verified data
- National Weather Service / National Hurricane Center

> ⚠️ **Critical**: Your forecast model must match the settlement station. NOAA station readings can differ from model grid points — a sensor in direct sunlight may read higher than nearby stations.
> 

### 1.3 Regulatory Status (Check Your Jurisdiction!)

The situation is fluid — sources conflict. Verify before funding a wallet:

| Region | Status (May 2026) |
| --- | --- |
| **Ukraine** | ⛔ Restricted by KRAIL |
| **France, Belgium** | ⛔ Geoblocked |
| **USA** | ⚠️ Conflicting sources — some say re-opened Feb 2026, others say still blocked; **verify officially at polymarket.com** |
| **UK, Germany, most EU** | ✅ Generally available |
| **Most of world (~180 countries)** | ✅ Available |

> ⚠️ **Do not use a VPN** to bypass geo-blocks. Polymarket's ToS section 2.1.4 explicitly prohibits this, and the platform uses detection tools beyond IP checking — accounts can be frozen.
> 

---

## Phase 2: Data Stack Setup

### 2.1 Primary Forecast Source — Open-Meteo (Free, No Key Required)

Open-Meteo aggregates 30+ national weather models including NOAA GFS and ECMWF IFS. No API key, no cost for non-commercial use.

**Model update schedule** (UTC):

| Model | Updates |
| --- | --- |
| GFS (NOAA) | 00:00, 06:00, 12:00, 18:00 |
| ECMWF IFS HRES 9km | 00:00, 06:00, 12:00, 18:00 |
| HRRR (high-res US) | Every hour |

**Key endpoints:**

```
# General forecast (multi-model blend)
GET https://api.open-meteo.com/v1/forecast
  ?latitude=51.5074&longitude=-0.1278
  &daily=temperature_2m_max
  &temperature_unit=celsius
  &forecast_days=2
  &models=best_match

# ECMWF specifically (9km resolution)
GET https://api.open-meteo.com/v1/ecmwf
  ?latitude=51.5074&longitude=-0.1278
  &hourly=temperature_2m
  &forecast_days=2

# GFS specifically
GET https://api.open-meteo.com/v1/gfs
  ?latitude=51.5074&longitude=-0.1278
  &hourly=temperature_2m_max
  &forecast_days=2
```

**Python fetch example:**

```python
import requests

def get_max_temp_forecast(lat: float, lon: float, days: int = 2) -> dict:
    """Fetch daily max temperature from multiple models."""
    results = {}

    # Multi-model best blend
    r = requests.get(
        "https://api.open-meteo.com/v1/forecast",
        params={
            "latitude": lat, "longitude": lon,
            "daily": "temperature_2m_max",
            "forecast_days": days,
            "temperature_unit": "celsius",
            "timezone": "UTC"
        }
    )
    results["best_match"] = r.json()["daily"]["temperature_2m_max"]

    # ECMWF (hourly → compute daily max yourself)
    r2 = requests.get(
        "https://api.open-meteo.com/v1/ecmwf",
        params={
            "latitude": lat, "longitude": lon,
            "hourly": "temperature_2m",
            "forecast_days": days,
        }
    )
    results["ecmwf_hourly"] = r2.json()["hourly"]["temperature_2m"]

    return results
```

### 2.2 Improving Accuracy — Multi-Model Ensemble

Don't rely on a single model. Use model disagreement as a signal:

- **High agreement** (GFS, ECMWF, and HRRR all say 22°C ±0.5°) → high confidence trade
- **High disagreement** (spread > 2°C) → skip or reduce position size

```python
import numpy as np
from scipy import stats

def forecast_to_bucket_probs(
    temps: list[float],   # list of model predictions in °C
    buckets: list[float]  # bucket boundaries from market, e.g. [17, 18, 19, 20]
) -> dict:
    """
    Fit a normal distribution to model ensemble outputs,
    return probability per temperature bucket.
    """
    mu = np.mean(temps)
    sigma = np.std(temps) if len(temps) > 1 else 1.0  # fallback std

    probs = {}
    for i, low in enumerate(buckets[:-1]):
        high = buckets[i + 1]
        p = stats.norm.cdf(high, mu, sigma) - stats.norm.cdf(low, mu, sigma)
        probs[f"{low}–{high}°C"] = round(p, 4)

    return probs
```

### 2.3 Calibration — NOAA Station vs Model Grid

The market settles on a **specific NOAA station** (e.g., London Heathrow EGLL). The model grid point may disagree by 1–2°C due to urban heat islands, elevation, or coastal effects.

Fix: Pull **historical station actuals** and compute a **bias correction factor**:

```python
# Open-Meteo historical forecast archive (from 2021)
GET https://archive-api.open-meteo.com/v1/archive
  ?latitude=51.479&longitude=-0.449   # Heathrow coords
  &start_date=2025-01-01&end_date=2025-12-31
  &daily=temperature_2m_max

# Compare to NOAA ISD station data via:
# https://www.ncei.noaa.gov/access/services/data/v1
#   ?dataset=global-hourly&stations=037720099999  (Heathrow ICAO)
```

Compute `bias = mean(actual_station - model_forecast)` over 30+ days, then apply to each future forecast.

---

## Phase 3: Polymarket API Integration

### 3.1 API Architecture

Polymarket uses two separate APIs:

| API | Purpose | Auth |
| --- | --- | --- |
| **Gamma API** | Market discovery, metadata, prices | Public (no key) |
| **CLOB API** | Order book, live prices, order placement | Wallet-based (EIP-712) |
| **Data API** | Portfolio, trade history | Authenticated |

### 3.2 Finding Weather Markets (Gamma API)

```python
import requests

def get_weather_markets(keyword: str = "temperature") -> list:
    """Fetch active weather markets from Gamma API."""
    r = requests.get(
        "https://gamma-api.polymarket.com/markets",
        params={
            "tag_slug": "weather",
            "active": "true",
            "closed": "false",
            "limit": 100,
        }
    )
    markets = r.json()
    return [m for m in markets if keyword.lower() in m.get("question", "").lower()]

# Each market has: condition_id, question, outcomes[], outcomePrices[]
```

> Note: Gamma API prices may lag the live order book by a few seconds. For real-time prices, use the CLOB API.
> 

### 3.3 Reading the Live Order Book (CLOB API, Public)

```python
def get_orderbook_price(token_id: str) -> float:
    """Get current best YES price for a token."""
    r = requests.get(
        f"https://clob.polymarket.com/midpoint",
        params={"token_id": token_id}
    )
    return float(r.json().get("mid", 0))
```

Rate limit: **60 requests/minute** for REST. Use **WebSocket** for continuous price monitoring:

```python
import websocket, json

def on_message(ws, message):
    data = json.loads(message)
    print("Price update:", data)

ws = websocket.WebSocketApp(
    "wss://ws-subscriptions-clob.polymarket.com/ws/market",
    on_message=on_message
)
# Subscribe after connection:
# ws.send(json.dumps({"type": "subscribe", "channel": "live_activity", "market": "<condition_id>"}))
```

### 3.4 Wallet Setup & Authentication

```python
# Install: pip install py-clob-client
from py_clob_client.client import ClobClient
from py_clob_client.constants import POLYGON

# Initialize with your wallet private key
client = ClobClient(
    host="https://clob.polymarket.com",
    key=YOUR_PRIVATE_KEY,  # from MetaMask / hardware wallet
    chain_id=POLYGON
)

# Derive API credentials (L2 key, not your main wallet key)
api_creds = client.create_or_derive_api_creds()

# Required allowances before first trade (one-time):
# USDC (0x2791Bca...) → CTF Exchange (0x4bFb41d...)
# USDC (0x2791Bca...) → Neg Risk CTF Exchange (0xC5d563A...)
```

**Wallet setup steps:**

1. Install MetaMask or similar
2. Add Polygon network (chain ID 137)
3. Bridge USDC to Polygon (via polygon.technology/bridge or Coinbase)
4. Approve smart contract allowances (one-time, done via py-clob-client)

> ⚠️ Polymarket has no sandbox/testnet. All order testing uses real funds. Start with $20–$50 USDC.
> 

### 3.5 Placing Orders

```python
from py_clob_client.clob_types import MarketOrderArgs, OrderType
from py_clob_client.order_builder.constants import BUY

def place_market_order(client, token_id: str, amount: float, side: str):
    """
    Uses FOK (Fill-Or-Kill) market orders — fill immediately or cancel.
    amount: USDC for BUY, shares for SELL.
    """
    mkt = MarketOrderArgs(
        token_id=token_id,
        amount=amount,
        side=side,
        price=0,  # auto-calculate from order book
        order_type=OrderType.FOK,
    )
    signed = client.create_market_order(mkt)
    resp = client.post_order(signed, orderType=OrderType.FOK)
    return resp
```

Available order types: `FOK` (Fill Or Kill — default), `FAK` (Fill And Kill), `GTC` (Good Till Cancelled), `GTD` (Good Till Date), `IOC` (Immediate Or Cancel).

---

## Phase 4: Signal Generation & Edge Detection

### 4.1 The Core Loop

```python
import time
from datetime import datetime, timezone

# Model update windows (UTC) — poll shortly after these
MODEL_UPDATE_HOURS = [0, 6, 12, 18]

def should_poll_now() -> bool:
    now = datetime.now(timezone.utc)
    for h in MODEL_UPDATE_HOURS:
        # Poll within 15 minutes after model update
        if now.hour == h and now.minute < 15:
            return True
    return False

def find_edge(forecast_prob: float, market_price: float, min_edge: float = 0.08) -> str | None:
    """
    Returns trade direction if edge exceeds threshold.
    - forecast_prob: what your model says
    - market_price: what Polymarket is pricing
    - min_edge: minimum mispricing to trade (8% default)
    """
    if forecast_prob - market_price > min_edge:
        return "BUY_YES"   # Market underpricing YES
    if market_price - forecast_prob > min_edge:
        return "BUY_NO"    # Market overpricing YES (buy NO)
    return None
```

### 4.2 Position Sizing (Kelly Criterion)

Use fractional Kelly to limit drawdown:

```python
def kelly_fraction(p_win: float, odds: float, kelly_fraction: float = 0.25) -> float:
    """
    p_win: your estimated win probability
    odds: (1 - market_price) / market_price (decimal odds)
    kelly_fraction: use 0.25 (quarter-Kelly) for safety
    """
    b = odds
    q = 1 - p_win
    kelly = (b * p_win - q) / b
    return max(0, kelly * kelly_fraction)

# Example:
# Market prices YES at $0.18, your model says 32% probability
# odds = (1 - 0.18) / 0.18 = 4.56
# kelly = (4.56 * 0.32 - 0.68) / 4.56 = 0.17 → 25% of that = 4.2% of bankroll
```

### 4.3 Gopfan2-Style Micro-Bet Rules (Simplified)

- **Buy YES** only if market price < $0.15
- **Buy NO** only if market price > $0.45
- Max $1–$5 per position
- Repeat across many markets simultaneously
- Exit before resolution if price moves 0.15–0.25 towards your position (lock in profit)

---

## Phase 5: Full Automation Pipeline

```
Every 6h after model update:
  1. Fetch fresh forecast (Open-Meteo, all models)
  2. Compute bias-corrected temperature distribution
  3. Convert to bucket probabilities
  4. Fetch current Polymarket prices for matching markets
  5. Calculate edge per bucket
  6. Filter: edge > 8%, liquidity > $500 in order book
  7. Size position (Kelly)
   8. Submit market order (FOK) via CLOB API
  9. Log trade to database
  10. Monitor open positions via WebSocket
  11. Exit if price target hit (don't always hold to resolution)
```

**Recommended stack:**

- Python 3.12+, `py-clob-client`, `open-meteo` (or direct `requests`)
- `scipy` for probability distributions
- `sqlite3` or `PostgreSQL` for trade logging
- `APScheduler` or `cron` for 6h polling jobs
- Hosted on a VPS (low-latency matters less here than in equities HFT)

---

## Phase 6: Validation Before Live Trading

### Manual Validation (Week 1–2)

1. Pick 2–3 cities with active markets (London, New York, Tokyo)
2. Each day: manually pull forecast, compute bucket probs, record vs market price
3. Track your "paper trades" in a spreadsheet
4. Goal: validate your edge is real before automating

### Backtesting (Week 3–4)

- Open-Meteo's **Historical Forecast API** provides archived model runs from 2021 in the exact same format as the live API — purpose-built for backtesting without look-ahead bias
- Combine with historical Polymarket data (available via the Data API or community datasets on GitHub)

### Live Testing (Month 2)

- Start with $50 USDC
- Max $1–$2 per trade
- Run for 100+ trades to establish statistical significance

---

## Key Risks & Mitigations

| Risk | Mitigation |
| --- | --- |
| Model error (forecast wrong) | Multi-model ensemble, only trade 24–48h markets |
| Settlement station mismatch | Bias-correct to specific NOAA station |
| Thin liquidity | Only trade markets with $500+ on the order book |
| Sophisticated competition | Expect tighter edges over time; focus on niche cities |
| API rate limits (60 req/min) | Use WebSocket for prices, REST only for order placement |
| Regulatory change | Monitor Polymarket's official restrictions page |
| No testnet | Use micro-bets ($1–2) during development |

---

## Resources

| Resource | URL |
| --- | --- |
| Polymarket Weather Markets | https://polymarket.com/weather |
| Polymarket API Docs | https://docs.polymarket.com |
| py-clob-client (PyPI) | https://pypi.org/project/py-clob-client/ |
| Open-Meteo Docs | https://open-meteo.com/en/docs |
| Open-Meteo ECMWF API | https://open-meteo.com/en/docs/ecmwf-api |
| Open-Meteo GFS API | https://open-meteo.com/en/docs/gfs-api |
| Open-Meteo Historical | https://open-meteo.com/en/docs/historical-forecast-api |
| NOAA ISD Station Data | https://www.ncei.noaa.gov/access/services/data/v1 |
| Polymarket Geo Restrictions | https://polymarket.com/legal (check official source) |
| Community guide | https://laikalabs.ai/prediction-markets/trade-polymarket-weather-markets |

---

## Estimated Timeline

| Week | Activity |
| --- | --- |
| 1 | Study market structure, set up wallet (USDC on Polygon), read market Rules sections |
| 2 | Build forecast fetcher, manual paper trading for 2–3 cities |
| 3 | Bias correction calibration, build probability-to-bucket mapper |
| 4 | Backtest using Open-Meteo historical archive |
| 5–6 | Build full bot, live test with $50 USDC, 100+ micro-trades |
| 7+ | Scale position sizing, expand to more cities |

---

*Plan generated May 21, 2026. Regulatory status and API details should be re-verified before live trading.*