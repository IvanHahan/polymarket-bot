"""Service abstraction for long-lived, unscheduled processes.

The :mod:`weather_forecast.services` package is the process-level peer
of the :mod:`weather_forecast.jobs` package:

- ``jobs/`` owns the :class:`~weather_forecast.jobs.job.Job`
  abstraction and the :class:`~weather_forecast.jobs.scheduler.GlobalScheduler`
  registry — for **scheduled** (cron) work that fires periodically.
- ``services/`` owns the :class:`Service` abstraction and the
  :class:`ServiceRegistry` — for **unscheduled, long-lived** processes
  that run until stopped (e.g. the Telegram operator bot, the
  WebSocket price monitor).

Public API (re-exported for convenience)::

    from weather_forecast.services import (
        Service,           # the ABC
        ServiceRegistry,   # the supervisor
        ServiceStatus,     # stopped | running | paused | failed
        ServiceSnapshot,   # read-only state view
    )

See ``docs/adrs/adr-008-service-abstraction.md`` for the rationale and
alternatives considered.
"""

from __future__ import annotations

from weather_forecast.services.registry import ServiceRegistry
from weather_forecast.services.service import Service, ServiceSnapshot, ServiceStatus

__all__ = [
    "Service",
    "ServiceRegistry",
    "ServiceSnapshot",
    "ServiceStatus",
]
