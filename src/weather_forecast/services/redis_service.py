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

The client itself is built eagerly in :meth:`__init__`, not
:meth:`start` — :func:`build_redis` is synchronous (``Redis.from_url``
does no I/O; the connection opens lazily on the first real command),
so there's no need for the services constructed right after this one
in ``_build_services`` (``TradingService``, ``PnlCache``,
``PositionResolverService``, ``EventBusService``) to wait for
``start_all()`` before they can read :attr:`client`. ``start()`` is
therefore pure lifecycle bookkeeping — driven exclusively by
``ServiceRegistry.start_all()`` / ``stop_all()``, never called by hand
in ``_build_services`` — except that it also transparently rebuilds
the client if :meth:`stop` had previously closed it (the
pause/resume path).
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from weather_forecast.services.service import Service, ServiceStatus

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
        """Initialize the service and build the client.

        Args:
            redis_url: A ``redis://`` or ``rediss://`` URL, passed to
                :func:`~weather_forecast.db.redis_client.build_redis`.
        """
        super().__init__(service_id="redis", name="Redis")
        self._redis_url = redis_url
        from weather_forecast.db.redis_client import build_redis

        self._client: Redis | None = build_redis(redis_url)

    @property
    def client(self) -> Redis:
        """The shared Redis client.

        Raises:
            RuntimeError: If accessed after :meth:`stop` has closed
                the connection and before a subsequent :meth:`start`
                has rebuilt it.
        """
        if self._client is None:
            raise RuntimeError("RedisService.client accessed while stopped")
        return self._client

    async def _run(self) -> None:
        """Unused — RedisService overrides start/stop directly (no task to own)."""
        raise NotImplementedError("RedisService uses start/stop overrides")

    async def start(self) -> None:
        """Mark the connection running, rebuilding it if previously stopped.

        Idempotent. The client normally already exists (built in
        ``__init__``); this only does real work on the pause/resume
        path, after :meth:`stop` has closed it.
        """
        if self.status == ServiceStatus.RUNNING:
            return
        self._mark_starting()
        if self._client is None:
            from weather_forecast.db.redis_client import build_redis

            self._client = build_redis(self._redis_url)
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
