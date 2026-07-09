# ADR-014: Global opportunity discovery with settlement-gated city registry

- **Status:** Accepted
- **Date:** 2026-07-09
- **Supersedes:** none (refines the city-centric pipeline described in `design.md` §3.1 and `scope.md` § In Scope — "Configuration-driven city/market targeting")
- **Related:** T-062 (this ADR), T-063 (market-first pipeline), T-064 (global ranker), T-065 (lazy registry expansion); ADR-008 (service abstraction — unchanged); `config/cities.yaml`, `WeatherStrategy`

## Context

The trading pipeline today is **city-centric**:

1. Iterate over **active** cities from `config/cities.yaml`.
2. Fetch Open-Meteo forecasts for each city's lat/lon.
3. Fetch all Polymarket weather markets once from Gamma (`tag_slug=weather`).
4. Filter markets to the current city and evaluate edge independently.
5. Emit a trade signal for every market that clears `min_edge`.

This design is safe — each city carries settlement-critical metadata (coordinates + NOAA station for bias correction) — but it under-allocates capital:

- A large edge in an unconfigured city (e.g. Chicago on Polymarket, absent from `cities.yaml`) is never evaluated.
- Among configured cities, **every** qualifying market can emit a signal; there is no global ranking against `max_open_positions` or `position_budget`.
- Confidence is a per-market **gate** (skip `ensemble confidence == "low"`), not a **ranking** dimension.

The operator asked whether discovery could be city-agnostic: fetch all weather markets, score them globally, and trade only the most confident opportunities. That is desirable **provided settlement accuracy is preserved**.

### Forces and constraints

- Polymarket weather markets settle against **specific NOAA stations** (e.g. London → Heathrow `EGLL`), not city centroids. Bias correction compares model forecasts to that station's historical readings. Trading without a station mapping produces falsely confident edge estimates.
- Open-Meteo needs lat/lon per city; forecasts should be cached per `(city_key, target_date)`, not re-fetched per temperature bucket.
- CLOB midpoint lookups are rate-limited (60 req/min REST). Evaluating 100+ markets naïvely is expensive; batching and caching are required.
- `max_open_positions` (default 5) and `position_budget` (default $50) already cap exposure — a global ranker aligns capital with the best opportunities rather than first-come-first-served per city.
- One-city failure must not fail the pipeline (existing rule — preserved).

## Decision

Invert the discovery loop to **market-first, globally ranked, settlement-gated**:

```text
Gamma (all weather markets)
  → parse city + bucket from question
  → gate: city exists in CityRegistry with known NOAA settlement station
  → fetch/cache forecast per (city, target_date)
  → apply bias correction when bias factors exist
  → score each eligible market
  → rank globally
  → emit top-N signals (respect max_open_positions, position_budget)
```

### 1. Settlement-gated city registry (not city-whitelist trading)

`config/cities.yaml` remains the **settlement registry**, not a hard cap on discovery:

| Field | Role |
|---|---|
| `lat` / `lon` | Open-Meteo forecast location |
| `station.id` / `icao` | NOAA station used for bias correction **and** Polymarket settlement |
| `active` | Operator kill-switch (skip trading; registry entry may remain for bias job) |

**Gate rule:** a market is eligible for scoring only when its parsed city maps to a registry entry with a valid station. Markets for unknown cities are **skipped and logged** (Phase 4 adds operator alerting for lazy expansion).

`active: false` continues to mean "do not trade this city"; the bias recalculation job may still process it if the operator wants historical factors maintained (unchanged behaviour unless explicitly narrowed in T-063).

### 2. Global opportunity ranker

After scoring all eligible markets in a strategy run, sort by a composite **opportunity score** and emit signals for the top **N** candidates, where:

```text
N = min(
    count_of_scored_markets_with_edge,
    max_open_positions - current_open_positions,
    configured max_signals_per_run  # new knob, default = max_open_positions
)
```

**Proposed score** (initial formula — tunable via `config/default.yaml` in T-064):

```text
score = edge × kelly_fraction × confidence_weight × liquidity_weight

where:
  edge            = |forecast_prob - side_price|  (from detect_edge)
  kelly_fraction  = compute_kelly_fraction(...)   (already side-aware)
  confidence_weight = 1.0 if ensemble.confidence == "high" else 0.0
                      (low-confidence markets remain excluded, not merely penalised)
  liquidity_weight  = min(1.0, sqrt(market.liquidity / min_liquidity))
```

Markets that fail hard gates (`min_edge`, degenerate midpoint, missing bias when `require_bias: true`, etc.) receive no score and are not ranked.

**Tie-breaking:** higher edge → higher kelly → higher liquidity → lexicographic `condition_id` (deterministic tests).

### 3. Forecast cache within a run

`WeatherStrategy` caches `EnsembleForecast` objects keyed by `(city_key, target_date)` for the duration of a single `execute()` call. Multiple temperature buckets for the same city/date share one Open-Meteo fetch and one bias application.

### 4. Lazy registry expansion (Phase 4 — T-065)

When Gamma returns a market whose city parses successfully but is **absent** from the registry:

- Log at WARNING with city name and sample `condition_id`.
- Optionally emit a `UNKNOWN_CITY` event for Telegram (operator adds station mapping to `cities.yaml`).
- Do **not** trade until the operator (or a future automated geocode+station lookup) adds the entry.

Automatic geocoding without verified NOAA settlement station mapping is **explicitly deferred** — wrong station mapping is worse than skipping the market.

### 5. Phased delivery

| Phase | Task | Deliverable |
|---|---|---|
| 1 | T-062 | This ADR + `design.md` §8.10 entry |
| 2 | T-063 | Refactor `WeatherStrategy` to market-first loop + forecast cache |
| 3 | T-064 | `OpportunityRanker` + config knobs + top-N signal emission |
| 4 | T-065 | Unknown-city detection, logging, optional Telegram alert |

Each phase is independently mergeable; Phase 2 alone improves correctness (no duplicate forecast fetches) even before ranking lands.

## Alternatives considered

**1. Fully city-agnostic discovery with runtime geocoding only.**
Rejected. Geocoding gives lat/lon but not the NOAA **settlement** station Polymarket uses. Bias correction against the wrong station inflates confidence.

**2. Keep city-centric loop; add ranking only within each city.**
Rejected. Does not solve the "unconfigured city with huge edge" problem and still over-trades when one city has many qualifying buckets.

**3. Rank low-confidence markets with a penalty instead of excluding them.**
Rejected for v1. Model disagreement is the primary signal-quality filter today; penalising rather than excluding adds tuning surface without proven benefit. Revisit if backtests show missed opportunities.

**4. Single combined signal per city/event (best bucket only).**
Deferred. Polymarket lists multiple buckets per event; the ranker may naturally select one or more from the same city if they score highly. A per-event dedup rule can be added in T-064 if the operator prefers diversification.

**5. Remove `cities.yaml` entirely; parse everything from Gamma metadata.**
Rejected. Gamma question text does not reliably include NOAA station IDs; the registry is the auditable source of settlement truth.

## Consequences

**Positive:**
- Capital flows to the highest-confidence opportunities across all mapped cities, respecting existing `max_open_positions` and `position_budget`.
- Discovery widens automatically as the registry grows — no code change per new city.
- Forecast API usage drops when multiple buckets share a city/date (cache).
- Settlement accuracy preserved by hard-gating on station-mapped registry entries.

**Negative:**
- More CLOB midpoint calls per run until caching/batching is optimised (mitigated in T-063/T-064).
- Operator must maintain `cities.yaml` for new Polymarket cities (T-065 makes gaps visible).
- Backtest and paper-trade scripts may need updates to use the same ranking path (T-063/T-064 acceptance criteria).
- Cold-start cities lack bias factors until the daily bias job runs — consider `require_bias: false` default with a score penalty in a follow-up ADR if needed.

## Implementation notes

- Wire `GammaClient.set_known_cities()` from registry city names (improves `parse_question` accuracy vs the hardcoded `_KNOWN_CITIES` fallback in `models/market.py`).
- New config section (T-064), e.g. `weather_strategy.max_signals_per_run` and optional `weather_strategy.require_bias`.
- Unit tests: deterministic ranking order, gate behaviour for unknown cities, forecast cache hit/miss, top-N respects open-position cap (mock DB count).
