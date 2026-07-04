"""Handler-level tests for the services status handlers.

The handlers are tested by importing them and calling them directly with
MagicMock stand-ins for the Telegram types — the same approach used in
``test_scheduler_handlers.py``. The :class:`ServiceRegistry` is a
MagicMock so we can assert which methods were called and stub
``get_status()`` to return service snapshots.
"""

from __future__ import annotations

import os
from typing import Any
from unittest.mock import AsyncMock, MagicMock

os.environ["_WEATHER_BOT_SKIP_IMPORT_VALIDATION"] = "1"

from weather_forecast.services.registry import ServiceRegistry  # noqa: E402
from weather_forecast.services.service import (  # noqa: E402
    ServiceSnapshot,
    ServiceStatus,
)

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

#: Sentinel for "argument not passed" (so ``_make_callback(message=None)``
#: can be distinguished from ``_make_callback()``).
_UNSET = object()


def _make_message() -> Any:
    msg = MagicMock()
    msg.answer = AsyncMock()
    msg.edit_text = AsyncMock()
    return msg


def _make_callback(*, message: Any = _UNSET) -> Any:
    """Build a callback; pass ``message=None`` to set ``cb.message = None``.

    The default (``_UNSET``) means "create a fresh message"; an
    explicit ``message=None`` means "the callback has no message"
    (used by the short-circuit tests).
    """
    cb = MagicMock()
    if message is _UNSET:
        cb.message = _make_message()
    else:
        cb.message = message
    cb.from_user = MagicMock(id=111)
    cb.answer = AsyncMock()
    return cb


def _snapshot(
    *,
    service_id: str = "operator_bot",
    name: str = "Operator Bot",
    status: ServiceStatus = ServiceStatus.RUNNING,
    is_paused: bool = False,
) -> ServiceSnapshot:
    """Build a ServiceSnapshot stand-in for handler tests."""
    return ServiceSnapshot(
        service_id=service_id,
        name=name,
        status=status,
        is_paused=is_paused,
        last_error=None,
        started_at=None,
    )


def _make_registry(*, services: list[ServiceSnapshot] | None = None) -> Any:
    """A MagicMock registry whose get_status() returns the given services."""
    reg = MagicMock(spec=ServiceRegistry)
    reg.get_status.return_value = services if services is not None else [_snapshot()]
    return reg


# ---------------------------------------------------------------------------
# Services view
# ---------------------------------------------------------------------------


class TestServicesView:
    """``status:services`` renders the service list and reads get_status()."""

    async def test_renders_service_list(self) -> None:
        from weather_forecast.operator_bot.handlers.services import on_services_view

        registry = _make_registry(services=[_snapshot()])
        callback = _make_callback()
        await on_services_view(callback, registry=registry)
        registry.get_status.assert_called_once()
        callback.message.edit_text.assert_awaited_once()
        args = callback.message.edit_text.await_args.args
        assert "Operator Bot" in args[0]
        assert "running" in args[0]
        callback.answer.assert_awaited_once()

    async def test_refresh_re_reads_status(self) -> None:
        """Refresh == re-invoking the services view; get_status is called again."""
        from weather_forecast.operator_bot.handlers.services import on_services_view

        registry = _make_registry(services=[_snapshot()])
        callback = _make_callback()
        await on_services_view(callback, registry=registry)
        await on_services_view(callback, registry=registry)
        assert registry.get_status.call_count == 2

    async def test_get_status_failure_shows_alert(self) -> None:
        from weather_forecast.operator_bot.handlers.services import on_services_view

        registry = _make_registry()
        registry.get_status = MagicMock(side_effect=RuntimeError("boom"))
        callback = _make_callback()
        await on_services_view(callback, registry=registry)
        callback.answer.assert_awaited_once()
        kwargs = callback.answer.await_args.kwargs
        assert kwargs.get("show_alert") is True
        # No edit happened.
        callback.message.edit_text.assert_not_called()

    async def test_no_message_short_circuits(self) -> None:
        from weather_forecast.operator_bot.handlers.services import on_services_view

        registry = _make_registry()
        callback = _make_callback(message=None)
        await on_services_view(callback, registry=registry)
        callback.answer.assert_awaited_once()
        # get_status is called inside the try; the short-circuit happens
        # before any registry method is invoked. Assert that.
        registry.get_status.assert_not_called()

    async def test_edit_falls_back_to_fresh_message(self) -> None:
        """If edit_text raises, the handler sends a fresh message."""
        from weather_forecast.operator_bot.handlers.services import on_services_view

        message = _make_message()
        message.edit_text = AsyncMock(side_effect=RuntimeError("edit failed"))
        callback = _make_callback(message=message)
        await on_services_view(callback, registry=_make_registry())
        message.answer.assert_awaited_once()

    async def test_empty_registry_still_renders(self) -> None:
        """An empty registry yields a 'No registered services' stub message."""
        from weather_forecast.operator_bot.handlers.services import on_services_view

        registry = _make_registry(services=[])
        callback = _make_callback()
        await on_services_view(callback, registry=registry)
        callback.message.edit_text.assert_awaited_once()
        args = callback.message.edit_text.await_args.args
        assert "No registered services" in args[0]
