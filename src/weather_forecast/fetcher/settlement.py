"""Parse Polymarket settlement metadata from Gamma event payloads."""

from __future__ import annotations

import re
import unicodedata
from typing import Any
from urllib.parse import unquote

from weather_forecast.models.settlement import SettlementInfo

_ICAO_FROM_URL = re.compile(r"/([A-Z0-9]{4})(?:\?|$|/)")
_STATION_NAME = re.compile(
    r"recorded at the (.+?) Station in degrees",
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
    """Extract the ICAO code from a Wunderground ``resolutionSource`` URL.

    Args:
        url: Full resolution source URL from Gamma.

    Returns:
        Four-character ICAO code in uppercase, or ``None`` if not found.
    """
    if not url:
        return None
    decoded = unquote(url)
    match = _ICAO_FROM_URL.search(decoded.upper())
    if match is None:
        return None
    return match.group(1)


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
    if raw.lower() == "new york":
        return "New York"
    return raw.title()


def extract_settlement(event: dict[str, Any]) -> SettlementInfo | None:
    """Build :class:`SettlementInfo` from a raw Gamma event dict.

    Prefers ``event.resolutionSource`` and ``event.description``; falls
    back to the first sub-market carrying those fields.

    Args:
        event: Raw event JSON from the Gamma ``/events`` endpoint.

    Returns:
        Parsed settlement metadata, or ``None`` when extraction fails.
    """
    resolution_source = str(event.get("resolutionSource") or "")
    description = str(event.get("description") or "")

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

    icao = parse_resolution_source(resolution_source)
    station_name = parse_station_name(description)
    if icao is None or station_name is None or not resolution_source:
        return None

    return SettlementInfo(
        icao=icao,
        station_name=station_name,
        resolution_source=resolution_source,
    )


def city_key_from_name(name: str) -> str:
    """Normalise a display name to a registry key slug.

    Args:
        name: Human-readable city name.

    Returns:
        Lowercase slug with non-alphanumeric runs replaced by ``_``.
        Accents are folded first (``São Paulo`` → ``sao_paulo``).
    """
    slug = re.sub(r"[^a-z0-9]+", "_", fold_ascii(name).lower()).strip("_")
    return slug or name.lower()


__all__ = [
    "city_key_from_name",
    "extract_settlement",
    "fold_ascii",
    "parse_city_from_title",
    "parse_resolution_source",
    "parse_station_name",
]
