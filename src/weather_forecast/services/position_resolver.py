"""PositionResolverService — detects Polymarket market resolution (T-061).

This module is the **skeleton** (PR 3 of the T-061 feature). It owns the
service lifecycle (start, stop, periodic poll) but does NOT yet:
- subscribe to the CLOB market WebSocket (PR 4)
- decide outcomes or write to the DB (PR 4)
- call ``clob.redeem`` (PR 5)
- notify the operator via Telegram (PR 6)

The skeleton exists to land the wiring (config, registry entry,
lifecycle, watch-list reload hook) without taking any action on
production data. The service is gated by ``resolver.enabled`` (default
``false``) and logs a single line on each poll tick so the operator
can verify it is alive and the watch list is non-empty.

Lifecycle
---------
- :meth:`start` is overridden from the base class: the resolver
  manages its own sub-task (the periodic poll) rather than the
  default ``_run``-as-task pattern. Same shape as
  :class:`~weather_forecast.services.position_monitor.PositionMonitorService`.
- :meth:`stop` cancels the poll sub-task.
- :meth:`refresh` reloads the open positions from the DB; called by
  :class:`~weather_forecast.services.resolver_watcher.ResolverWatcher`
  on ``position_opened`` / ``position_closed`` events (PR 4 wires
  the watcher up; in PR 3 the refresh hook is unused but exists for
  symmetry with the monitor).
- :meth:`_run` is unused; the base class's default would raise
  :class:`NotImplementedError` so the override is explicit.

Why a service (not a job)
-------------------------
The resolver is event-driven (it reacts to market resolution on a
schedule shorter than the 6h trading pipeline), so it doesn't fit
the :class:`~weather_forecast.jobs.job.Job` model. It does not need
to run every 6h — its poll cadence is independent of the trading
cadence — and its WS subscription (PR 4) is continuous, not
cron-shaped. The :class:`~weather_forecast.services.service.Service`
abstraction is the right home. See ADR-008.
"""

from __future__ import annotations

import asyncio
import contextlib
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from loguru import logger
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

from weather_forecast.db import async_connection
from weather_forecast.db.position_crud import PositionCrud
from weather_forecast.services.service import Service, ServiceStatus

if TYPE_CHECKING:
    from weather_forecast.models.position import Position

# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------


class ResolverConfig(BaseSettings):
    """Configuration for the :class:`PositionResolverService`.

    The defaults are safe to ship: the service is disabled (so the
    process behaves exactly as it did before T-061 PR 3), and when
    it is enabled the poll cadence is conservative (15 min, matching
    the project's planning default).

    Attributes:
        enabled: Master kill switch. When ``False`` (the default),
            :meth:`PositionResolverService._run` is a no-op — the
            service stays in ``STOPPED`` even after :meth:`start`.
            Set to ``True`` via ``RESOLVER__ENABLED=true`` or the
            ``position_resolver:`` block in ``config/default.yaml``.
        poll_interval_seconds: How often the safety-net Gamma poll
            runs. The primary resolution trigger (PR 4) is the
            CLOB WebSocket; this poll is a backstop. 900s = 15 min
            matches the planning default. Lower values (e.g. 60) are
            acceptable for testing but are not recommended in prod
            (each call hits the Gamma API).
        redeem_on_resolution: Kill switch for the on-chain
            ``clob.redeem`` call (PR 5). When ``False``, the resolver
            records outcomes in the DB but does not attempt the
            on-chain redemption. Useful for staged rollout and
            ``DRY_RUN`` parity.
        redeem_retry_delays: Exponential backoff schedule for
            ``clob.redeem`` retries (PR 5). Default ``[1.0, 4.0, 16.0]``
            means up to 3 retries, 1s/4s/16s. The last value is the
            maximum; the function stops after exhausting the list.
    """

    model_config = SettingsConfigDict(extra="ignore", env_prefix="RESOLVER__")

    enabled: bool = False
    poll_interval_seconds: int = Field(default=900, ge=1)
    redeem_on_resolution: bool = True
    redeem_retry_delays: list[float] = Field(default_factory=lambda: [1.0, 4.0, 16.0])


# ---------------------------------------------------------------------------
# Service
# ---------------------------------------------------------------------------


class PositionResolverService(Service):
    """Periodic poll + (PR 4) WS trigger for Polymarket market resolution.

    **PR 3 skeleton only.** Loads the open positions on start, runs a
    periodic poll that logs the watch-list size, and stops cleanly on
    shutdown. No decision logic, no DB writes, no on-chain calls.

    Once ``config.enabled`` is ``True`` and the service is registered
    with the :class:`~weather_forecast.services.registry.ServiceRegistry`,
    it appears in the operator status screen as ``"position_resolver"``
    and runs a poll task that logs ``"would check N positions"`` every
    ``config.poll_interval_seconds``.

    Args:
        config: The :class:`ResolverConfig` (defaults: disabled, 15min
            poll, redeem-on, 1s/4s/16s retry).
    """

    def __init__(self, config: ResolverConfig) -> None:
        super().__init__("position_resolver", "Position Resolver")
        self._config = config
        self._positions_by_condition: dict[str, list[Position]] = {}
        self._poll_task: asyncio.Task[None] | None = None
        self._last_poll_at: datetime | None = None

    # ------------------------------------------------------------------
    # Lifecycle (overrides the base class — same shape as
    # PositionMonitorService; see ADR-008 for the "sub-task" pattern)
    # ------------------------------------------------------------------

    async def start(self) -> None:
        """Start the resolver: load positions, start the poll sub-task.

        Two gate conditions must both be true for the service to enter
        ``RUNNING``:

        1. ``config.enabled`` is ``True`` (operator opt-in via
           ``RESOLVER__ENABLED=true``).
        2. The watch list is non-empty (at least one open position
           with at least one open leg).

        When either is false, the service stays in ``STOPPED``. This
        mirrors the :class:`PositionMonitorService` lifecycle — no
        work to do, no resources held, no log noise from a poll
        against an empty watch list. The
        :class:`~weather_forecast.services.position_watcher.PositionWatcher`
        triggers a :meth:`refresh` on every ``position_opened`` /
        ``position_closed`` event so a newly-opened position brings
        the resolver online within one event-bus round-trip.
        """
        if self._status in (ServiceStatus.RUNNING, ServiceStatus.STARTING):
            return
        self._mark_starting()

        if not self._config.enabled:
            self._mark_stopped()
            logger.info("PositionResolver: disabled (RESOLVER__ENABLED=false); staying stopped")
            return

        await self._load_and_rebuild()

        if not self._positions_by_condition:
            # No open positions — nothing to resolve. The watcher
            # will call refresh() again on the next
            # position_opened event and we'll start then.
            self._mark_stopped()
            logger.info("PositionResolver: no open positions; staying stopped until first open")
            return

        if self._config.poll_interval_seconds > 0:
            self._start_poll_loop()
        self._mark_running()
        logger.info(
            "PositionResolver: started ({} condition(s), poll every {}s)",
            len(self._positions_by_condition),
            self._config.poll_interval_seconds,
        )

    async def stop(self) -> None:
        """Stop the resolver: stop the poll sub-task and mark stopped."""
        if self._status in (ServiceStatus.STOPPED, ServiceStatus.PAUSED):
            return
        await self._stop_poll_loop()
        self._positions_by_condition = {}
        self._mark_stopped()
        logger.info("PositionResolver: stopped")

    async def _run(self) -> None:  # pragma: no cover
        """Unused — :meth:`start` and :meth:`stop` are overridden directly."""
        raise NotImplementedError

    # ------------------------------------------------------------------
    # Public refresh hook (consumed by ResolverWatcher in PR 4)
    # ------------------------------------------------------------------

    async def refresh(self) -> None:
        """Reload the watch list from the DB and gate start/stop on the result.

        Called by :class:`~weather_forecast.services.position_watcher.PositionWatcher`
        on ``POSITION_OPENED`` / ``POSITION_CLOSED`` bus events. The
        refresh reloads the watch list, then drives a start/stop
        transition when the existence of the watch list changes
        (mirrors :meth:`PositionMonitorService.refresh`):

        - Watch list was empty, now non-empty: start the poll.
        - Watch list was non-empty, now empty: stop the poll.

        Idempotent: a no-op when the watch-list state is unchanged.
        On DB error the existing watch list is kept and the service
        state is not changed (mirrors the position-monitor contract).
        """
        had_positions = bool(self._positions_by_condition)
        await self._load_and_rebuild()
        has_positions = bool(self._positions_by_condition)

        if has_positions and not had_positions and self._status == ServiceStatus.STOPPED:
            # First position appeared (or first refresh after enable).
            # Start the poll sub-task. We bypass start()'s
            # config.enabled gate because the watcher already implies
            # the operator opted in by wiring the service.
            if self._config.enabled and self._config.poll_interval_seconds > 0:
                self._mark_starting()
                self._start_poll_loop()
                self._mark_running()
                logger.info(
                    "PositionResolver: started ({} condition(s), poll every {}s)",
                    len(self._positions_by_condition),
                    self._config.poll_interval_seconds,
                )
        elif (
            not has_positions
            and had_positions
            and self._status
            in (
                ServiceStatus.RUNNING,
                ServiceStatus.STARTING,
            )
        ):
            await self._stop_poll_loop()
            self._mark_stopped()
            logger.info("PositionResolver: no open positions; stopped")
        else:
            logger.debug(
                "PositionResolver: watch list rebuilt ({} condition(s))",
                len(self._positions_by_condition),
            )

    # ------------------------------------------------------------------
    # Read-only state (for tests + future status screen)
    # ------------------------------------------------------------------

    @property
    def last_poll_at(self) -> datetime | None:
        """UTC datetime of the most recent poll completion, or ``None``."""
        return self._last_poll_at

    @property
    def watch_list_size(self) -> int:
        """The number of distinct conditions in the current watch list."""
        return len(self._positions_by_condition)

    @property
    def enabled(self) -> bool:
        """Whether the resolver is configured to run (mirror of config.enabled)."""
        return self._config.enabled

    # ------------------------------------------------------------------
    # DB loading
    # ------------------------------------------------------------------

    async def _load_and_rebuild(self) -> None:
        """Load open positions and build a ``{condition_id: [Position]}`` map.

        Multiple positions can share a ``condition_id`` (the strategy
        may have opened several signals against the same market) and
        a single position can have legs on multiple conditions. Both
        shapes are preserved here; PR 4's decision logic iterates
        over conditions and resolves each one once.

        On DB error the existing watch list is kept unchanged.
        """
        try:
            conn = await async_connection.get_async_connection()
            try:
                crud = PositionCrud(conn)
                positions = await crud.get_open_positions()
            finally:
                await conn.close()
        except Exception:
            logger.exception(
                "PositionResolver: failed to load positions; keeping current watch list"
            )
            return

        watch_list: dict[str, list[Position]] = {}
        for pos in positions:
            for leg in pos.legs:
                if leg.status == "open":
                    watch_list.setdefault(leg.condition_id, []).append(pos)
        self._positions_by_condition = watch_list

    # ------------------------------------------------------------------
    # Poll sub-task management
    # ------------------------------------------------------------------

    def _start_poll_loop(self) -> None:
        """Start the poll sub-task if not already running."""
        if self._poll_task is not None and not self._poll_task.done():
            return
        self._poll_task = asyncio.create_task(self._poll_loop(), name="position_resolver_poll")

    async def _stop_poll_loop(self) -> None:
        """Cancel and await the poll sub-task."""
        if self._poll_task is None:
            return
        task, self._poll_task = self._poll_task, None
        if not task.done():
            task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task

    async def _poll_loop(self) -> None:
        """Long-running poll: invoke :meth:`_poll_once` every interval.

        Catches and logs any exception so a single poll failure does
        not kill the service; the loop continues. Cancellation
        (``asyncio.CancelledError``) propagates to the base class's
        ``_on_task_done`` callback for clean shutdown.
        """
        interval = self._config.poll_interval_seconds
        while True:
            try:
                await self._poll_once()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                logger.exception("PositionResolver: poll iteration failed; will retry")
            await asyncio.sleep(interval)

    async def _poll_once(self) -> None:
        """Run a single poll iteration: reload positions, log a summary.

        **PR 3 placeholder.** The full implementation (PR 4) will:
        - Re-fetch the watch list (already done in :meth:`refresh`)
        - For each condition, call ``gamma.get_market`` to check ``closed``
        - For resolved markets, call :meth:`_check_position`
        - For unresolved markets, no-op

        In PR 3 we only reload and log so the operator can verify the
        service is alive and the watch list reflects the current DB
        state.
        """
        await self._load_and_rebuild()
        self._last_poll_at = datetime.now(UTC)
        logger.info(
            "PositionResolver: poll complete ({} condition(s), {} position(s))",
            len(self._positions_by_condition),
            sum(len(p) for p in self._positions_by_condition.values()),
        )


__all__ = ["PositionResolverService", "ResolverConfig"]
