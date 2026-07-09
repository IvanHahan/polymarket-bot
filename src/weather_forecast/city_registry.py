"""City registry.

Owns the in-memory city catalogue used by both the trading pipeline
(:mod:`weather_forecast.strategies.weather_strategy`) and the daily bias
recalculation job (:mod:`weather_forecast.jobs.bias_recalculation`).

The registry is a separate service-like entity, not a sub-config of
:mod:`weather_forecast.config`. It is **injected** into the consumers'
``__init__`` rather than passed via their config dataclasses — the only
shared concept between the two consumers is the city list itself, and
the registry owns that.

Each consumer then adds its own tuning configuration on top
(``BiasRecalculationJobConfig.historical_days``,
``WeatherStrategyConfig``). Per the project rule "config is purely
configuration params" the registry is not re-exported from
``weather_forecast.config`` — callers depend on it directly.

The single instance is created lazily on the first :func:`get_city_registry`
call and cached for the process lifetime; tests should call
:func:`reset_city_registry` between cases that change the loaded data.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, Field
from pydantic_settings import BaseSettings, SettingsConfigDict

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping

_PROJECT_ROOT = Path(__file__).resolve().parents[2]
_DEFAULT_CITIES_YAML = _PROJECT_ROOT / "config" / "cities.yaml"


class StationRecord(BaseModel):
    """NOAA station metadata for a city.

    Attributes:
        icao: ICAO airport code of the station (e.g. ``"EGLL"``).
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
        station: NOAA station metadata. Required by the bias
            recalculation job (NOAA archive fetch) and by the backtest
            script (historical station actuals). The trading strategy
            does not read this field.
        active: When ``False`` the city is skipped by every consumer.
            Lets the operator disable a market without removing the
            city from the YAML.
    """

    name: str = Field(min_length=1)
    lat: float = Field(ge=-90.0, le=90.0)
    lon: float = Field(ge=-180.0, le=180.0)
    station: StationRecord
    active: bool


class CityRegistryConfig(BaseSettings):
    """Configuration for the city registry loader.

    The registry is typically a singleton; this config controls how the
    YAML file is loaded (file path, validation behaviour). All fields
    can be overridden via the ``CITY_REGISTRY__`` environment-variable
    prefix (e.g. ``CITY_REGISTRY__YAML_PATH=...``).

    Attributes:
        yaml_path: Absolute or project-relative path to ``cities.yaml``.
    """

    model_config = SettingsConfigDict(extra="ignore", env_prefix="CITY_REGISTRY__")

    yaml_path: Path = Field(default=_DEFAULT_CITIES_YAML)


class CityRegistry:
    """In-memory catalogue of trading cities.

    Owns the parsed :class:`CityRecord` map and exposes filtered views.
    Constructed once (typically by :func:`get_city_registry`) and shared
    by all consumers in the process.

    The registry holds **only** the city catalogue. It is intentionally
    not a config aggregator — see :mod:`weather_forecast.config` for
    that. Consumers receive the registry via constructor injection and
    pair it with their own tuning config.
    """

    def __init__(self, records: Mapping[str, CityRecord]) -> None:
        """Initialise the registry from a pre-validated record map.

        Args:
            records: Mapping of city_key -> CityRecord. The mapping is
                copied; later mutations to the input do not affect the
                registry.
        """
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

        Matching is case-insensitive on :attr:`CityRecord.name`.

        Args:
            name: Human-readable city name (e.g. ``"London"``).

        Returns:
            ``(city_key, record)`` when found, else ``None``.
        """
        name_lower = name.lower()
        for key, record in self._records.items():
            if record.name.lower() == name_lower:
                return key, record
        return None

    def __contains__(self, key: object) -> bool:
        return key in self._records

    def __len__(self) -> int:
        return len(self._records)

    def __iter__(self) -> Iterator[str]:
        return iter(self._records)


def _load_records(path: Path) -> dict[str, CityRecord]:
    """Load and validate ``cities.yaml``.

    Args:
        path: Path to the cities YAML file.

    Returns:
        Mapping of city_key -> CityRecord.

    Raises:
        FileNotFoundError: If ``path`` does not exist.
        pydantic.ValidationError: If any record is invalid.
    """
    # Local import: pyyaml is a heavy dep; defer until needed.
    import yaml

    with open(path, encoding="utf-8") as f:
        raw: dict[str, Any] = yaml.safe_load(f) or {}

    cities_raw = raw.get("cities") or {}
    return {key: CityRecord.model_validate(value) for key, value in cities_raw.items()}


def load_city_registry(config: CityRegistryConfig | None = None) -> CityRegistry:
    """Construct a fresh :class:`CityRegistry` from YAML.

    Args:
        config: Registry configuration. Defaults to
            :class:`CityRegistryConfig` with the project-relative
            ``config/cities.yaml`` path.

    Returns:
        A new :class:`CityRegistry` instance. The result is not cached
        — callers may construct as many registries as they like (e.g.
        tests using a temporary YAML).
    """
    cfg = config or CityRegistryConfig()
    records = _load_records(cfg.yaml_path)
    return CityRegistry(records)


@lru_cache(maxsize=1)
def _get_cached_registry() -> CityRegistry:
    """Return the process-wide cached registry.

    Wrapped in :func:`functools.lru_cache` so the YAML file is read at
    most once per process. Tests that need to swap the underlying
    records should call :func:`reset_city_registry` first.
    """
    return load_city_registry()


def get_city_registry() -> CityRegistry:
    """Return the process-wide city registry singleton.

    Returns:
        The cached :class:`CityRegistry`. The first call reads
        ``config/cities.yaml``; subsequent calls return the same
        instance.
    """
    return _get_cached_registry()


def reset_city_registry() -> None:
    """Drop the cached singleton (useful in tests).

    After calling this, the next :func:`get_city_registry` call will
    re-read the YAML file from disk.
    """
    _get_cached_registry.cache_clear()


__all__ = [
    "CityRecord",
    "CityRegistry",
    "CityRegistryConfig",
    "StationRecord",
    "get_city_registry",
    "load_city_registry",
    "reset_city_registry",
]
