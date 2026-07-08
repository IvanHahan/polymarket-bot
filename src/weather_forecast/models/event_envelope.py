"""Wire envelope for events published on the Redis-backed event bus.

See :mod:`weather_forecast.redis_events` for the transport that reads
and writes these envelopes. This type is kept in ``models/`` (not in
``redis_events.py``) per the project convention that anything crossing
a process/wire boundary is a Pydantic model, not a raw ``dict`` — the
Redis Stream entry's ``data`` field is this model's
``model_dump_json()``.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel, Field


class EventEnvelope(BaseModel):
    """One entry on an ``events:{event_type}`` Redis Stream.

    Wraps the business payload (the same ``dict`` that used to be
    handed straight to :class:`~weather_forecast.events.EventBus`
    handlers) with delivery metadata needed once events cross a
    process boundary via Redis rather than a Python function call.

    Attributes:
        event_id: Unique id for this occurrence of the event
            (independent of the Redis Stream entry id — kept so the
            id survives being re-published, e.g. to a dead-letter
            stream in a future iteration).
        event_type: The :class:`~weather_forecast.events.EventType`
            string this envelope was published under. Redundant with
            the stream key (``events:{event_type}``) but kept on the
            envelope so a handler never has to parse the stream key.
        emitted_at: UTC timestamp the envelope was constructed, i.e.
            just before the ``XADD`` call.
        payload: The business payload, unchanged from what callers
            pass to ``emit()`` / ``publish()``. Must be JSON-safe —
            this is now a hard constraint (see module docstring in
            :mod:`weather_forecast.redis_events`), whereas the
            in-process bus tolerated arbitrary Python objects.
    """

    event_id: str = Field(min_length=1)
    event_type: str = Field(min_length=1)
    emitted_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    payload: dict[str, Any] = Field(default_factory=dict)


__all__ = ["EventEnvelope"]
