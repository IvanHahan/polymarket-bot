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


# Verified against Gamma resolutionSource URLs / Wunderground ICAOs and
# NOAA ISD history (isd-history.csv) + live global-hourly CSV probes.
_SEED_STATIONS: tuple[_SeedStation, ...] = (
    # Existing seeds (kept as previously verified in production).
    _SeedStation("EGLC", "London City Airport", "03776099999", 51.5048, 0.0495),
    _SeedStation("EGLL", "London Heathrow", "037720099999", 51.479, -0.449),
    _SeedStation("RJTT", "Tokyo Haneda Airport", "47671099999", 35.5494, 139.7798),
    _SeedStation("KJFK", "John F. Kennedy International", "74486094789", 40.6398, -73.7789),
    _SeedStation("LFPB", "Paris-Le Bourget Airport", "07157099999", 48.9694, 2.4414),
    _SeedStation("EDDM", "Munich Airport", "16054099999", 48.3538, 11.7861),
    _SeedStation("RKSI", "Incheon Intl Airport", "47108099999", 37.4602, 126.4407),
    _SeedStation("LTAC", "Esenboga Intl Airport", "17165099999", 40.1281, 32.9951),
    _SeedStation("ZSJN", "Jinan Yaoqiang International Airport", "54826099999", 36.8512, 117.216),
    _SeedStation("ZHCC", "Zhengzhou Xinzheng Intl Airport", "57083099999", 34.5197, 113.8408),
    # Expanded from live Gamma unmapped cities (Aug 2026).
    _SeedStation("LIMC", "Milan Malpensa Airport", "16066099999", 45.631, 8.728),
    _SeedStation("EPWA", "Warsaw Chopin Airport", "12375099999", 52.166, 20.967),
    _SeedStation("OEJN", "Jeddah King Abdulaziz Intl", "41024099999", 21.68, 39.157),
    _SeedStation("EHAM", "Amsterdam Schiphol", "06240099999", 52.309, 4.764),
    _SeedStation("SBGR", "Sao Paulo Guarulhos", "83075099999", -23.432, -46.47),
    _SeedStation("CYYZ", "Toronto Pearson Intl", "71624099999", 43.677, -79.631),
    _SeedStation("LEMD", "Madrid Barajas", "08221099999", 40.494, -3.567),
    _SeedStation("SAEZ", "Buenos Aires Ezeiza", "87576099999", -34.822, -58.536),
    _SeedStation("FACT", "Cape Town Intl", "68816099999", -33.965, 18.602),
    _SeedStation("KATL", "Atlanta Hartsfield-Jackson", "72219013874", 33.63, -84.442),
    _SeedStation("KLGA", "New York LaGuardia", "72503014732", 40.779, -73.88),
    _SeedStation("EFHK", "Helsinki Vantaa", "02974099999", 60.317, 24.963),
    _SeedStation("ZHHH", "Wuhan Tianhe Intl", "57494099999", 30.784, 114.208),
    _SeedStation("WSSS", "Singapore Changi", "48698099999", 1.35, 103.994),
    _SeedStation("ZUUU", "Chengdu Shuangliu Intl", "56294099999", 30.579, 103.947),
    _SeedStation("ZGSZ", "Shenzhen Baoan Intl", "59493099999", 22.639, 113.811),
    _SeedStation("RPLL", "Manila Ninoy Aquino Intl", "98429099999", 14.509, 121.02),
    _SeedStation("ZSPD", "Shanghai Pudong Intl", "58321199999", 31.143, 121.805),
    _SeedStation("KDAL", "Dallas Love Field", "72258013960", 32.838, -96.836),
    _SeedStation("WMKK", "Kuala Lumpur Intl", "48650099999", 2.746, 101.71),
    _SeedStation("KSEA", "Seattle-Tacoma Intl", "72793024233", 47.445, -122.314),
    _SeedStation("MMMX", "Mexico City Benito Juarez Intl", "76679399999", 19.436, -99.072),
    # High-liquidity US books (Aug 2026 Gamma) previously skipped as unmapped.
    _SeedStation("KORD", "Chicago O'Hare Intl", "72530094846", 41.9742, -87.9073),
    _SeedStation("KLAX", "Los Angeles Intl", "72295023174", 33.9425, -118.4081),
    _SeedStation("KSFO", "San Francisco Intl", "72494023234", 37.6213, -122.379),
    _SeedStation("KBKF", "Buckley Space Force Base", "72469523036", 39.717, -104.750),
    _SeedStation("KHOU", "Houston Hobby", "72244012918", 29.6454, -95.2789),
    _SeedStation("KAUS", "Austin-Bergstrom Intl", "72254013904", 30.183, -97.680),
    # Non-NOAA / previously unmapped settlement cities (Sep 2026 Gamma).
    _SeedStation("VHHH", "Hong Kong International Airport", "45007099999", 22.3089, 113.9144),
    _SeedStation("LLBG", "Tel Aviv Ben Gurion", "40180099999", 32.0114, 34.8867),
    _SeedStation("RCTP", "Taipei Taoyuan Intl", "46697099999", 25.0777, 121.233),
    _SeedStation("ZBAA", "Beijing Capital Intl", "54511099999", 40.08, 116.585),
    _SeedStation("ZUCK", "Chongqing Jiangbei Intl", "57516099999", 29.7192, 106.6417),
    _SeedStation("VILK", "Lucknow Chaudhary Charan Singh", "42369099999", 26.7606, 80.8893),
    # Liquid books skipped as unmapped (Oct 2026 Gamma).
    _SeedStation("KMIA", "Miami Intl Airport", "72202012839", 25.7959, -80.2870),
    _SeedStation("ZGGG", "Guangzhou Baiyun International Airport", "59287099999", 23.3924, 113.2988),
    _SeedStation("NZWN", "Wellington Intl Airport", "93436000488", -41.3272, 174.8053),
    # Polymarket Taipei settles on Songshan (RCSS), not Taoyuan (RCTP).
    _SeedStation("RCSS", "Taipei Songshan Airport", "46696099999", 25.0694, 121.5519),
    _SeedStation("ZSQD", "Qingdao Intl", "54857099999", 36.266, 120.374),
    _SeedStation("RKPK", "Busan Gimhae Intl", "47153099999", 35.180, 128.938),
    _SeedStation("OPKC", "Karachi Jinnah Intl", "41780099999", 24.907, 67.161),
    _SeedStation("UUWW", "Moscow Vnukovo Intl", "27518599999", 55.592, 37.261),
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
