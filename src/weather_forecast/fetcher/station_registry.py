"""Curated ICAO → NOAA ISD mapping for Polymarket settlement stations."""

from __future__ import annotations

from dataclasses import dataclass

from weather_forecast.city_registry import StationRecord


@dataclass(frozen=True)
class _SeedStation:
    icao: str
    name: str
    noaa_id: str
    lat: float
    lon: float


# Verified against Gamma resolutionSource URLs (Jul 2026) and NOAA ISD probes.
_SEED_STATIONS: tuple[_SeedStation, ...] = (
    _SeedStation("EGLC", "London City Airport", "03776099999", 51.5048, 0.0495),
    _SeedStation("EGLL", "London Heathrow", "037720099999", 51.479, -0.449),
    _SeedStation("RJTT", "Tokyo Haneda Airport", "47671099999", 35.5494, 139.7798),
    _SeedStation("KJFK", "John F. Kennedy International", "74486094789", 40.6398, -73.7789),
    _SeedStation("LFPB", "Paris-Le Bourget Airport", "07157099999", 48.9694, 2.4414),
    _SeedStation("EDDM", "Munich Airport", "16054099999", 48.3538, 11.7861),
    _SeedStation("RKSI", "Incheon Intl Airport", "47108099999", 37.4602, 126.4407),
    _SeedStation("LTAC", "Esenboga Intl Airport", "17165099999", 40.1281, 32.9951),
    _SeedStation("ZSJN", "Jinan Yaoqiang International Airport", "54826099999", 36.8512, 117.216),
    _SeedStation("ZHCC", "Zhengzhou Xinzheng International Airport", "57083099999", 34.5197, 113.8408),
)

_BY_ICAO: dict[str, _SeedStation] = {s.icao: s for s in _SEED_STATIONS}


def lookup_icao(icao: str) -> tuple[StationRecord, float, float] | None:
    """Resolve an ICAO code to NOAA metadata and airport coordinates.

    Args:
        icao: Four-character ICAO code (case-insensitive).

    Returns:
        ``(station_record, lat, lon)`` when known, else ``None``.
    """
    seed = _BY_ICAO.get(icao.upper())
    if seed is None:
        return None
    record = StationRecord(icao=seed.icao, name=seed.name, id=seed.noaa_id)
    return record, seed.lat, seed.lon


def known_icaos() -> frozenset[str]:
    """Return the set of ICAO codes present in the seed registry."""
    return frozenset(_BY_ICAO.keys())


__all__ = ["known_icaos", "lookup_icao"]
