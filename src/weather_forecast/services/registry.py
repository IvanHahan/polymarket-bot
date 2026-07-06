"""Service registry: tracks and orchestrates long-lived services.

The :class:`ServiceRegistry` is the supervisor for the
:class:`weather_forecast.services.service.Service` instances registered
with it. It is the process-level peer of ``GlobalScheduler``: the
scheduler manages scheduled (cron) work; the registry manages
unscheduled, long-lived services.

Responsibilities:
    - Hold a registration of services (id-keyed, ordered).
    - Start / stop them in batch via ``start_all`` / ``stop_all``.
    - Per-service ``start`` / ``stop`` / ``pause`` / ``resume``.
    - Surface state via ``get_status()`` for the operator status screen.

Non-responsibilities (intentional):
    - **No auto-restart on failure.** Docker's ``restart: unless-stopped``
      handles process-level recovery; the registry surfaces failures in
      ``get_status()`` and lets the operator decide.
    - **No dependency graph.** Services are started in registration
      order and stopped in reverse. If a service needs another to be
      up first, document it in ``main.py`` and order the registrations.
    - **No thread-safe locking.** ``main.py`` and signal handlers are
      the only writers; if that changes, add a ``threading.Lock``.

Async contract:
    All lifecycle methods (``start_all``, ``stop_all``, ``start``,
    ``stop``, ``pause``, ``resume``) are ``async`` because each
    service's ``start()`` / ``stop()`` is now ``async`` — the base
    class :class:`Service` owns an :class:`asyncio.Task` internally
    for asyncio-native backends, and ``start()`` schedules it.
    Services that override ``start()`` / ``stop()`` directly (e.g.
    thread-based workers) still expose ``async def`` for a uniform
    call shape.
"""

from __future__ import annotations

import logging

from weather_forecast.services.service import Service, ServiceSnapshot, ServiceStatus

logger = logging.getLogger(__name__)


class ServiceRegistry:
    """Registry that tracks and orchestrates :class:`Service` instances.

    Order semantics: ``start_all`` iterates in registration order;
    ``stop_all`` iterates in reverse. This gives the operator a stable
    way to express start/stop order without a dependency graph.

    Idempotency: ``start_all`` / ``stop_all`` are no-ops on services
    already in the target state. ``start_all`` skips ``PAUSED`` and
    ``RUNNING`` / ``STARTING`` services; ``stop_all`` skips ``STOPPED``
    and ``PAUSED`` services.

    Exceptions: if a service's ``start()`` raises, the registry logs
    the error, marks the service ``FAILED`` (preserving the message
    in ``last_error``), and continues with the next service. Same for
    ``stop()`` — the registry does not abort the batch on a single
    failure.
    """

    def __init__(self) -> None:
        self._services: dict[str, Service] = {}
        self._order: list[str] = []

    # ------------------------------------------------------------------
    # Registration
    # ------------------------------------------------------------------

    def register(self, service: Service) -> None:
        """Register a service with the registry.

        Args:
            service: The service to register.

        Raises:
            ValueError: If a service with the same id is already registered.
        """
        if service.service_id in self._services:
            raise ValueError(f"Service {service.service_id} already registered")
        self._services[service.service_id] = service
        self._order.append(service.service_id)
        logger.debug("Service %s registered", service.service_id)

    def unregister(self, service_id: str) -> None:
        """Remove a service from the registry.

        Does not stop the service. Caller's responsibility to stop first
        if the service is running.

        Args:
            service_id: The service id to unregister.
        """
        self._services.pop(service_id, None)
        if service_id in self._order:
            self._order.remove(service_id)

    def get(self, service_id: str) -> Service:
        """Return a registered service by id.

        Args:
            service_id: The service id.

        Returns:
            The registered :class:`Service`.

        Raises:
            KeyError: If the service is not registered.
        """
        if service_id not in self._services:
            raise KeyError(f"Service {service_id} not registered")
        return self._services[service_id]

    def has_running(self) -> bool:
        """Return ``True`` if at least one service is ``RUNNING`` or
        ``STARTING``. Used by callers (e.g. ``main.py``) that want to
        know whether the process has live work to supervise."""
        return any(
            s.status in (ServiceStatus.RUNNING, ServiceStatus.STARTING)
            for s in self._services.values()
        )

    def __contains__(self, service_id: str) -> bool:
        return service_id in self._services

    def __len__(self) -> int:
        return len(self._services)

    # ------------------------------------------------------------------
    # Batch lifecycle
    # ------------------------------------------------------------------

    async def start_all(self) -> None:
        """Start every registered service in registration order.

        Skips services that are already ``RUNNING`` / ``STARTING`` (no-op)
        and services that are ``PAUSED`` (operator action — only
        :meth:`resume` un-pauses). If a service's ``start()`` raises,
        the error is logged, the service is marked ``FAILED``, and the
        batch continues.

        Each service's ``start()`` returns once its task is scheduled
        (or, for non-asyncio services, once the backend is up). The
        caller does not need to gather the work — service tasks run
        in the background on the active event loop.
        """
        for sid in self._order:
            svc = self._services[sid]
            if svc.status in (ServiceStatus.RUNNING, ServiceStatus.STARTING):
                logger.debug("Service %s already running; skipping", sid)
                continue
            if svc.status == ServiceStatus.PAUSED:
                logger.info("Service %s is paused; skipping start", sid)
                continue
            logger.info("Starting service %s", sid)
            try:
                await svc.start()
            except Exception as exc:  # noqa: BLE001
                logger.exception("Service %s raised on start", sid)
                svc._mark_failed(str(exc))

    async def stop_all(self) -> None:
        """Stop every registered service in reverse registration order.

        Skips services that are already ``STOPPED`` or ``PAUSED`` (no-op).
        If a service's ``stop()`` raises, the error is logged and the
        batch continues (best-effort shutdown).

        Each service's ``stop()`` returns once the service is fully
        shut down (task cancelled and awaited for asyncio-native
        services, worker thread joined for thread-based services).
        """
        for sid in reversed(self._order):
            svc = self._services[sid]
            if svc.status in (ServiceStatus.STOPPED, ServiceStatus.PAUSED):
                continue
            logger.info("Stopping service %s", sid)
            try:
                await svc.stop()
            except Exception:  # noqa: BLE001
                logger.exception("Service %s raised on stop", sid)

    # ------------------------------------------------------------------
    # Per-service lifecycle
    # ------------------------------------------------------------------

    async def start(self, service_id: str) -> None:
        """Start a single registered service by id.

        No-op if the service is already ``RUNNING`` / ``STARTING``.
        ``PAUSED`` services are not started here — call :meth:`resume`.

        Args:
            service_id: The service id.

        Raises:
            KeyError: If the service is not registered.
        """
        svc = self.get(service_id)
        if svc.status in (ServiceStatus.RUNNING, ServiceStatus.STARTING):
            return
        if svc.status == ServiceStatus.PAUSED:
            logger.info("Service %s is paused; use resume() to start", service_id)
            return
        await svc.start()

    async def stop(self, service_id: str) -> None:
        """Stop a single registered service by id.

        No-op if the service is already ``STOPPED`` or ``PAUSED``.

        Args:
            service_id: The service id.

        Raises:
            KeyError: If the service is not registered.
        """
        svc = self.get(service_id)
        if svc.status in (ServiceStatus.STOPPED, ServiceStatus.PAUSED):
            return
        await svc.stop()

    async def pause(self, service_id: str) -> None:
        """Pause a single registered service by id.

        Delegates to :meth:`Service.pause`, which by default calls
        ``stop()`` and marks the service ``PAUSED``.

        Args:
            service_id: The service id.

        Raises:
            KeyError: If the service is not registered.
        """
        await self.get(service_id).pause()

    async def resume(self, service_id: str) -> None:
        """Resume a paused service by id.

        Delegates to :meth:`Service.resume`, which by default calls
        ``start()`` and clears the ``PAUSED`` state.

        Args:
            service_id: The service id.

        Raises:
            KeyError: If the service is not registered.
        """
        await self.get(service_id).resume()

    # ------------------------------------------------------------------
    # Observability
    # ------------------------------------------------------------------

    def get_status(self) -> list[ServiceSnapshot]:
        """Return a snapshot of every registered service's state.

        Order matches registration order. Used by the operator status
        screen and CLI tools.
        """
        return [self._services[sid].snapshot() for sid in self._order]


__all__ = ["ServiceRegistry"]
