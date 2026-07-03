"""Unit tests for the ServiceRegistry."""

from __future__ import annotations

import asyncio

import pytest

from weather_forecast.service import (
    Service,
    ServiceRegistry,
    ServiceSnapshot,
    ServiceStatus,
)

# ----------------------------------------------------------------------
# Test doubles
# ----------------------------------------------------------------------


class WorkerService(Service):
    """Test service: overrides start/stop directly (non-asyncio backend)."""

    def __init__(self, service_id: str, *, fail_on_start: bool = False) -> None:
        super().__init__(service_id, f"Worker {service_id}")
        self.fail_on_start = fail_on_start
        self.start_calls = 0
        self.stop_calls = 0

    async def start(self) -> None:
        self.start_calls += 1
        self._mark_starting()
        if self.fail_on_start:
            self._mark_failed("start failed")
            raise RuntimeError("start failed")
        self._mark_running()

    async def stop(self) -> None:
        self.stop_calls += 1
        self._mark_stopped()

    async def _run(self) -> None:  # unused; required by abstract base
        raise NotImplementedError


class LoopOwnerService(Service):
    """Test service: implements ``_run`` (asyncio-native loop-owner)."""

    def __init__(self, service_id: str) -> None:
        super().__init__(service_id, f"Loop {service_id}")
        self._stop_event = asyncio.Event()

    async def _run(self) -> None:
        self._mark_running()
        await self._stop_event.wait()
        # clean return -> done-callback marks STOPPED

    def trigger_stop(self) -> None:
        self._stop_event.set()


class FlakyStartService(Service):
    """Test service: start() raises unconditionally."""

    def __init__(self, service_id: str) -> None:
        super().__init__(service_id, f"Flaky {service_id}")

    async def start(self) -> None:  # type: ignore[override]
        self._mark_starting()
        raise RuntimeError("kaboom")

    async def stop(self) -> None:  # type: ignore[override]
        self._mark_stopped()

    async def _run(self) -> None:  # unused; required by abstract base
        raise NotImplementedError


# ----------------------------------------------------------------------
# Registration
# ----------------------------------------------------------------------


class TestRegistryRegistration:
    def test_register_adds_service(self) -> None:
        reg = ServiceRegistry()
        reg.register(WorkerService("a"))
        assert "a" in reg
        assert len(reg) == 1

    def test_register_duplicate_raises_value_error(self) -> None:
        reg = ServiceRegistry()
        reg.register(WorkerService("a"))
        with pytest.raises(ValueError, match="already registered"):
            reg.register(WorkerService("a"))

    def test_unregister_removes_service(self) -> None:
        reg = ServiceRegistry()
        reg.register(WorkerService("a"))
        reg.unregister("a")
        assert "a" not in reg
        assert len(reg) == 0

    def test_unregister_unknown_is_silent(self) -> None:
        reg = ServiceRegistry()
        reg.unregister("nope")  # no raise

    def test_get_returns_service(self) -> None:
        reg = ServiceRegistry()
        svc = WorkerService("a")
        reg.register(svc)
        assert reg.get("a") is svc

    def test_get_unknown_raises_key_error(self) -> None:
        reg = ServiceRegistry()
        with pytest.raises(KeyError, match="not registered"):
            reg.get("nope")

    def test_contains_and_len(self) -> None:
        reg = ServiceRegistry()
        assert len(reg) == 0
        reg.register(WorkerService("a"))
        reg.register(WorkerService("b"))
        assert "a" in reg and "b" in reg and "c" not in reg
        assert len(reg) == 2

    async def test_has_running_false_when_all_stopped(self) -> None:
        reg = ServiceRegistry()
        reg.register(WorkerService("a"))
        reg.register(WorkerService("b"))
        assert reg.has_running() is False

    async def test_has_running_true_when_any_running(self) -> None:
        reg = ServiceRegistry()
        a = WorkerService("a")
        b = WorkerService("b")
        reg.register(a)
        reg.register(b)
        await a.start()
        assert reg.has_running() is True


# ----------------------------------------------------------------------
# start_all
# ----------------------------------------------------------------------


class TestRegistryStartAll:
    async def test_start_all_workers_runs_each(self) -> None:
        reg = ServiceRegistry()
        reg.register(WorkerService("a"))
        reg.register(WorkerService("b"))
        await reg.start_all()
        assert reg.get("a").status == ServiceStatus.RUNNING
        assert reg.get("b").status == ServiceStatus.RUNNING

    async def test_start_all_loop_owners_schedules_tasks(self) -> None:
        reg = ServiceRegistry()
        a = LoopOwnerService("a")
        b = LoopOwnerService("b")
        reg.register(a)
        reg.register(b)
        await reg.start_all()
        # Yield to let the tasks enter _run
        await asyncio.sleep(0)
        assert a.status == ServiceStatus.RUNNING
        assert b.status == ServiceStatus.RUNNING
        # Cleanly shut them down
        a.trigger_stop()
        b.trigger_stop()
        await reg.stop_all()

    async def test_start_all_preserves_registration_order(self) -> None:
        reg = ServiceRegistry()
        reg.register(WorkerService("a"))
        reg.register(WorkerService("b"))
        reg.register(WorkerService("c"))
        await reg.start_all()
        snaps = reg.get_status()
        assert [s.service_id for s in snaps] == ["a", "b", "c"]

    async def test_start_all_skips_already_running(self) -> None:
        reg = ServiceRegistry()
        svc = WorkerService("a")
        await svc.start()
        reg.register(svc)
        await reg.start_all()  # no-op
        assert svc.start_calls == 1

    async def test_start_all_skips_paused(self) -> None:
        reg = ServiceRegistry()
        svc = WorkerService("a")
        reg.register(svc)
        await svc.start()
        await svc.pause()
        await reg.start_all()
        assert svc.status == ServiceStatus.PAUSED
        assert svc.start_calls == 1  # only the start() call

    async def test_start_all_records_failure_on_exception(self) -> None:
        reg = ServiceRegistry()
        reg.register(FlakyStartService("a"))
        await reg.start_all()
        svc = reg.get("a")
        assert svc.status == ServiceStatus.FAILED
        assert svc.last_error == "kaboom"

    async def test_start_all_continues_after_one_failure(self) -> None:
        reg = ServiceRegistry()
        reg.register(FlakyStartService("bad"))
        good = WorkerService("good")
        reg.register(good)
        await reg.start_all()
        assert reg.get("bad").status == ServiceStatus.FAILED
        assert reg.get("good").status == ServiceStatus.RUNNING


# ----------------------------------------------------------------------
# stop_all
# ----------------------------------------------------------------------


class TestRegistryStopAll:
    async def test_stop_all_calls_stop_in_reverse_registration_order(self) -> None:
        reg = ServiceRegistry()
        order: list[str] = []

        class OrderedWorker(Service):
            def __init__(self, sid: str) -> None:
                super().__init__(sid, sid)
                self._order = order

            async def start(self) -> None:  # type: ignore[override]
                self._mark_starting()
                self._mark_running()

            async def stop(self) -> None:  # type: ignore[override]
                self._order.append(self.service_id)
                self._mark_stopped()

            async def _run(self) -> None:  # unused; required by abstract base
                raise NotImplementedError

        reg.register(OrderedWorker("a"))
        reg.register(OrderedWorker("b"))
        reg.register(OrderedWorker("c"))
        await reg.start_all()
        await reg.stop_all()
        # Reverse order: c, b, a
        assert order == ["c", "b", "a"]

    async def test_stop_all_skips_already_stopped(self) -> None:
        reg = ServiceRegistry()
        svc = WorkerService("a")
        reg.register(svc)
        await reg.stop_all()  # STOPPED -> no-op
        assert svc.stop_calls == 0

    async def test_stop_all_skips_paused(self) -> None:
        reg = ServiceRegistry()
        svc = WorkerService("a")
        reg.register(svc)
        await svc.start()
        await svc.pause()  # PAUSED, stop already called once
        await reg.stop_all()
        assert svc.stop_calls == 1  # only the pause() call

    async def test_stop_all_continues_after_exception(self) -> None:
        reg = ServiceRegistry()

        class FlakyStop(Service):
            def __init__(self, service_id: str) -> None:
                super().__init__(service_id, f"FlakyStop {service_id}")

            async def start(self) -> None:  # type: ignore[override]
                self._mark_starting()
                self._mark_running()

            async def stop(self) -> None:  # type: ignore[override]
                raise RuntimeError("kaboom")

            async def _run(self) -> None:  # unused; required by abstract base
                raise NotImplementedError

        flaky = FlakyStop("flaky")
        good = WorkerService("good")
        reg.register(flaky)
        reg.register(good)
        await reg.start_all()
        await reg.stop_all()  # should not raise; should still stop good
        assert good.stop_calls == 1

    async def test_stop_all_loop_owners_cancels_tasks(self) -> None:
        reg = ServiceRegistry()
        a = LoopOwnerService("a")
        b = LoopOwnerService("b")
        reg.register(a)
        reg.register(b)
        await reg.start_all()
        await asyncio.sleep(0)
        await reg.stop_all()  # cancels tasks
        assert a.status == ServiceStatus.STOPPED
        assert b.status == ServiceStatus.STOPPED


# ----------------------------------------------------------------------
# Per-service lifecycle
# ----------------------------------------------------------------------


class TestRegistryPerService:
    async def test_start_one_loop_owner_schedules_task(self) -> None:
        reg = ServiceRegistry()
        svc = LoopOwnerService("a")
        reg.register(svc)
        await reg.start("a")
        await asyncio.sleep(0)
        assert svc.status == ServiceStatus.RUNNING
        svc.trigger_stop()
        await reg.stop("a")

    async def test_start_one_worker_runs_start(self) -> None:
        reg = ServiceRegistry()
        reg.register(WorkerService("a"))
        await reg.start("a")
        assert reg.get("a").status == ServiceStatus.RUNNING

    async def test_start_one_already_running_is_noop(self) -> None:
        reg = ServiceRegistry()
        svc = WorkerService("a")
        await svc.start()
        reg.register(svc)
        await reg.start("a")  # no-op
        assert svc.start_calls == 1

    async def test_start_one_paused_is_noop(self) -> None:
        reg = ServiceRegistry()
        svc = WorkerService("a")
        reg.register(svc)
        await svc.start()  # RUNNING
        await svc.pause()  # RUNNING -> stop + mark PAUSED
        await reg.start("a")  # PAUSED -> no-op
        assert svc.start_calls == 1  # not called again

    async def test_start_one_unknown_raises_key_error(self) -> None:
        reg = ServiceRegistry()
        with pytest.raises(KeyError):
            await reg.start("nope")

    async def test_stop_one_running(self) -> None:
        reg = ServiceRegistry()
        svc = WorkerService("a")
        await svc.start()
        reg.register(svc)
        await reg.stop("a")
        assert svc.status == ServiceStatus.STOPPED

    async def test_stop_one_stopped_is_noop(self) -> None:
        reg = ServiceRegistry()
        reg.register(WorkerService("a"))
        await reg.stop("a")

    async def test_stop_one_paused_is_noop(self) -> None:
        reg = ServiceRegistry()
        svc = WorkerService("a")
        reg.register(svc)
        await svc.start()
        await svc.pause()
        assert svc.stop_calls == 1
        await reg.stop("a")
        assert svc.stop_calls == 1

    async def test_stop_one_unknown_raises_key_error(self) -> None:
        reg = ServiceRegistry()
        with pytest.raises(KeyError):
            await reg.stop("nope")

    async def test_pause_dispatches_to_service_pause(self) -> None:
        reg = ServiceRegistry()
        svc = WorkerService("a")
        await svc.start()
        reg.register(svc)
        await reg.pause("a")
        assert svc.status == ServiceStatus.PAUSED

    async def test_pause_unknown_raises_key_error(self) -> None:
        reg = ServiceRegistry()
        with pytest.raises(KeyError):
            await reg.pause("nope")

    async def test_resume_dispatches_to_service_resume(self) -> None:
        reg = ServiceRegistry()
        svc = WorkerService("a")
        reg.register(svc)
        await svc.start()
        await svc.pause()
        await reg.resume("a")
        assert svc.status == ServiceStatus.RUNNING

    async def test_resume_unknown_raises_key_error(self) -> None:
        reg = ServiceRegistry()
        with pytest.raises(KeyError):
            await reg.resume("nope")


# ----------------------------------------------------------------------
# Observability
# ----------------------------------------------------------------------


class TestRegistryGetStatus:
    async def test_get_status_returns_snapshots_in_registration_order(self) -> None:
        reg = ServiceRegistry()
        reg.register(WorkerService("a"))
        reg.register(WorkerService("b"))
        reg.register(WorkerService("c"))
        snaps = reg.get_status()
        assert [s.service_id for s in snaps] == ["a", "b", "c"]
        for s in snaps:
            assert isinstance(s, ServiceSnapshot)

    async def test_get_status_reflects_current_state(self) -> None:
        reg = ServiceRegistry()
        a = WorkerService("a")
        b = WorkerService("b")
        reg.register(a)
        reg.register(b)
        await a.start()
        await b.start()
        await b.pause()
        snaps = reg.get_status()
        assert snaps[0].status == ServiceStatus.RUNNING
        assert snaps[0].is_paused is False
        assert snaps[1].status == ServiceStatus.PAUSED
        assert snaps[1].is_paused is True

    async def test_get_status_includes_failed_service(self) -> None:
        reg = ServiceRegistry()
        reg.register(FlakyStartService("bad"))
        await reg.start_all()
        snaps = reg.get_status()
        assert len(snaps) == 1
        assert snaps[0].status == ServiceStatus.FAILED
        assert snaps[0].last_error == "kaboom"

    def test_get_status_empty_registry(self) -> None:
        reg = ServiceRegistry()
        assert reg.get_status() == []
