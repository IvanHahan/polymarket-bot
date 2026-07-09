"""EventBusService — owns the process-global event bus's lifecycle.

Wraps :func:`weather_forecast.events.set_bus` /
:meth:`~weather_forecast.events.EventBusProtocol.aclose` so the
Redis-backed event bus is installed and torn down by the
:class:`~weather_forecast.services.registry.ServiceRegistry`, the same
way every other long-lived resource in the process is — instead of
being installed by hand in ``main._build_services`` and closed by hand
in ``main.amain``'s ``finally`` block.

Registration order matters here, same as
:class:`~weather_forecast.services.redis_service.RedisService`:
``main._build_services`` registers this **second**, right after
``RedisService`` (so the bus has a live Redis client to hand to
:class:`~weather_forecast.redis_events.RedisEventBus`) and **before**
every other service (so ``get_bus()`` already returns the installed
bus by the time any other service's ``__init__`` calls
``add_listener``). Since ``ServiceRegistry.stop_all()`` runs in
*reverse* registration order, this stops second-to-last: after every
service that publishes to or subscribes from the bus has shut down,
but before ``RedisService`` closes the Redis connection those consumer
tasks (cancelled here) were reading from.

``start()`` is called directly (not deferred to ``start_all()``)
immediately after construction in ``_build_services``, for the same
reason as ``RedisService``: services constructed right after it need
``get_bus()`` to already return the installed bus. The later
``start_all()`` call is a safe no-op — it's already ``RUNNING`` by
then.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from weather_forecast.services.service import Service

if TYPE_CHECKING:
    from redis.asyncio import Redis


class EventBusService(Service):
    """Owns the process-global event bus's lifecycle.

    Not a loop-owner — overrides :meth:`start` / :meth:`stop` directly
    since there is no task of its own to run: installing the bus and
    cancelling its consumer tasks are both point-in-time actions, not
    a long-running body.
    """

    def __init__(self, redis: Redis) -> None:
        """Initialize the service.

        Args:
            redis: The shared Redis client (from ``RedisService``),
                passed to the :class:`~weather_forecast.redis_events.RedisEventBus`
                constructed on :meth:`start`.
        """
        super().__init__(service_id="event_bus", name="Event Bus")
        self._redis = redis
        self._installed = False

    async def _run(self) -> None:
        """Unused — EventBusService overrides start/stop directly (no task to own)."""
        raise NotImplementedError("EventBusService uses start/stop overrides")

    async def start(self) -> None:
        """Install the Redis-backed event bus as the process singleton.

        Idempotent: a no-op if already installed (covers both the
        eager call from ``_build_services`` and the later no-op pass
        from ``ServiceRegistry.start_all()``).
        """
        if self._installed:
            return
        from weather_forecast.events import set_bus
        from weather_forecast.redis_events import RedisEventBus

        self._mark_starting()
        set_bus(RedisEventBus(self._redis))
        self._installed = True
        self._mark_running()

    async def stop(self) -> None:
        """Cancel every consumer task on the installed bus. Idempotent."""
        if not self._installed:
            self._mark_stopped()
            return
        from weather_forecast.events import get_bus

        await get_bus().aclose()
        self._installed = False
        self._mark_stopped()


__all__ = ["EventBusService"]
