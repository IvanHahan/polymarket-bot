"""Parse Polymarket settlement metadata from Gamma event payloads."""

from __future__ import annotations

import re
import unicodedata
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

from weather_forecast.models.settlement import SettlementInfo

# Wunderground path: …/history/daily/gb/london/EGLC
_ICAO_FROM_PATH = re.compile(r"/([A-Z0-9]{4})(?:\?|$|/|\.)")
# NOAA WRH timeseries: …/timeseries?site=eglc
_ICAO_FROM_SITE_QUERY = re.compile(r"[?&]site=([A-Za-z0-9]{4})\b")
_STATION_NAME = re.compile(
    r"recorded(?:\s+by\s+NOAA)?\s+at\s+the\s+(.+?)\s+Station\s+in\s+degrees",
    re.IGNORECASE,
)
_CITY_FROM_TITLE = re.compile(
    r"(?:highest|lowest) temperature in (.+?) on ",
    re.IGNORECASE,
)


def fold_ascii(text: str) -> str:
    """Strip accents so ``São Paulo`` and ``Sao Paulo`` compare equal."""
    decomposed = unicodedata.normalize("NFD", text)
    return "".join(ch for ch in decomposed if unicodedata.category(ch) != "Mn")


def parse_resolution_source(url: str) -> str | None:
    """Extract the ICAO code from a settlement ``resolutionSource`` URL.

    Supports:

    * Wunderground history paths ending in ``/EGLC``
    * NOAA WRH timeseries URLs with ``?site=eglc`` (Polymarket's
      current default as of Aug 2026)

    Path-segment guesses are restricted to known settlement hosts so
    generic URLs like ``nyc.gov/site/...`` do not yield a fake ``SITE``
    ICAO.

    Args:
        url: Full resolution source URL from Gamma.

    Returns:
        Four-character ICAO code in uppercase, or ``None`` if not found.
    """
    if not url:
        return None
    decoded = unquote(url.strip().rstrip("."))
    site_match = _ICAO_FROM_SITE_QUERY.search(decoded)
    if site_match is not None:
        return site_match.group(1).upper()

    # Also accept ``site`` via urlparse for odd encodings.
    parsed = urlparse(decoded)
    site_vals = parse_qs(parsed.query).get("site") or []
    if site_vals and re.fullmatch(r"[A-Za-z0-9]{4}", site_vals[0]):
        return site_vals[0].upper()

    host = (parsed.netloc or "").lower()
    if not any(token in host for token in ("wunderground.", "weather.gov", "wunderground.com")):
        return None

    path_match = _ICAO_FROM_PATH.search(decoded.upper())
    if path_match is None:
        return None
    return path_match.group(1)


def parse_station_name(description: str) -> str | None:
    """Extract the settlement station name from an event description.

    Args:
        description: Gamma event or market description text.

    Returns:
        Station name string, or ``None`` if the pattern does not match.
    """
    if not description:
        return None
    match = _STATION_NAME.search(description)
    if match is None:
        return None
    return match.group(1).strip()


def parse_city_from_title(title: str) -> str | None:
    """Extract the city display name from a weather event title.

    Args:
        title: Event title such as ``"Highest temperature in London on July 9?"``.

    Returns:
        Title-cased city name, or ``None`` if not matched.
    """
    if not title:
        return None
    match = _CITY_FROM_TITLE.search(title)
    if match is None:
        return None
    raw = match.group(1).strip()
    folded = fold_ascii(raw).lower()
    # Polymarket titles alternate between "New York" and "NYC".
    if folded in {"new york", "nyc"}:
        return "New York"
    if folded == "hong kong":
        return "Hong Kong"
    if folded == "los angeles":
        return "Los Angeles"
    if folded == "mexico city":
        return "Mexico City"
    if folded in {"sao paulo", "são paulo"}:
        return "Sao Paulo"
    if folded == "buenos aires":
        return "Buenos Aires"
    return raw.title()


# Cities whose Gamma events omit ICAO URLs (e.g. Hong Kong Observatory).
# Values: (icao, station_name, synthetic resolution_source).
_CITY_SETTLEMENT_FALLBACKS: dict[str, tuple[str, str, str]] = {
    "hong kong": (
        "VHHH",
        "Hong Kong International Airport",
        "https://www.hko.gov.hk/",
    ),
    "tel aviv": (
        "LLBG",
        "Tel Aviv Ben Gurion",
        "https://www.weather.gov/wrh/timeseries?site=llbg",
    ),
    "karachi": (
        "OPKC",
        "Jinnah International Airport",
        "https://www.weather.gov/wrh/timeseries?site=opkc",
    ),
    "moscow": (
        "UUWW",
        "Vnukovo International Airport",
        "https://www.weather.gov/wrh/timeseries?site=uuww",
    ),
}


def _fallback_settlement(city: str | None) -> SettlementInfo | None:
    """Return a curated settlement when Gamma has no ICAO URL."""
    if not city:
        return None
    key = fold_ascii(city).lower().strip()
    entry = _CITY_SETTLEMENT_FALLBACKS.get(key)
    if entry is None:
        return None
    icao, station_name, resolution_source = entry
    return SettlementInfo(
        icao=icao,
        station_name=station_name,
        resolution_source=resolution_source,
    )


def extract_settlement(event: dict[str, Any]) -> SettlementInfo | None:
    """Build :class:`SettlementInfo` from a raw Gamma event dict.

    Prefers ``event.resolutionSource`` and ``event.description``; falls
    back to the first sub-market carrying those fields. When the
    description has no station phrase but the URL yields an ICAO that
    is in the local station seed map, the seed station name is used.

    For high-liquidity cities that settle via a non-NOAA source (Hong
    Kong Observatory) and ship no ``resolutionSource`` URL, a curated
    city-name fallback supplies the ICAO so discovery can still register
    them.

    Args:
        event: Raw event JSON from the Gamma ``/events`` endpoint.

    Returns:
        Parsed settlement metadata, or ``None`` when extraction fails.
    """
    resolution_source = str(event.get("resolutionSource") or "")
    description = str(event.get("description") or "")
    title = str(event.get("title") or "")

    if not resolution_source or not description:
        for market in event.get("markets") or []:
            if not isinstance(market, dict):
                continue
            if not resolution_source:
                resolution_source = str(market.get("resolutionSource") or "")
            if not description:
                description = str(market.get("description") or "")
            if resolution_source and description:
                break

    # Prefer the dedicated field; also scan description for a URL when
    # resolutionSource is blank (older Wunderground-only markets).
    icao = parse_resolution_source(resolution_source)
    if icao is None and description:
        for match in re.finditer(r"https?://[^\s)]+", description):
            icao = parse_resolution_source(match.group(0))
            if icao is not None:
                if not resolution_source:
                    resolution_source = match.group(0).rstrip(".")
                break

    station_name = parse_station_name(description)
    if station_name is None and icao is not None:
        from weather_forecast.fetcher.station_registry import lookup_icao

        mapped = lookup_icao(icao)
        if mapped is not None:
            station_name = mapped[0].name

    if icao is None or station_name is None or not resolution_source:
        return _fallback_settlement(parse_city_from_title(title))

    return SettlementInfo(
        icao=icao,
        station_name=station_name,
        resolution_source=resolution_source,
    )


# Display-name / slug aliases that must resolve to one registry key.
_CITY_KEY_ALIASES: dict[str, str] = {
    "nyc": "new_york",
    "new_york": "new_york",
    "new york": "new_york",
}


def city_key_from_name(name: str) -> str:
    """Normalise a display name to a registry key slug.

    Args:
        name: Human-readable city name.

    Returns:
        Lowercase slug with non-alphanumeric runs replaced by ``_``.
        Accents are folded first (``São Paulo`` → ``sao_paulo``).
        ``NYC`` / ``New York`` both map to ``new_york``.
    """
    folded = fold_ascii(name).lower().strip()
    if folded in _CITY_KEY_ALIASES:
        return _CITY_KEY_ALIASES[folded]
    slug = re.sub(r"[^a-z0-9]+", "_", folded).strip("_")
    return _CITY_KEY_ALIASES.get(slug, slug or name.lower())


__all__ = [
    "city_key_from_name",
    "extract_settlement",
    "fold_ascii",
    "parse_city_from_title",
    "parse_resolution_source",
    "parse_station_name",
]
