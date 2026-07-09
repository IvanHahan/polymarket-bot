"""RedisService — owns the shared async Redis client's lifecycle.

Wraps :func:`weather_forecast.db.redis_client.build_redis` /
:func:`~weather_forecast.db.redis_client.close_redis` so the one shared
:class:`redis.asyncio.Redis` connection is opened and closed by the
:class:`~weather_forecast.services.registry.ServiceRegistry`, the same
way every other long-lived resource in the process is — instead of
being built by hand in ``main._build_services`` and closed by hand in
``main.amain``'s ``finally`` block.

Registration order matters more here than for most services:
:func:`weather_forecast.main._build_services` registers this **first**,
so it starts first and — since ``ServiceRegistry.stop_all()`` runs in
*reverse* registration order — closes **last**, after every other
service (locks, PnL cache, trading service, position monitor/resolver)
has had a chance to finish using the connection.

``start()`` is called directly (not deferred to ``start_all()``)
immediately after construction in ``_build_services``, because the
services built right after it (``TradingService``, ``PnlCache``,
``PositionResolverService``, ``RedisEventBus``) need a live
:attr:`client` *at construction time*, before the registry's own
``start_all()`` ever runs (that happens later, once ``amain`` is
entered). The later ``start_all()`` call is a safe no-op for this
service — it's already ``RUNNING`` by then, same as any other
already-started service the registry encounters.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from weather_forecast.services.service import Service

if TYPE_CHECKING:
    from redis.asyncio import Redis


class RedisService(Service):
    """Owns the shared :class:`redis.asyncio.Redis` client's lifecycle.

    Not a loop-owner — overrides :meth:`start` / :meth:`stop` directly
    (same shape as ``GlobalScheduler``'s thread-based pattern) since
    there is no long-running task to own, just "open the connection" /
    "close it".
    """

    def __init__(self, redis_url: str) -> None:
        """Initialize the service.

        Args:
            redis_url: A ``redis://`` or ``rediss://`` URL, passed to
                :func:`~weather_forecast.db.redis_client.build_redis`
                on :meth:`start`.
        """
        super().__init__(service_id="redis", name="Redis")
        self._redis_url = redis_url
        self._client: Redis | None = None

    @property
    def client(self) -> Redis:
        """The shared Redis client.

        Raises:
            RuntimeError: If accessed before :meth:`start` has run.
        """
        if self._client is None:
            raise RuntimeError("RedisService.client accessed before start()")
        return self._client

    async def _run(self) -> None:
        """Unused — RedisService overrides start/stop directly (no task to own)."""
        raise NotImplementedError("RedisService uses start/stop overrides")

    async def start(self) -> None:
        """Open the shared Redis connection.

        Idempotent: a no-op if the connection is already open (covers
        both the eager call from ``_build_services`` and the later
        no-op pass from ``ServiceRegistry.start_all()``).
        """
        if self._client is not None:
            return
        from weather_forecast.db.redis_client import build_redis

        self._mark_starting()
        self._client = await build_redis(self._redis_url)
        self._mark_running()

    async def stop(self) -> None:
        """Close the shared Redis connection. Idempotent."""
        if self._client is None:
            self._mark_stopped()
            return
        from weather_forecast.db.redis_client import close_redis

        client, self._client = self._client, None
        await close_redis(client)
        self._mark_stopped()


__all__ = ["RedisService"]
