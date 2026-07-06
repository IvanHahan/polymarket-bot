"""City registry.

Owns the data models for cities (:class:`StationConfig`, :class:`CityConfig`,
:class:`CitiesConfig`) and the :func:`get_cities` loader that reads them
from ``config/cities.yaml``.

The city registry is the only shared configuration between
:mod:`weather_forecast.jobs.bias_recalculation` (the daily bias job) and
:mod:`weather_forecast.strategies.weather_strategy` (the trading
pipeline). Per the project rule ("only ``weather_forecast.config`` imports
sub-configs from elsewhere"), the registry cannot live in ``config.py``
without dragging a one-off type into the aggregator; it also cannot live
in either consumer module without breaking the other consumer. Hence
this dedicated module.

The single instance is created lazily on the first :func:`get_cities`
call and cached for the process lifetime.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

_PROJECT_ROOT = Path(__file__).resolve().parents[2]
_CITIES_YAML_PATH = _PROJECT_ROOT / "config" / "cities.yaml"


class StationConfig(BaseModel):
    """NOAA station metadata for a city.

    Attributes:
        icao: ICAO airport code of the station (e.g. ``"EGLL"``).
        name: Human-readable station name.
        id: NOAA station identifier used by the archive fetcher.
    """

    icao: str = Field(min_length=1)
    name: str = Field(min_length=1)
    id: str = Field(min_length=1)


class CityConfig(BaseModel):
    """Configuration for a single city.

    Attributes:
        name: Human-readable city name (used in logs and PnL rows).
        lat: Latitude in decimal degrees.
        lon: Longitude in decimal degrees.
        station: NOAA station metadata used for the bias-recalculation
            archive fetch and for live temperature cross-checks.
        active: When ``False`` the city is skipped by every strategy /
            job. Lets the operator disable a market without removing
            the city from the YAML.
    """

    name: str = Field(min_length=1)
    lat: float = Field(ge=-90.0, le=90.0)
    lon: float = Field(ge=-180.0, le=180.0)
    station: StationConfig
    active: bool


class CitiesConfig(BaseModel):
    """Container for all city configurations."""

    cities: dict[str, CityConfig]


def _load_cities_yaml(path: Path) -> dict[str, Any]:
    """Load the cities YAML file and return its raw contents.

    Args:
        path: Path to the cities YAML file.

    Returns:
        Parsed YAML content (empty dict if the file is empty).

    Raises:
        FileNotFoundError: If the file does not exist.
    """
    # Local import: pyyaml is a heavy dep; defer until needed.
    import yaml

    with open(path, encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


@lru_cache(maxsize=1)
def get_cities() -> dict[str, CityConfig]:
    """Return the cached city configurations.

    City configs are loaded from ``config/cities.yaml`` once and cached.

    Returns:
        Mapping of city_key -> CityConfig.

    Raises:
        FileNotFoundError: If ``config/cities.yaml`` does not exist.
        pydantic.ValidationError: If city data is invalid.
    """
    raw = _load_cities_yaml(_CITIES_YAML_PATH)
    cfg = CitiesConfig.model_validate(raw)
    return cfg.cities


__all__ = [
    "CitiesConfig",
    "CityConfig",
    "StationConfig",
    "get_cities",
]
