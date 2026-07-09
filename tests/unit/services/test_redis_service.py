"""Unit tests for RedisService.

RedisService owns the shared async Redis client's lifecycle so it can
be started/stopped by the ServiceRegistry like every other long-lived
resource, instead of being built and closed by hand in ``main.py``.
"""

from __future__ import annotations

import os
from unittest.mock import AsyncMock, patch

import pytest

os.environ["_WEATHER_BOT_SKIP_IMPORT_VALIDATION"] = "1"

from weather_forecast.services import ServiceStatus
from weather_forecast.services.redis_service import RedisService

# ---------------------------------------------------------------------------
# Construction
# ---------------------------------------------------------------------------


class TestConstruction:
    def test_initial_status_is_stopped(self) -> None:
        svc = RedisService("redis://localhost:6379/0")
        assert svc.status == ServiceStatus.STOPPED

    def test_service_id_and_name(self) -> None:
        svc = RedisService("redis://localhost:6379/0")
        assert svc.service_id == "redis"
        assert svc.name == "Redis"

    def test_client_raises_before_start(self) -> None:
        svc = RedisService("redis://localhost:6379/0")
        with pytest.raises(RuntimeError, match="before start"):
            _ = svc.client


# ---------------------------------------------------------------------------
# start / stop
# ---------------------------------------------------------------------------


class TestStartStop:
    async def test_start_opens_connection_and_marks_running(self) -> None:
        fake_client = AsyncMock()
        with patch(
            "weather_forecast.db.redis_client.build_redis", AsyncMock(return_value=fake_client)
        ) as mock_build:
            svc = RedisService("redis://localhost:6379/0")
            await svc.start()
        mock_build.assert_awaited_once_with("redis://localhost:6379/0")
        assert svc.status == ServiceStatus.RUNNING
        assert svc.client is fake_client

    async def test_start_is_idempotent(self) -> None:
        fake_client = AsyncMock()
        with patch(
            "weather_forecast.db.redis_client.build_redis", AsyncMock(return_value=fake_client)
        ) as mock_build:
            svc = RedisService("redis://localhost:6379/0")
            await svc.start()
            await svc.start()
        mock_build.assert_awaited_once()

    async def test_stop_closes_connection_and_marks_stopped(self) -> None:
        fake_client = AsyncMock()
        with (
            patch(
                "weather_forecast.db.redis_client.build_redis",
                AsyncMock(return_value=fake_client),
            ),
            patch("weather_forecast.db.redis_client.close_redis", AsyncMock()) as mock_close,
        ):
            svc = RedisService("redis://localhost:6379/0")
            await svc.start()
            await svc.stop()
        mock_close.assert_awaited_once_with(fake_client)
        assert svc.status == ServiceStatus.STOPPED

    async def test_stop_before_start_is_noop(self) -> None:
        svc = RedisService("redis://localhost:6379/0")
        await svc.stop()
        assert svc.status == ServiceStatus.STOPPED

    async def test_client_raises_after_stop(self) -> None:
        fake_client = AsyncMock()
        with (
            patch(
                "weather_forecast.db.redis_client.build_redis",
                AsyncMock(return_value=fake_client),
            ),
            patch("weather_forecast.db.redis_client.close_redis", AsyncMock()),
        ):
            svc = RedisService("redis://localhost:6379/0")
            await svc.start()
            await svc.stop()
        with pytest.raises(RuntimeError, match="before start"):
            _ = svc.client
