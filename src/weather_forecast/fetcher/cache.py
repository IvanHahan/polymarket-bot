"""Thread-safe in-memory TTL cache for fetcher API responses.

Used by :class:`weather_forecast.fetcher.open_meteo.OpenMeteoClient` and
:class:`weather_forecast.fetcher.noaa.NoaaClient` to short-circuit
redundant HTTP calls within a process. Replaces the previous on-disk
``data/forecasts/`` and ``data/historical/`` caches, which broke in
Docker when the container user (uid 1000) could not write to a bind
mount owned by the host user.

This is a plain manager class — no lifecycle, no start/stop, no
service registry entry. Construct one per process (typically inside
:func:`weather_forecast.jobs.scheduler.start_scheduler`) and pass it
to the client constructors. The cache is process-local and lost on
restart; that is fine for a 6h-TTL API-response cache.
"""

from __future__ import annotations

import threading
from datetime import UTC, datetime, timedelta
from typing import Any

CacheValue = dict[str, Any] | list[Any]


class ForecastCache:
    """Thread-safe in-memory TTL cache for Open-Meteo and NOAA responses.

    Each entry expires after ``ttl_hours`` from the moment it was
    inserted. Expired entries are evicted lazily on read.

    Attributes:
        ttl_hours: Time-to-live in hours applied to every entry.
    """

    def __init__(self, ttl_hours: float = 6.0) -> None:
        """Initialize an empty cache.

        Args:
            ttl_hours: Default time-to-live in hours for every entry
                inserted via :meth:`set`. Can be overridden per-call by
                passing a different value, but the constructor value is
                what most callers use.
        """
        if ttl_hours <= 0:
            raise ValueError(f"ttl_hours must be > 0, got {ttl_hours}")
        self.ttl_hours = ttl_hours
        self._store: dict[str, tuple[datetime, CacheValue]] = {}
        self._lock = threading.Lock()

    def get(self, key: str) -> CacheValue | None:
        """Return the cached value for ``key`` if it exists and is fresh.

        Expired entries are evicted on read. Returns ``None`` on miss
        or expiry.
        """
        with self._lock:
            entry = self._store.get(key)
            if entry is None:
                return None
            inserted_at, data = entry
            if datetime.now(UTC) - inserted_at >= timedelta(hours=self.ttl_hours):
                del self._store[key]
                return None
            return data

    def set(self, key: str, data: CacheValue) -> None:
        """Insert or replace a cache entry with the current timestamp."""
        with self._lock:
            self._store[key] = (datetime.now(UTC), data)

    def clear(self) -> int:
        """Remove all cache entries.

        Returns:
            Number of entries removed.
        """
        with self._lock:
            removed = len(self._store)
            self._store.clear()
            return removed

    def __len__(self) -> int:
        """Return the current number of (possibly expired) entries."""
        with self._lock:
            return len(self._store)

    def __contains__(self, key: str) -> bool:
        """Return ``True`` if ``key`` is in the cache and still fresh."""
        return self.get(key) is not None
