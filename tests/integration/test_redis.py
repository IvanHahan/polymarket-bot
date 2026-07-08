"""Integration tests for the Redis-backed lock + PnL cache.

These tests are gated on ``REDIS_TEST_URL``: when the env var
is unset the tests are skipped. The unit suite covers the same
logic via :mod:`fakeredis`; this file is the live-Redis
sanity check (Lua script semantics, real ``SET NX EX`` TTL,
real ``MGET``, real ``EXPIRE``).

Run with a real Redis available:

    REDIS_TEST_URL=redis://localhost:6379/15 pytest tests/integration/test_redis.py

Why DB 15? It's the default "test" DB in many Redis test
suites; the test cleans its keys on teardown so it doesn't
collide with other test runs.
"""

from __future__ import annotations

import os

import pytest

# Skip the entire module when REDIS_TEST_URL is unset.
pytestmark = pytest.mark.skipif(
    not os.environ.get("REDIS_TEST_URL"),
    reason="REDIS_TEST_URL not set; live-Redis integration test skipped",
)


@pytest.fixture
async def redis_client():
    """A live async Redis client. Cleans all keys in DB 15 on teardown."""
    import redis.asyncio as aioredis

    url = os.environ["REDIS_TEST_URL"]
    client = aioredis.from_url(url, decode_responses=True)
    try:
        # Clean the test DB before we start.
        await client.flushdb()
        yield client
    finally:
        await client.flushdb()
        await client.aclose()


@pytest.mark.integration
async def test_acquire_and_release_against_real_redis(redis_client: object) -> None:
    """``SET NX EX`` + Lua release works on a real Redis."""
    from weather_forecast.db import position_lock

    lock = await position_lock.acquire(redis_client, 13)  # type: ignore[arg-type]
    try:
        # The key exists with a positive TTL.
        ttl = await redis_client.ttl(position_lock._key(13))  # type: ignore[attr-defined]
        assert 0 < ttl <= position_lock.LOCK_TTL_SECONDS

        # A second acquire returns None (lock held).
        second = await position_lock.try_acquire(redis_client, 13)  # type: ignore[arg-type]
        assert second is None
    finally:
        await lock.release()

    # After release, the key is gone and a new acquire succeeds.
    assert (await redis_client.exists(position_lock._key(13))) == 0  # type: ignore[attr-defined]
    new = await position_lock.try_acquire(redis_client, 13)  # type: ignore[arg-type]
    assert new is not None
    await new.release()


@pytest.mark.integration
async def test_lua_release_token_mismatch(redis_client: object) -> None:
    """The release Lua script atomically checks the token.

    A real race: process A acquires the lock, the lock
    expires (or is overwritten by some test artifact), then
    process B re-acquires. Process A's release must NOT
    delete B's lock. The Lua ``GET + compare + DEL`` pattern
    is the standard distributed-lock fix; this test pins
    the behaviour against a real Redis.
    """
    from weather_forecast.db import position_lock

    lock_a = await position_lock.acquire(redis_client, 99)  # type: ignore[arg-type]
    # Simulate process B re-acquiring the same key (overwrite with a
    # different token + reset the TTL). In production this would
    # happen after lock A's 30s TTL elapses.
    await redis_client.set(  # type: ignore[attr-defined]
        position_lock._key(99), "process-B-token", ex=position_lock.LOCK_TTL_SECONDS
    )
    # Process A's release must not delete process B's lock.
    await lock_a.release()
    assert (await redis_client.get(position_lock._key(99))) == "process-B-token"  # type: ignore[attr-defined]
    # Cleanup
    await redis_client.delete(position_lock._key(99))  # type: ignore[attr-defined]


@pytest.mark.integration
async def test_pnl_cache_mget_against_real_redis(redis_client: object) -> None:
    """``PnlCache`` round-trips through a real ``MGET``."""
    from weather_forecast.services.pnl_cache import PnlCache

    cache = PnlCache(redis_client, ttl_seconds=60)  # type: ignore[arg-type]
    await cache.write(27, 0.73)
    await cache.write(31, 0.61)

    # Single reads work.
    assert (await cache.read(27)) == pytest.approx(0.73)
    assert (await cache.read(31)) == pytest.approx(0.61)
    assert (await cache.read(99)) is None

    # Bulk read returns a sparse dict.
    result = await cache.read_many([27, 28, 29, 31])
    assert result == {27: pytest.approx(0.73), 31: pytest.approx(0.61)}

    # TTL is set on the keys.
    ttl_27 = await redis_client.ttl("pnl:leg:27")  # type: ignore[attr-defined]
    assert 0 < ttl_27 <= 60

    # Clear deletes the key.
    await cache.clear(27)
    assert (await cache.read(27)) is None
