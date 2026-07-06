"""Unit tests for the in-memory ForecastCache manager."""

from __future__ import annotations

import threading
from datetime import UTC, datetime, timedelta
from unittest.mock import patch

import pytest

from weather_forecast.fetcher.cache import ForecastCache


class TestGetSet:
    """Tests for basic get/set behaviour."""

    def test_get_miss_returns_none(self) -> None:
        cache = ForecastCache()
        assert cache.get("missing") is None

    def test_set_then_get(self) -> None:
        cache = ForecastCache()
        cache.set("k", {"v": 1})
        assert cache.get("k") == {"v": 1}

    def test_set_overwrites(self) -> None:
        cache = ForecastCache()
        cache.set("k", {"v": 1})
        cache.set("k", {"v": 2})
        assert cache.get("k") == {"v": 2}

    def test_set_supports_list_values(self) -> None:
        cache = ForecastCache()
        cache.set("k", [{"a": 1}, {"b": 2}])
        assert cache.get("k") == [{"a": 1}, {"b": 2}]

    def test_contains(self) -> None:
        cache = ForecastCache()
        assert "k" not in cache
        cache.set("k", {"v": 1})
        assert "k" in cache


class TestClear:
    """Tests for the clear() method."""

    def test_clear_empty(self) -> None:
        cache = ForecastCache()
        assert cache.clear() == 0
        assert len(cache) == 0

    def test_clear_removes_all(self) -> None:
        cache = ForecastCache()
        cache.set("a", {"v": 1})
        cache.set("b", {"v": 2})
        assert len(cache) == 2
        removed = cache.clear()
        assert removed == 2
        assert len(cache) == 0
        assert cache.get("a") is None


class TestTTL:
    """Tests for time-to-live expiry."""

    def test_ttl_expiry(self) -> None:
        """A set+get past the TTL returns None."""
        cache = ForecastCache(ttl_hours=1.0)
        cache.set("k", {"v": 1})
        future = datetime.now(UTC) + timedelta(hours=2)
        with patch("weather_forecast.fetcher.cache.datetime") as mock_dt:
            mock_dt.now.return_value = future
            assert cache.get("k") is None

    def test_expired_entry_evicted_on_read(self) -> None:
        """Expired entries are removed from the store on read."""
        cache = ForecastCache(ttl_hours=1.0)
        cache.set("k", {"v": 1})
        future = datetime.now(UTC) + timedelta(hours=2)
        with patch("weather_forecast.fetcher.cache.datetime") as mock_dt:
            mock_dt.now.return_value = future
            cache.get("k")
        assert "k" not in cache._store  # noqa: SLF001 (introspection)

    def test_fresh_entry_kept(self) -> None:
        """An entry well within TTL is returned."""
        cache = ForecastCache(ttl_hours=6.0)
        cache.set("k", {"v": 1})
        assert cache.get("k") == {"v": 1}

    def test_invalid_ttl_rejected(self) -> None:
        with pytest.raises(ValueError, match="ttl_hours"):
            ForecastCache(ttl_hours=0)
        with pytest.raises(ValueError, match="ttl_hours"):
            ForecastCache(ttl_hours=-1.0)


class TestLen:
    """Tests for __len__."""

    def test_empty(self) -> None:
        assert len(ForecastCache()) == 0

    def test_after_set(self) -> None:
        cache = ForecastCache()
        cache.set("a", {"v": 1})
        cache.set("b", {"v": 2})
        assert len(cache) == 2


class TestThreadSafety:
    """Tests for concurrent access."""

    def test_concurrent_set_and_get(self) -> None:
        """Concurrent writers do not corrupt the cache."""
        cache = ForecastCache()
        errors: list[Exception] = []

        def writer(start: int) -> None:
            try:
                for i in range(200):
                    cache.set(f"k{start + i}", {"v": start + i})
            except Exception as e:  # noqa: BLE001
                errors.append(e)

        threads = [threading.Thread(target=writer, args=(i * 1000,)) for i in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        assert not errors
        # Every key that one writer wrote should be readable.
        assert cache.get("k0") == {"v": 0}
        assert cache.get("k1000") == {"v": 1000}
