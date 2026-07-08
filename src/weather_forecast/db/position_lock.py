"""Per-position distributed lock backed by Redis.

Why this module exists
----------------------
The :class:`~weather_forecast.services.trading_service.TradingService`
and the :class:`~weather_forecast.services.position_resolver.PositionResolverService`
both write to the same parent ``positions`` row and its
``position_legs`` children. On PostgreSQL the typical
sequence ``UPDATE position_legs`` → ``UPDATE positions`` can
form a deadlock cycle when two services race on the same
parent: each process holds ``RowExclusive`` on a leg row
and the FK trigger takes ``KeyShare`` on the parent, then
each blocks waiting for the other process's ``RowExclusive``
on the parent.

This module provides a per-position lock. The trading
service and the resolver acquire it blocking (with a small
timeout). The position monitor tries to acquire it
non-blocking and skips the persist if it can't (PnL is
best-effort; the next tick retries).

Acquisition strategies
----------------------
- :func:`acquire` — blocking with a small timeout. The
  trading service and resolver call this once at the start
  of their close / resolve flow and hold the lock for the
  entire flow. Whoever calls first runs to completion; the
  other waits.
- :func:`try_acquire` — non-blocking, returns ``None`` if
  the lock is already held. The position monitor calls
  this on every price tick: if trading or resolver is
  mid-update on the same position, the persist is skipped
  (the next tick retries with fresh data).

Implementation
--------------
Classic single-instance Redis lock (the project runs a
single Redis, not a Redlock cluster):

- Acquire: ``SET key <random-token> NX EX 30``. The ``NX``
  flag makes the ``SET`` a no-op if the key already exists;
  the ``EX`` makes the lock auto-expire after 30 s so a
  crashed process doesn't strand the lock forever.
- Release: a small Lua script that does ``GET`` →
  compare-token → ``DEL`` atomically. This prevents a
  process whose lock expired (and was re-acquired by
  someone else) from accidentally deleting the new holder's
  lock — the standard distributed-lock footgun.
"""

from __future__ import annotations

import asyncio
import secrets
import time
from typing import TYPE_CHECKING, Any

from loguru import logger

if TYPE_CHECKING:
    from redis.asyncio import Redis


# Default blocking-acquire timeout in seconds. The position
# monitor is best-effort and never blocks, so this only
# affects the trading service and the resolver. 5 s is long
# enough to ride out a slow ``UPDATE`` under load without
# making the operator wait; a lock held longer than that is
# a bug condition.
DEFAULT_ACQUIRE_TIMEOUT_SECONDS: float = 5.0

# Lock TTL in seconds. The trading service's close flow is
# fast (one CLOB order + a few UPDATEs); the resolver's
# resolve flow is also fast. 30 s is a safety net for a
# crashed process: the next acquirer can wait it out (it
# cannot pre-empt — the spec is "wait, don't steal").
LOCK_TTL_SECONDS: int = 30

# Poll interval for blocking acquire (seconds). 50 ms is
# fine-grained enough that a wait is barely noticeable,
# coarse enough to avoid hammering Redis with ``SET`` calls.
_POLL_INTERVAL_SECONDS: float = 0.05


# Lua script for atomic compare-and-delete release. Returns
# 1 if the key was deleted (token matched), 0 otherwise.
# Prevents the classic "I released someone else's lock
# because my TTL expired" footgun.
_RELEASE_LUA = """
if redis.call("GET", KEYS[1]) == ARGV[1] then
    return redis.call("DEL", KEYS[1])
else
    return 0
end
"""


class LockError(Exception):
    """Raised when :func:`acquire` cannot get the lock within its timeout."""


class PositionLock:
    """Handle to a held per-position lock. Release with :meth:`release`.

    Holds a unique random token that proves ownership of
    the lock; :meth:`release` uses the token to ensure it
    only deletes the lock it actually acquired. The class
    is also a context manager (``async with``).
    """

    __slots__ = ("_redis", "_id", "_token", "_released")

    def __init__(self, redis: Redis, position_id: int, token: str) -> None:
        self._redis = redis
        self._id = position_id
        self._token = token
        self._released = False

    @property
    def position_id(self) -> int:
        """The :class:`positions` row id this lock guards."""
        return self._id

    @property
    def released(self) -> bool:
        """Whether :meth:`release` has been called. Idempotent releases are no-ops."""
        return self._released

    async def release(self) -> None:
        """Delete the lock if and only if we still own it.

        Runs the compare-and-delete Lua script. Returns
        silently if the lock was already released or if
        Redis is down: the next acquirer will see the
        missing key and proceed normally. A WARNING is
        logged on a Redis error so the operator can
        correlate with downstream issues.
        """
        if self._released:
            return
        self._released = True
        try:
            await self._redis.eval(_RELEASE_LUA, 1, _key(self._id), self._token)
        except Exception:  # noqa: BLE001
            logger.warning(
                "PositionLock: release failed for position {}; TTL will reclaim the key",
                self._id,
            )

    async def __aenter__(self) -> PositionLock:
        return self

    async def __aexit__(self, *exc: Any) -> None:
        await self.release()


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


async def acquire(
    redis: Redis,
    position_id: int,
    timeout: float = DEFAULT_ACQUIRE_TIMEOUT_SECONDS,
) -> PositionLock:
    """Acquire the per-position lock, blocking up to *timeout* seconds.

    Used by the trading service and the resolver at the
    start of their close / resolve flow. The caller MUST
    eventually call :meth:`PositionLock.release` (typically
    in a ``finally`` block) so the next acquirer is
    unblocked. The lock is held across transactions and
    even across connections — only the holder's release or
    the lock's TTL can free it.

    Args:
        redis: The shared async Redis client.
        position_id: The ``positions.id`` to lock.
        timeout: Maximum seconds to wait. Default
            :data:`DEFAULT_ACQUIRE_TIMEOUT_SECONDS` (5 s).

    Returns:
        A :class:`PositionLock` handle on success.

    Raises:
        LockError: If the lock cannot be acquired within
            *timeout* seconds. This is a bug condition: the
            position monitor is best-effort and should never
            hold the lock long. The caller should log + give up.
    """
    deadline = time.monotonic() + timeout
    while True:
        token = _new_token()
        if await _try_set_lock(redis, position_id, token):
            logger.debug("PositionLock: acquired lock for position {}", position_id)
            return PositionLock(redis, position_id, token)
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise LockError(f"position {position_id} lock not acquired in {timeout}s")
        await asyncio.sleep(min(_POLL_INTERVAL_SECONDS, remaining))


async def try_acquire(redis: Redis, position_id: int) -> PositionLock | None:
    """Try to acquire the per-position lock without blocking.

    Used by the position monitor on every price tick. If
    the lock is already held by the trading service or the
    resolver, returns ``None`` and the caller skips the
    persist (PnL is best-effort; the next tick retries).

    Args:
        redis: The shared async Redis client.
        position_id: The ``positions.id`` to lock.

    Returns:
        A :class:`PositionLock` handle on success, or
        ``None`` if the lock was held by another service.
        The caller is responsible for releasing the
        handle in a ``finally`` block.
    """
    token = _new_token()
    if not await _try_set_lock(redis, position_id, token):
        logger.debug("PositionLock: lock for position {} is held; skipping", position_id)
        return None
    logger.debug("PositionLock: acquired (non-blocking) lock for position {}", position_id)
    return PositionLock(redis, position_id, token)


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


def _key(position_id: int) -> str:
    """The Redis key for a per-position lock."""
    return f"lock:position:{position_id}"


def _new_token() -> str:
    """Generate a random ownership token for a lock acquire.

    Uses :func:`secrets.token_hex` (16 bytes → 32 hex chars)
    so collisions are astronomically unlikely and the token
    is safe to compare in the release script.
    """
    return secrets.token_hex(16)


async def _try_set_lock(redis: Redis, position_id: int, token: str) -> bool:
    """``SET key token NX EX LOCK_TTL_SECONDS``. Returns True on success.

    The ``NX`` flag makes the ``SET`` a no-op if the key
    already exists; the ``EX`` attaches the TTL. Any Redis
    error is logged and returns False (the blocking
    acquirer treats False as "lock not acquired yet, retry";
    the non-blocking acquirer returns ``None``).
    """
    try:
        result = await redis.set(
            _key(position_id),
            token,
            nx=True,
            ex=LOCK_TTL_SECONDS,
        )
    except Exception:  # noqa: BLE001
        logger.exception("PositionLock: SET failed for position {}", position_id)
        return False
    return bool(result)


__all__ = [
    "DEFAULT_ACQUIRE_TIMEOUT_SECONDS",
    "LOCK_TTL_SECONDS",
    "LockError",
    "PositionLock",
    "acquire",
    "try_acquire",
]
