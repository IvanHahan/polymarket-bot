"""Unit tests for :class:`weather_forecast.services.pnl_cache.PnlCache`.

Uses :class:`fakeredis.aioredis.FakeRedis` for in-process
testing. The PnL cache is a best-effort fire-and-forget
primitive; the test suite pins the read / write / clear
contract and the silent-failure semantics.
"""

from __future__ import annotations

import os

os.environ["_WEATHER_BOT_SKIP_IMPORT_VALIDATION"] = "1"

import fakeredis.aioredis
import pytest

from weather_forecast.services.pnl_cache import DEFAULT_TTL_SECONDS, PnlCache


@pytest.fixture
async def fake_redis() -> fakeredis.aioredis.FakeRedis:
    client = fakeredis.aioredis.FakeRedis(decode_responses=True)
    try:
        yield client
    finally:
        await client.aclose()


# ---------------------------------------------------------------------------
# Write / read
# ---------------------------------------------------------------------------


class TestWriteRead:
    async def test_write_then_read_round_trip(
        self, fake_redis: fakeredis.aioredis.FakeRedis
    ) -> None:
        cache = PnlCache(fake_redis, ttl_seconds=60)
        await cache.write(27, 0.73)
        assert await cache.read(27) == pytest.approx(0.73)

    async def test_write_sets_ttl(self, fake_redis: fakeredis.aioredis.FakeRedis) -> None:
        cache = PnlCache(fake_redis, ttl_seconds=60)
        await cache.write(27, 0.5)
        # Check the TTL on the key the cache uses.
        ttl = await fake_redis.ttl("pnl:leg:27")
        assert 0 < ttl <= 60

    async def test_read_missing_returns_none(
        self, fake_redis: fakeredis.aioredis.FakeRedis
    ) -> None:
        cache = PnlCache(fake_redis, ttl_seconds=60)
        assert await cache.read(27) is None

    async def test_default_ttl_is_seven_days(self) -> None:
        assert DEFAULT_TTL_SECONDS == 7 * 24 * 60 * 60


# ---------------------------------------------------------------------------
# read_many
# ---------------------------------------------------------------------------


class TestReadMany:
    async def test_returns_sparse_dict(self, fake_redis: fakeredis.aioredis.FakeRedis) -> None:
        cache = PnlCache(fake_redis, ttl_seconds=60)
        await cache.write(27, 0.73)
        await cache.write(31, 0.61)
        result = await cache.read_many([27, 28, 29, 31])
        assert result == {27: pytest.approx(0.73), 31: pytest.approx(0.61)}
        # Missing keys are silently absent from the result.
        assert 28 not in result
        assert 29 not in result

    async def test_empty_input_returns_empty(
        self, fake_redis: fakeredis.aioredis.FakeRedis
    ) -> None:
        cache = PnlCache(fake_redis, ttl_seconds=60)
        assert await cache.read_many([]) == {}

    async def test_skips_corrupt_values(self, fake_redis: fakeredis.aioredis.FakeRedis) -> None:
        """A garbage value (e.g. someone wrote whitespace) doesn't crash the batch."""
        cache = PnlCache(fake_redis, ttl_seconds=60)
        await cache.write(27, 0.73)
        # Manually inject a non-numeric value for leg 28.
        await fake_redis.set("pnl:leg:28", "not-a-number")
        result = await cache.read_many([27, 28])
        # Leg 27 is included; leg 28 is silently skipped.
        assert 27 in result
        assert 28 not in result


# ---------------------------------------------------------------------------
# Clear
# ---------------------------------------------------------------------------


class TestClear:
    async def test_clear_deletes_key(self, fake_redis: fakeredis.aioredis.FakeRedis) -> None:
        cache = PnlCache(fake_redis, ttl_seconds=60)
        await cache.write(27, 0.73)
        await cache.clear(27)
        assert await cache.read(27) is None

    async def test_clear_missing_is_silent(self, fake_redis: fakeredis.aioredis.FakeRedis) -> None:
        cache = PnlCache(fake_redis, ttl_seconds=60)
        # No write first — clear is a no-op, no exception.
        await cache.clear(27)


# ---------------------------------------------------------------------------
# Failure modes — all best-effort
# ---------------------------------------------------------------------------


class TestFailureModes:
    async def test_write_swallows_error(self) -> None:
        class BrokenRedis:
            async def set(self, *args: object, **kwargs: object) -> None:
                raise ConnectionError("redis down")

        cache = PnlCache(BrokenRedis())  # type: ignore[arg-type]
        # Must not raise.
        await cache.write(27, 0.73)

    async def test_read_swallows_error(self) -> None:
        class BrokenRedis:
            async def get(self, *args: object, **kwargs: object) -> None:
                raise ConnectionError("redis down")

        cache = PnlCache(BrokenRedis())  # type: ignore[arg-type]
        assert await cache.read(27) is None

    async def test_read_many_swallows_error(self) -> None:
        class BrokenRedis:
            async def mget(self, *args: object, **kwargs: object) -> None:
                raise ConnectionError("redis down")

        cache = PnlCache(BrokenRedis())  # type: ignore[arg-type]
        assert await cache.read_many([27, 28]) == {}

    async def test_clear_swallows_error(self) -> None:
        class BrokenRedis:
            async def delete(self, *args: object, **kwargs: object) -> None:
                raise ConnectionError("redis down")

        cache = PnlCache(BrokenRedis())  # type: ignore[arg-type]
        # Must not raise.
        await cache.clear(27)
