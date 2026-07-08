"""Unit tests for :class:`weather_forecast.db.position_lock`.

The lock is a single-instance Redis lock (``SET NX EX`` + a
Lua compare-and-delete release). Tests use
:class:`fakeredis.aioredis.FakeRedis` (with the ``[lua]`` extra
installed) so the same script semantics run as on a real
Redis. A separate integration test against a real Redis is
gated on ``REDIS_TEST_URL``; this file covers the contract
in isolation.

What's exercised
----------------
- :func:`acquire` returns a :class:`PositionLock` on success
- :func:`try_acquire` returns ``None`` when the lock is held
- :func:`try_acquire` returns a lock handle when the lock is
  free, and the holder can release it
- :func:`acquire` blocks (with timeout) and raises
  :class:`LockError` if the lock is still held when the
  timeout fires
- :meth:`PositionLock.release` is idempotent
- The release script uses the token: a stale release does
  not delete a lock acquired by a different holder
- The context-manager protocol (``async with``) releases on
  exit
- A Redis error during acquire / release is logged and the
  function returns / swallows gracefully
"""

from __future__ import annotations

import asyncio
import os

os.environ["_WEATHER_BOT_SKIP_IMPORT_VALIDATION"] = "1"

import fakeredis.aioredis
import pytest

from weather_forecast.db import position_lock
from weather_forecast.db.position_lock import (
    DEFAULT_ACQUIRE_TIMEOUT_SECONDS,
    LOCK_TTL_SECONDS,
    LockError,
    PositionLock,
    acquire,
    try_acquire,
)


@pytest.fixture
async def fake_redis() -> fakeredis.aioredis.FakeRedis:
    """A fresh in-memory async Redis per test."""
    client = fakeredis.aioredis.FakeRedis(decode_responses=True)
    try:
        yield client
    finally:
        await client.aclose()


# ---------------------------------------------------------------------------
# Acquire / release happy path
# ---------------------------------------------------------------------------


class TestAcquireHappyPath:
    async def test_acquire_returns_lock_handle(
        self, fake_redis: fakeredis.aioredis.FakeRedis
    ) -> None:
        lock = await acquire(fake_redis, 13)
        try:
            assert isinstance(lock, PositionLock)
            assert lock.position_id == 13
            assert lock.released is False
            # The key is set in Redis
            assert (await fake_redis.exists(position_lock._key(13))) == 1
        finally:
            await lock.release()

    async def test_acquire_sets_ttl(self, fake_redis: fakeredis.aioredis.FakeRedis) -> None:
        lock = await acquire(fake_redis, 13)
        try:
            ttl = await fake_redis.ttl(position_lock._key(13))
            # ``ttl`` returns -1 for no expiry, -2 for no key. The
            # SET-with-EX semantics should leave a positive TTL
            # within a few seconds of the configured lock TTL.
            assert 0 < ttl <= LOCK_TTL_SECONDS
        finally:
            await lock.release()

    async def test_release_deletes_key(self, fake_redis: fakeredis.aioredis.FakeRedis) -> None:
        lock = await acquire(fake_redis, 13)
        await lock.release()
        assert (await fake_redis.exists(position_lock._key(13))) == 0
        assert lock.released is True

    async def test_release_is_idempotent(self, fake_redis: fakeredis.aioredis.FakeRedis) -> None:
        lock = await acquire(fake_redis, 13)
        await lock.release()
        # Second release: no-op, no exception.
        await lock.release()
        assert (await fake_redis.exists(position_lock._key(13))) == 0


# ---------------------------------------------------------------------------
# try_acquire
# ---------------------------------------------------------------------------


class TestTryAcquire:
    async def test_returns_lock_when_free(self, fake_redis: fakeredis.aioredis.FakeRedis) -> None:
        lock = await try_acquire(fake_redis, 13)
        assert lock is not None
        try:
            assert lock.position_id == 13
            assert (await fake_redis.exists(position_lock._key(13))) == 1
        finally:
            await lock.release()

    async def test_returns_none_when_held(self, fake_redis: fakeredis.aioredis.FakeRedis) -> None:
        first = await try_acquire(fake_redis, 13)
        try:
            second = await try_acquire(fake_redis, 13)
            assert second is None
        finally:
            await first.release()

    async def test_succeeds_after_release(self, fake_redis: fakeredis.aioredis.FakeRedis) -> None:
        first = await try_acquire(fake_redis, 13)
        await first.release()
        second = await try_acquire(fake_redis, 13)
        assert second is not None
        await second.release()


# ---------------------------------------------------------------------------
# Blocking acquire
# ---------------------------------------------------------------------------


class TestBlockingAcquire:
    async def test_acquire_waits_for_release(
        self, fake_redis: fakeredis.aioredis.FakeRedis
    ) -> None:
        # Holder releases after 50ms — acquire should pick it up.
        holder = await acquire(fake_redis, 13)

        async def release_after() -> None:
            await asyncio.sleep(0.05)
            await holder.release()

        asyncio.create_task(release_after())
        lock = await acquire(fake_redis, 13, timeout=1.0)
        try:
            assert lock is not None
        finally:
            await lock.release()

    async def test_acquire_raises_lock_timeout(
        self, fake_redis: fakeredis.aioredis.FakeRedis
    ) -> None:
        holder = await acquire(fake_redis, 13)
        try:
            with pytest.raises(LockError):
                await acquire(fake_redis, 13, timeout=0.05)
        finally:
            await holder.release()

    async def test_default_timeout_is_configured(self) -> None:
        assert DEFAULT_ACQUIRE_TIMEOUT_SECONDS == 5.0


# ---------------------------------------------------------------------------
# Token-mismatch release
# ---------------------------------------------------------------------------


class TestTokenMismatchRelease:
    async def test_release_does_not_delete_foreign_lock(
        self, fake_redis: fakeredis.aioredis.FakeRedis
    ) -> None:
        """A release whose token no longer matches must not delete the key.

        This is the classic distributed-lock footgun: my
        acquire's lock expired, someone else acquired the
        lock, then my code calls release. Without the
        compare-and-delete token, the new holder's lock is
        wiped.
        """
        lock = await acquire(fake_redis, 13)
        # Simulate the lock being re-acquired by someone else:
        # overwrite the key with a different value (the TTL
        # would be different in a real race; fakeredis doesn't
        # enforce TTL semantics on a plain SET, but the token
        # check is what matters here).
        await fake_redis.set(position_lock._key(13), "someone-elses-token")
        await lock.release()  # must not delete the key
        # The key still holds the new holder's token.
        assert (await fake_redis.get(position_lock._key(13))) == "someone-elses-token"
        # Cleanup
        await fake_redis.delete(position_lock._key(13))


# ---------------------------------------------------------------------------
# Context manager
# ---------------------------------------------------------------------------


class TestContextManager:
    async def test_async_with_releases_on_exit(
        self, fake_redis: fakeredis.aioredis.FakeRedis
    ) -> None:
        async with await acquire(fake_redis, 13):
            assert (await fake_redis.exists(position_lock._key(13))) == 1
        # Released after the with-block.
        assert (await fake_redis.exists(position_lock._key(13))) == 0

    async def test_async_with_releases_on_exception(
        self, fake_redis: fakeredis.aioredis.FakeRedis
    ) -> None:
        with pytest.raises(RuntimeError, match="boom"):
            async with await acquire(fake_redis, 13):
                raise RuntimeError("boom")
        # Released even though the body raised.
        assert (await fake_redis.exists(position_lock._key(13))) == 0


# ---------------------------------------------------------------------------
# Failure modes
# ---------------------------------------------------------------------------


class TestFailureModes:
    async def test_acquire_returns_false_on_redis_error(self) -> None:
        """A SET error is logged and the blocking acquire retries.

        With a permanently-broken client the blocking acquire
        will time out (and raise :class:`LockError`).
        """

        class BrokenRedis:
            async def set(self, *args: object, **kwargs: object) -> None:
                raise ConnectionError("redis down")

        with pytest.raises(LockError):
            await acquire(BrokenRedis(), 13, timeout=0.05)  # type: ignore[arg-type]

    async def test_try_acquire_returns_none_on_redis_error(self) -> None:
        class BrokenRedis:
            async def set(self, *args: object, **kwargs: object) -> None:
                raise ConnectionError("redis down")

        result = await try_acquire(BrokenRedis(), 13)  # type: ignore[arg-type]
        assert result is None

    async def test_release_swallows_redis_error(self) -> None:
        """A release that fails is logged at WARNING and the handle
        still marks itself as released. The next acquirer will
        see the missing key and proceed normally (or the TTL
        will reclaim it)."""

        class BrokenRedis:
            async def eval(self, *args: object, **kwargs: object) -> None:
                raise ConnectionError("redis down")

        # Bypass ``acquire`` (it would call SET) and construct
        # the handle directly with a token.
        handle = PositionLock(BrokenRedis(), 13, "test-token")  # type: ignore[arg-type]
        await handle.release()
        assert handle.released is True
