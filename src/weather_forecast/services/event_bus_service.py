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

The bus is installed eagerly in :meth:`__init__`, not :meth:`start` —
constructing a :class:`~weather_forecast.redis_events.RedisEventBus`
and calling :func:`~weather_forecast.events.set_bus` are both plain,
synchronous, non-blocking calls, so there's no need for the services
constructed right after this one in ``_build_services`` to wait for
``start_all()`` before ``get_bus()`` returns the installed instance.
``start()`` is therefore pure lifecycle bookkeeping — driven
exclusively by ``ServiceRegistry.start_all()`` / ``stop_all()``, never
called by hand in ``_build_services`` — except that it also
transparently reinstalls the bus if :meth:`stop` had previously torn
it down (the pause/resume path).
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from weather_forecast.services.service import Service, ServiceStatus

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
        """Initialize the service and install the bus.

        Args:
            redis: The shared Redis client (from ``RedisService``),
                passed to the :class:`~weather_forecast.redis_events.RedisEventBus`
                constructed here.
        """
        super().__init__(service_id="event_bus", name="Event Bus")
        self._redis = redis
        self._installed = False
        self._install()

    def _install(self) -> None:
        from weather_forecast.events import set_bus
        from weather_forecast.redis_events import RedisEventBus

        set_bus(RedisEventBus(self._redis))
        self._installed = True

    async def _run(self) -> None:
        """Unused — EventBusService overrides start/stop directly (no task to own)."""
        raise NotImplementedError("EventBusService uses start/stop overrides")

    async def start(self) -> None:
        """Mark the bus running, reinstalling it if previously stopped.

        Idempotent. The bus normally already exists (installed in
        ``__init__``); this only does real work on the pause/resume
        path, after :meth:`stop` has torn it down.
        """
        if self.status == ServiceStatus.RUNNING:
            return
        self._mark_starting()
        if not self._installed:
            self._install()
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
