# ADR-015: Gamma-sourced settlement registry and city discovery

- **Status:** Accepted
- **Date:** 2026-07-09
- **Supersedes:** ADR-014 § "YAML remains settlement registry"; T-065 note "automatic station lookup out of scope"
- **Related:** T-066..T-071; `CityDiscoveryJob`, `fetcher/settlement.py`, `fetcher/station_registry.py`, `db/cities` table

## Context

ADR-014 inverted the pipeline to market-first discovery with a settlement gate, but the gate read station mappings from manually curated `config/cities.yaml`. Investigation showed:

1. Polymarket Gamma exposes settlement truth in `description` and `resolutionSource` (Wunderground URLs ending in ICAO codes).
2. The YAML seed had London mapped to Heathrow (`EGLL`) while live Polymarket rules settle on London City Airport (`EGLC`).
3. Trading against the wrong station inflates edge estimates — worse than skipping the market.

The operator asked for automatic discovery: rank cities by liquidity, extract settlement from Gamma, compute bias, persist the active universe in the database.

## Decision

1. **Extract settlement from Gamma** — parse ICAO from `resolutionSource` and station name from `description`. Events without extractable settlement are discarded.
2. **Map ICAO → NOAA ISD** — curated seed in `fetcher/station_registry.py` with airport lat/lon for Open-Meteo. Unknown ICAO → skip + alert.
3. **Persist discovered cities in `cities` table** — `CityDiscoveryJob` (daily @ 03:00 UTC) replaces `BiasRecalculationJob`. Each run overwrites the active set (top N by liquidity).
4. **`CityRegistry` reads from DB** — YAML is one-time seed when the table is empty.
5. **Operator alerts** — `SETTLEMENT_UNAVAILABLE`, `STATION_UNMAPPED`, `STATION_CONFLICT`, `CITY_UNKNOWN` on the event bus with Telegram handlers.

## Consequences

- Settlement truth is auditable from Polymarket rules, not operator guesswork.
- New Polymarket cities with known ICAO in the seed map are discovered automatically.
- Cities whose ICAO is not in the seed map are skipped until the operator adds an entry (rare, explicit).
- Schema change: new `cities` table; existing DBs must re-bootstrap per project convention.

## Alternatives considered

**Keep YAML as runtime source.** Rejected — untrusted, stale, and caused London misconfiguration.

**Fully automatic NOAA catalog lookup.** Deferred — ICAO→ISD mapping is stable for airport stations; a seed map is simpler and testable.
