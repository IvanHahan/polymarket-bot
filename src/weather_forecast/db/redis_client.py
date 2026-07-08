"""Async Redis client singleton.

One :class:`redis.asyncio.Redis` instance is built in
:func:`weather_forecast.main._build_services` from
:attr:`Settings.redis_url` and shared with every consumer
(position monitor, trading service, position resolver,
operator service). The client uses ``decode_responses=True``
so callers get ``str`` instead of ``bytes`` from ``get`` /
``mget`` / etc., and ``retry_on_timeout=True`` so a brief
network blip doesn't surface as an exception in the fire-and-
forget price-persist path.

The client is closed in :func:`amain`'s ``finally`` block via
:func:`close_redis` (or directly with ``await redis.aclose()``)
so a clean shutdown doesn't leak connections.

This module owns only the singleton factory. The high-level
Redis primitives (locks, PnL cache) live in their own modules
and take a ``Redis`` instance as a constructor argument.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from loguru import logger

if TYPE_CHECKING:
    import redis.asyncio as aioredis


async def build_redis(url: str) -> aioredis.Redis:
    """Construct the shared async Redis client.

    Args:
        url: A ``redis://`` or ``rediss://`` URL (e.g.
            ``redis://redis:6379/0``). The database index in
            the path selects the logical DB; the rest of the
            connection options are Redis-library defaults.

    Returns:
        A configured :class:`redis.asyncio.Redis` client
        with ``decode_responses=True`` and
        ``retry_on_timeout=True``.
    """
    import redis.asyncio as aioredis

    logger.info("Redis: connecting to {}", _redact(url))
    return aioredis.from_url(
        url,
        decode_responses=True,
        retry_on_timeout=True,
        socket_timeout=2.0,
        socket_connect_timeout=2.0,
    )


async def close_redis(client: aioredis.Redis) -> None:
    """Close the shared Redis client. Safe to call on ``None``.

    Called from :func:`amain`'s ``finally`` block so the
    asyncio loop doesn't hold a dangling connection after
    the bot shuts down.
    """
    if client is None:
        return
    try:
        await client.aclose()
    except Exception:  # noqa: BLE001
        logger.exception("Redis: error during close")


def _redact(url: str) -> str:
    """Strip the password (if any) from a Redis URL for safe logging.

    ``redis://:secret@host:6379/0`` → ``redis://***@host:6379/0``.
    The pattern matches an optional user, an optional ``:password``,
    and the ``@host`` that follows. We don't try to handle every
    possible URL shape; the common ``:password@host`` case is
    sufficient to keep secrets out of the log.
    """
    import re

    return re.sub(r"(://[^:@/]+):[^@]+@", r"\1:***@", url)


__all__ = ["build_redis", "close_redis"]
