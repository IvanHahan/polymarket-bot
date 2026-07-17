"""Service abstraction for long-lived processes owned by the bot.

A ``Service`` is a long-lived, in-process entity that the bot starts at
process boot and stops at shutdown. It is the sibling of
:class:`weather_forecast.jobs.job.Job`: ``Job`` is for scheduled
(cron) work that fires periodically; ``Service`` is for unscheduled,
event-driven work that runs until stopped.

Two concrete shapes motivate the abstraction:

- The Telegram operator bot (asyncio-native, "loop-owner"): subclasses
  implement :meth:`_run` as the long-running coroutine body; this base
  class handles task creation, cancellation, and crash reporting.
- The WebSocket price monitor (thread-based, "worker"): subclasses
  override :meth:`start` and :meth:`stop` directly to manage their
  non-asyncio backend; the default ``_run`` raises ``NotImplementedError``
  and is unused.

The :class:`weather_forecast.services.registry.ServiceRegistry` is the
supervisor that tracks state for the services registered with it. It
does not auto-restart on failure — Docker's ``restart: unless-stopped``
handles process-level recovery, and the registry surfaces failures in
``get_status()`` for the operator.

Lives at the top level of the ``weather_forecast`` package as a peer
of ``jobs/`` — the jobs package manages scheduled work; the service
abstraction manages long-lived, unscheduled work. See
``docs/adrs/adr-008-service-abstraction.md``.
"""

from __future__ import annotations

import asyncio
import contextlib
from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum

from loguru import logger


class ServiceStatus(StrEnum):
    """Execution status of a registered service.

    A service does not have a one-shot lifecycle like a ``Job`` — there
    is no ``IDLE`` (services are off by default) and no ``COMPLETED``
    (services run until stopped). The states are:

    - ``STOPPED``: not running. Either never started, or stopped manually.
    - ``STARTING``: ``start()`` has been called but the work has not yet
      begun. Transient — only visible for the brief window before the
      task is scheduled / the thread is confirmed alive. The registry
      treats it like ``RUNNING`` for idempotency.
    - ``RUNNING``: the service is alive (task scheduled and past its
      long-blocking call, or thread up).
    - ``PAUSED``: the operator explicitly paused the service. Equivalent
      to ``STOPPED`` for the registry's start logic — paused services
      are skipped by ``start_all()`` until resumed.
    - ``FAILED``: the service errored out and is not running. ``last_error``
      holds the message. The registry does not auto-restart.
    """

    STOPPED = "stopped"
    STARTING = "starting"
    RUNNING = "running"
    PAUSED = "paused"
    FAILED = "failed"


@dataclass
class ServiceSnapshot:
    """Read-only snapshot of a service's registry state.

    The registry exposes this to the operator (Telegram status screen,
    CLI tools, log lines). ``is_paused`` is a convenience over
    ``status == ServiceStatus.PAUSED``; both are kept in sync.

    ``operational_state`` is an optional, service-defined detail
    layered on top of the fixed :class:`ServiceStatus` lifecycle
    (e.g. a monitor that is ``RUNNING`` but
    ``waiting_for_positions`` vs ``monitoring_positions``).
    """

    service_id: str
    name: str
    status: ServiceStatus
    is_paused: bool
    last_error: str | None
    started_at: datetime | None
    operational_state: str | None = None


class Service(ABC):
    """Base class for long-lived services managed by the registry.

    Lifecycle: ``register`` -> ``start`` -> ``stop`` (or ``pause`` /
    ``resume``). The base class manages the ``status`` / ``last_error`` /
    ``started_at`` fields and owns the ``asyncio.Task`` for asyncio-native
    services (default ``start``/``stop``). Subclasses either:

    - Implement :meth:`_run` (asyncio-native loop-owner): the default
      ``start()`` creates a task from ``_run()``, the default ``stop()``
      cancels and awaits it. ``_run`` should call
      :meth:`_mark_running` once the work has actually begun.
    - Override :meth:`start` and :meth:`stop` directly (non-asyncio
      backend, e.g. threads / subprocesses). The default ``_run`` is
      unused and the ``_task`` slot stays ``None``.

    Status transitions:

    - ``STOPPED`` -> ``STARTING`` (top of ``start()``, base class) ->
      ``RUNNING`` (subclass's ``_run`` after the work begins) -> ``STOPPED``
      (clean return / cancellation) or ``FAILED`` (exception).

    Subclasses may additionally publish an
    :attr:`operational_state` string (typically from a service-local
    ``StrEnum``) for finer-grained observability without changing
    registry lifecycle semantics.
    """

    def __init__(self, service_id: str, name: str) -> None:
        """Initialize a service.

        Args:
            service_id: Unique identifier (used by the registry).
            name: Human-readable name (shown in status screens).
        """
        self.service_id = service_id
        self.name = name
        self._status: ServiceStatus = ServiceStatus.STOPPED
        self._last_error: str | None = None
        self._started_at: datetime | None = None
        self._operational_state: str | None = None
        self._task: asyncio.Task[None] | None = None

    # ------------------------------------------------------------------
    # Read-only properties (registry + status screen)
    # ------------------------------------------------------------------

    @property
    def status(self) -> ServiceStatus:
        """Current execution status."""
        return self._status

    @property
    def is_paused(self) -> bool:
        """Whether the service is paused (operator action)."""
        return self._status == ServiceStatus.PAUSED

    @property
    def last_error(self) -> str | None:
        """Error message from the last failed run, or ``None``."""
        return self._last_error

    @property
    def started_at(self) -> datetime | None:
        """UTC datetime the service last transitioned to ``RUNNING``."""
        return self._started_at

    @property
    def operational_state(self) -> str | None:
        """Optional service-defined detail beyond :class:`ServiceStatus`.

        ``None`` for services that do not publish a custom state.
        Cleared automatically when the service leaves ``RUNNING`` /
        ``STARTING``.
        """
        return self._operational_state

    @property
    def task(self) -> asyncio.Task[None] | None:
        """The asyncio task backing this service, or ``None`` if not started.

        Read-only — used by callers (e.g. ``main.py``) that want to
        observe the task without owning it. ``None`` for services that
        override ``start()``/``stop()`` directly (non-asyncio backends).
        """
        return self._task

    def snapshot(self) -> ServiceSnapshot:
        """Return a read-only snapshot of the service's state."""
        return ServiceSnapshot(
            service_id=self.service_id,
            name=self.name,
            status=self._status,
            is_paused=self.is_paused,
            last_error=self._last_error,
            started_at=self._started_at,
            operational_state=self._operational_state,
        )

    # ------------------------------------------------------------------
    # Long-running body (subclass implements for the common case)
    # ------------------------------------------------------------------

    @abstractmethod
    async def _run(self) -> None:
        """Long-running coroutine body for asyncio-native services.

        Override this for the common case (Telegram bot, WebSocket
        subscriber, etc.). The default :meth:`start` schedules
        ``_run()`` as an :class:`asyncio.Task` and the default
        :meth:`stop` cancels + awaits it.

        Subclass responsibility:
            - Call :meth:`_mark_running` once the work has actually
              begun (after any fast setup, before the long-blocking call).
            - Re-raise ``asyncio.CancelledError`` if you catch it
              (the base class treats cancellation as a clean shutdown).
            - Any other exception is treated as a crash: the base
              class's done callback marks the service ``FAILED``.

        Ignored if :meth:`start` and :meth:`stop` are overridden
        directly (e.g. thread-based services). The default
        implementation raises ``NotImplementedError`` so an
        accidental instantation surfaces a clear error.
        """
        raise NotImplementedError

    # ------------------------------------------------------------------
    # Lifecycle (default implementation: asyncio.Task ownership)
    # ------------------------------------------------------------------

    async def start(self) -> None:
        """Start the service.

        Default behaviour: create an :class:`asyncio.Task` from
        :meth:`_run` and attach a done-callback that updates
        ``status`` on completion / cancellation / crash.

        Subclasses with a non-asyncio backend (e.g. a thread-based
        worker) override this directly. The override is responsible
        for calling :meth:`_mark_starting` at the top and
        :meth:`_mark_running` once the work is actually alive.

        Idempotent: no-op if the service is already ``STARTING`` or
        ``RUNNING``. ``PAUSED`` services are not started here — call
        :meth:`resume`.
        """
        if self._task is not None and not self._task.done():
            return
        self._mark_starting()
        self._task = asyncio.create_task(self._run(), name=self.service_id)
        self._task.add_done_callback(self._on_task_done)

    async def stop(self) -> None:
        """Stop the service.

        Default behaviour: cancel the :class:`asyncio.Task` and await
        it. The done-callback (set in :meth:`start`) handles the final
        status transition.

        Subclasses with extra cleanup (e.g. closing an aiogram session
        before the task is cancelled) override this, do their
        subclass-specific cleanup, and call ``super().stop()`` to
        cancel + await the task.

        Idempotent: no-op if the service is already ``STOPPED`` or
        ``PAUSED``.
        """
        if self._task is None:
            self._mark_stopped()
            return
        task, self._task = self._task, None
        if not task.done():
            task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
        self._mark_stopped()

    def _on_task_done(self, task: asyncio.Task[None]) -> None:
        """Done-callback attached in :meth:`start`.

        Maps the task's terminal state to a status transition:

        - ``cancelled()`` -> ``STOPPED`` (clean shutdown).
        - ``exception()`` -> ``FAILED`` (crash; message in ``last_error``).
        - normal return -> ``STOPPED`` (clean return, rare for loop-owners).

        The ``task is not self._task`` guard skips stale callbacks: if
        a new task has been started since (e.g. after a stop+start
        cycle), the old task's callback should not stomp on the new
        task's state.
        """
        if task is not self._task:
            return
        self._task = None
        if task.cancelled():
            self._mark_stopped()
            return
        exc = task.exception()
        if exc is not None:
            logger.exception("Service {} crashed", self.service_id, exc_info=exc)
            self._mark_failed(str(exc))
        else:
            self._mark_stopped()

    # ------------------------------------------------------------------
    # Pause / resume (default: stop / start)
    # ------------------------------------------------------------------

    async def pause(self) -> None:
        """Pause the service.

        Default behaviour: :meth:`stop` then mark ``PAUSED`` so
        :meth:`start_all` skips it on next boot. Subclasses with a
        cheaper "soft pause" path may override.
        """
        if self._status in (ServiceStatus.STOPPED, ServiceStatus.PAUSED):
            return
        await self.stop()
        self._status = ServiceStatus.PAUSED

    async def resume(self) -> None:
        """Resume a paused service.

        Default behaviour: :meth:`start`. Subclasses with a cheaper
        "soft resume" path may override.
        """
        if self._status != ServiceStatus.PAUSED:
            return
        self._status = ServiceStatus.STOPPED
        await self.start()

    # ------------------------------------------------------------------
    # Status transitions (called by subclasses at well-defined moments)
    # ------------------------------------------------------------------

    def _mark_starting(self) -> None:
        """Mark the service as beginning to start. The default
        :meth:`start` calls this before scheduling the task. Clears
        ``last_error`` so a previously-failed service can recover."""
        self._status = ServiceStatus.STARTING
        self._last_error = None

    def _mark_running(self) -> None:
        """Mark the service as running. Subclasses' :meth:`_run` (or
        overridden :meth:`start`) call this once the work has
        actually begun."""
        self._status = ServiceStatus.RUNNING
        self._started_at = datetime.now(UTC)

    def _mark_stopped(self) -> None:
        """Mark the service as stopped. The default :meth:`stop` (or
        the done-callback on clean return / cancellation) calls this
        once the service is fully shut down. Resets ``started_at``
        and clears any operational state."""
        self._status = ServiceStatus.STOPPED
        self._started_at = None
        self._operational_state = None

    def _mark_failed(self, error: str) -> None:
        """Mark the service as failed. The done-callback calls this on
        unhandled exceptions, and the registry calls it on
        ``start_all`` / ``start`` exceptions (preserving the message
        in ``last_error``). Clears any operational state."""
        self._status = ServiceStatus.FAILED
        self._last_error = error
        self._operational_state = None

    def _set_operational_state(self, state: str | StrEnum | None) -> None:
        """Publish a service-defined operational detail.

        Args:
            state: A string (or ``StrEnum`` value) describing the
                service's current mode of work, or ``None`` to clear.
                Registry lifecycle methods ignore this field.
        """
        if state is None:
            self._operational_state = None
        else:
            self._operational_state = str(state)


__all__ = ["Service", "ServiceSnapshot", "ServiceStatus"]
