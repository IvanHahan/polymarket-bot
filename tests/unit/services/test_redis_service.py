"""Unit tests for RedisService.

RedisService owns the shared Redis client's lifecycle so it can be
started/stopped by the ServiceRegistry like every other long-lived
resource, instead of being built and closed by hand in ``main.py``.
The client is built eagerly in ``__init__`` (``build_redis`` is
synchronous — no I/O happens until the first real command), so
``.client`` is usable immediately, before ``start()`` is ever called;
``start()``/``stop()`` are pure lifecycle bookkeeping driven by the
registry, except that ``start()`` transparently rebuilds the client if
``stop()`` had previously closed it (the pause/resume path).
"""

from __future__ import annotations

import os
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

os.environ["_WEATHER_BOT_SKIP_IMPORT_VALIDATION"] = "1"

from weather_forecast.services import ServiceStatus
from weather_forecast.services.redis_service import RedisService

# ---------------------------------------------------------------------------
# Construction
# ---------------------------------------------------------------------------


class TestConstruction:
    def test_initial_status_is_stopped(self) -> None:
        with patch("weather_forecast.db.redis_client.build_redis", MagicMock()):
            svc = RedisService("redis://localhost:6379/0")
        assert svc.status == ServiceStatus.STOPPED

    def test_service_id_and_name(self) -> None:
        with patch("weather_forecast.db.redis_client.build_redis", MagicMock()):
            svc = RedisService("redis://localhost:6379/0")
        assert svc.service_id == "redis"
        assert svc.name == "Redis"

    def test_client_available_immediately_after_construction(self) -> None:
        """The client is built in __init__, not start() — usable right away."""
        fake_client = MagicMock()
        with patch(
            "weather_forecast.db.redis_client.build_redis", MagicMock(return_value=fake_client)
        ) as mock_build:
            svc = RedisService("redis://localhost:6379/0")
        mock_build.assert_called_once_with("redis://localhost:6379/0")
        assert svc.client is fake_client


# ---------------------------------------------------------------------------
# start / stop
# ---------------------------------------------------------------------------


class TestStartStop:
    async def test_start_marks_running_without_rebuilding_the_client(self) -> None:
        fake_client = MagicMock()
        with patch(
            "weather_forecast.db.redis_client.build_redis", MagicMock(return_value=fake_client)
        ) as mock_build:
            svc = RedisService("redis://localhost:6379/0")
            await svc.start()
        mock_build.assert_called_once()  # only the __init__ call — start() didn't rebuild
        assert svc.status == ServiceStatus.RUNNING
        assert svc.client is fake_client

    async def test_start_is_idempotent(self) -> None:
        with patch("weather_forecast.db.redis_client.build_redis", MagicMock()):
            svc = RedisService("redis://localhost:6379/0")
            await svc.start()
            await svc.start()
        assert svc.status == ServiceStatus.RUNNING

    async def test_stop_closes_connection_and_marks_stopped(self) -> None:
        fake_client = MagicMock()
        with (
            patch(
                "weather_forecast.db.redis_client.build_redis", MagicMock(return_value=fake_client)
            ),
            patch("weather_forecast.db.redis_client.close_redis", AsyncMock()) as mock_close,
        ):
            svc = RedisService("redis://localhost:6379/0")
            await svc.start()
            await svc.stop()
        mock_close.assert_awaited_once_with(fake_client)
        assert svc.status == ServiceStatus.STOPPED

    async def test_stop_before_start_still_closes_the_eagerly_built_client(self) -> None:
        """The client exists from __init__ regardless of start() ever being
        called, so stop() must still close it."""
        fake_client = MagicMock()
        with (
            patch(
                "weather_forecast.db.redis_client.build_redis", MagicMock(return_value=fake_client)
            ),
            patch("weather_forecast.db.redis_client.close_redis", AsyncMock()) as mock_close,
        ):
            svc = RedisService("redis://localhost:6379/0")
            await svc.stop()
        mock_close.assert_awaited_once_with(fake_client)
        assert svc.status == ServiceStatus.STOPPED

    async def test_client_raises_after_stop(self) -> None:
        with (
            patch("weather_forecast.db.redis_client.build_redis", MagicMock()),
            patch("weather_forecast.db.redis_client.close_redis", AsyncMock()),
        ):
            svc = RedisService("redis://localhost:6379/0")
            await svc.stop()
        with pytest.raises(RuntimeError, match="while stopped"):
            _ = svc.client

    async def test_start_after_stop_rebuilds_the_client(self) -> None:
        """The pause/resume path: start() must reconnect after stop() closed
        the connection."""
        first_client = MagicMock()
        second_client = MagicMock()
        with (
            patch(
                "weather_forecast.db.redis_client.build_redis",
                MagicMock(side_effect=[first_client, second_client]),
            ) as mock_build,
            patch("weather_forecast.db.redis_client.close_redis", AsyncMock()),
        ):
            svc = RedisService("redis://localhost:6379/0")
            await svc.stop()
            await svc.start()
        assert mock_build.call_count == 2
        assert svc.client is second_client
        assert svc.status == ServiceStatus.RUNNING
