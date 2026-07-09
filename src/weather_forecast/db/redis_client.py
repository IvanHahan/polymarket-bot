"""Async Redis client singleton.

One :class:`redis.asyncio.Redis` instance is built and owned by
:class:`weather_forecast.services.redis_service.RedisService`, which
:func:`weather_forecast.main._build_services` constructs from
:attr:`Settings.redis_url` and registers with the
:class:`~weather_forecast.services.registry.ServiceRegistry` like any
other long-lived service; every other consumer (position monitor,
trading service, position resolver, operator service, the Redis-backed
event bus) shares that same instance via ``RedisService.client``. The
client uses ``decode_responses=True`` so callers get ``str`` instead of
``bytes`` from ``get`` / ``mget`` / etc., and ``retry_on_timeout=True``
so a brief network blip doesn't surface as an exception in the
fire-and-forget price-persist path.

``RedisService.stop()`` (driven by ``ServiceRegistry.stop_all()``)
closes the connection via :func:`close_redis` so a clean shutdown
doesn't leak connections.

This module owns only the singleton factory. The high-level Redis
primitives (locks, PnL cache) live in their own modules and take a
``Redis`` instance as a constructor argument.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from loguru import logger

if TYPE_CHECKING:
    import redis.asyncio as aioredis


# Client-side socket read timeout (seconds), shared by every command on
# this client — including the event bus's blocking ``XREADGROUP``. This
# is a hard per-socket-read deadline enforced by redis-py itself,
# independent of anything the server does. Any blocking command issued
# on this client (``XREADGROUP ... BLOCK=n``) MUST pass a block duration
# safely *below* this value, or the client raises a spurious
# ``redis.exceptions.TimeoutError`` the instant this deadline elapses,
# even though the server-side block hasn't expired and nothing is
# actually wrong — see ``weather_forecast.redis_events._BLOCK_MS``,
# which derives its value from this constant to keep the two in sync.
SOCKET_TIMEOUT_SECONDS = 2.0
SOCKET_CONNECT_TIMEOUT_SECONDS = 2.0


def build_redis(url: str) -> aioredis.Redis:
    """Construct the shared Redis client.

    Deliberately **synchronous** — ``redis.asyncio.Redis.from_url``
    does no I/O of its own; it just builds the client + connection
    pool object, and the actual TCP connection is opened lazily on the
    first command. That means :class:`~weather_forecast.services.redis_service.RedisService`
    can call this straight from ``__init__`` and hand out a working
    ``client`` to other constructors immediately, without needing an
    ``await`` (or an event loop) at construction time.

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
        socket_timeout=SOCKET_TIMEOUT_SECONDS,
        socket_connect_timeout=SOCKET_CONNECT_TIMEOUT_SECONDS,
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
