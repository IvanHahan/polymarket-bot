"""City registry.

Owns the in-memory city catalogue used by both the trading pipeline
(:mod:`weather_forecast.strategies.weather_strategy`) and the daily
city discovery job (:mod:`weather_forecast.jobs.city_discovery`).

Active cities are loaded from the ``cities`` database table, populated
by :class:`~weather_forecast.jobs.city_discovery.CityDiscoveryJob`.
When the table is empty on first boot, :func:`main` runs discovery
before starting the scheduler.

The registry is injected into consumers' ``__init__`` rather than
passed via their config dataclasses.
"""

from __future__ import annotations

from functools import lru_cache
from typing import TYPE_CHECKING

from pydantic import BaseModel, Field

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping


class StationRecord(BaseModel):
    """NOAA station metadata for a city.

    Attributes:
        icao: ICAO airport code of the station (e.g. ``"EGLC"``).
        name: Human-readable station name.
        id: NOAA station identifier used by the archive fetcher.
    """

    icao: str = Field(min_length=1)
    name: str = Field(min_length=1)
    id: str = Field(min_length=1)


class CityRecord(BaseModel):
    """A single city in the registry.

    Attributes:
        name: Human-readable city name (used in logs and PnL rows).
        lat: Latitude in decimal degrees.
        lon: Longitude in decimal degrees.
        station: NOAA station metadata. Required by the city discovery
            job (NOAA archive fetch) and by the backtest script
            (historical station actuals).
        active: When ``False`` the city is skipped by every consumer.
    """

    name: str = Field(min_length=1)
    lat: float = Field(ge=-90.0, le=90.0)
    lon: float = Field(ge=-180.0, le=180.0)
    station: StationRecord
    active: bool


class CityRegistry:
    """In-memory catalogue of trading cities."""

    def __init__(self, records: Mapping[str, CityRecord]) -> None:
        """Initialise the registry from a pre-validated record map."""
        self._records: dict[str, CityRecord] = dict(records)

    def all(self) -> Mapping[str, CityRecord]:
        """Return all records (active and inactive)."""
        return self._records

    def active(self) -> Mapping[str, CityRecord]:
        """Return only records with ``active=True``."""
        return {k: v for k, v in self._records.items() if v.active}

    def get(self, key: str) -> CityRecord | None:
        """Return the record for ``key`` or ``None`` if unknown."""
        return self._records.get(key)

    def lookup_by_name(self, name: str) -> tuple[str, CityRecord] | None:
        """Resolve a display name to ``(city_key, CityRecord)``.

        Matching is case-insensitive and accent-insensitive so market
        parsers that emit ``São Paulo`` still hit a DB row named
        ``Sao Paulo``. ``NYC`` / ``Nyc`` / ``New York`` all resolve to
        the same registry row when present under either slug.
        """
        from weather_forecast.fetcher.settlement import city_key_from_name, fold_ascii

        name_folded = fold_ascii(name).lower()
        target_key = city_key_from_name(name)
        for key, record in self._records.items():
            if fold_ascii(record.name).lower() == name_folded:
                return key, record
            if city_key_from_name(record.name) == target_key:
                return key, record
            if city_key_from_name(key) == target_key:
                return key, record
        return None

    def replace(self, records: Mapping[str, CityRecord]) -> None:
        """Replace the in-memory catalogue (called after discovery runs)."""
        self._records = dict(records)

    def __contains__(self, key: object) -> bool:
        return key in self._records

    def __len__(self) -> int:
        return len(self._records)

    def __iter__(self) -> Iterator[str]:
        return iter(self._records)


def load_city_registry_from_db() -> CityRegistry:
    """Construct a :class:`CityRegistry` from active rows in ``cities``."""
    from weather_forecast.db.cities_crud import list_active_cities

    return CityRegistry(list_active_cities())


def load_city_registry(records: Mapping[str, CityRecord] | None = None) -> CityRegistry:
    """Construct a :class:`CityRegistry` from explicit records or the DB.

    Args:
        records: Optional in-memory catalogue (tests). When ``None``,
            loads active cities from the database.

    Returns:
        A new :class:`CityRegistry` instance.
    """
    if records is not None:
        return CityRegistry(records)
    return load_city_registry_from_db()


@lru_cache(maxsize=1)
def _get_cached_registry() -> CityRegistry:
    """Return the process-wide cached registry backed by the DB."""
    return load_city_registry_from_db()


def get_city_registry() -> CityRegistry:
    """Return the process-wide city registry singleton."""
    return _get_cached_registry()


def reset_city_registry() -> None:
    """Drop the cached singleton (useful in tests)."""
    _get_cached_registry.cache_clear()


def refresh_city_registry() -> CityRegistry:
    """Reload the registry from the DB and update the singleton cache."""
    reset_city_registry()
    return get_city_registry()


__all__ = [
    "CityRecord",
    "CityRegistry",
    "StationRecord",
    "get_city_registry",
    "load_city_registry",
    "load_city_registry_from_db",
    "refresh_city_registry",
    "reset_city_registry",
]
