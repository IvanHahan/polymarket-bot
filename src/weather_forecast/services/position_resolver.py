"""PositionResolverService — detects Polymarket market resolution (T-061).

The resolver is a long-running service that polls Gamma (PR 4+) for
market resolution and, once a market resolves, finalises the open
positions tied to it via DB writes + bus event emission. PR 5 will
add the on-chain ``clob.redeem`` call; PR 6 will add the Telegram
notifier.

Why a service (not a job)
-------------------------
The resolver is event-driven (it reacts to market resolution on a
schedule shorter than the 6h trading pipeline), so it doesn't fit
the :class:`~weather_forecast.jobs.job.Job` model. It does not need
to run every 6h — its poll cadence is independent of the trading
cadence — and its (future) WS subscription is continuous, not
cron-shaped. The :class:`~weather_forecast.services.service.Service`
abstraction is the right home. See ADR-008.

PR 4 scope (this commit)
------------------------
- The service now takes a :class:`~weather_forecast.fetcher.gamma.GammaClient`
  and an event :class:`EventBus` (the latter is the process-global
  bus via :func:`get_bus`).
- The poll task now drives the resolution check: for each
  ``condition_id`` in the watch list, calls ``gamma.get_market`` and:
    - market still active → no-op
    - market resolved with a winning outcome → resolves all open
      positions tied to it (DB writes + events)
    - market resolved without a determinable winner (UMA disputed
      / oracle voided) → emits
      :attr:`EventType.POSITION_RESOLUTION_UNKNOWN` and leaves the
      positions ``open`` for operator review
    - Gamma call returns ``None`` (HTTP error, parse failure) → the
      poll iteration logs and continues; the next tick retries

- The DB writes and event emission are idempotent: re-running the
  resolution check on an already-resolved position is a no-op (the
  position is already ``closed`` and is filtered out at the top of
  :meth:`_check_position`).

- The service is always-on once started (``ServiceStatus.RUNNING``).
  The poll sub-task is gated on a non-empty watch list; the service
  publishes :class:`PositionResolverState` via ``operational_state``
  (``waiting_for_positions`` vs ``monitoring_positions``). It owns
  its own ``POSITION_OPENED`` / ``POSITION_CLOSED`` bus subscriptions
  and calls :meth:`refresh` on each.

What is NOT in PR 4
-------------------
- The CLOB market WebSocket subscription (the fast path; the periodic
  poll is the safety net and is the only trigger in PR 4).
- The on-chain ``clob.redeem`` call (PR 5) — for now the resolver
  records outcomes in the DB only.
- The Telegram notifier (PR 6) — events are emitted but no one listens.
"""

from __future__ import annotations

import asyncio
import contextlib
from datetime import UTC, datetime
from enum import StrEnum
from typing import TYPE_CHECKING, Any, Literal

from loguru import logger
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

from weather_forecast.db import async_connection, position_lock
from weather_forecast.db.position_crud import PositionCrud
from weather_forecast.events import EventType, Listener, get_bus
from weather_forecast.models.position import CloseReason
from weather_forecast.models.resolution import MarketResolution, PositionResolutionEvent
from weather_forecast.services.redeemer import Redeemer, RedeemError
from weather_forecast.services.service import Service, ServiceStatus

if TYPE_CHECKING:
    from redis.asyncio import Redis

    from weather_forecast.db.position_lock import PositionLock
    from weather_forecast.fetcher.gamma import GammaClient
    from weather_forecast.models.position import Position, PositionLeg
    from weather_forecast.services.postgres_service import PostgresService


# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------


class ResolverConfig(BaseSettings):
    """Configuration for the :class:`PositionResolverService`.

    The resolver has no master kill switch: once started it stays
    ``RUNNING``. Work (the poll sub-task) only runs when the watch
    list is non-empty; otherwise the service publishes
    :attr:`PositionResolverState.WAITING_FOR_POSITIONS` and
    consumes no poll resources. It owns its own
    ``POSITION_OPENED`` / ``POSITION_CLOSED`` bus subscriptions.

    Attributes:
        poll_interval_seconds: How often the safety-net Gamma poll
            runs. The primary resolution trigger (PR 4+) is the
            CLOB WebSocket; this poll is a backstop. 900s = 15 min
            matches the planning default. Lower values (e.g. 60)
            are acceptable for testing but each call hits the Gamma
            API (rate-limited at 0.5s/call in the client).
        redeem_on_resolution: Kill switch for the on-chain
            ``clob.redeem`` call (PR 5). When ``False``, the
            resolver records outcomes in the DB but does not
            attempt the on-chain redemption. Useful for staged
            rollout and ``DRY_RUN`` parity.
        redeem_retry_delays: Exponential backoff schedule for
            ``clob.redeem`` retries (PR 5). Default
            ``[1.0, 4.0, 16.0]`` means up to 3 retries, 1s/4s/16s.
    """

    model_config = SettingsConfigDict(extra="ignore", env_prefix="RESOLVER__")

    poll_interval_seconds: int = Field(default=900, ge=1)
    redeem_on_resolution: bool = True
    redeem_retry_delays: list[float] = Field(default_factory=lambda: [1.0, 4.0, 16.0])


class PositionResolverState(StrEnum):
    """Operational states for :class:`PositionResolverService`.

    Layered on top of the fixed :class:`ServiceStatus` lifecycle:
    the service stays ``RUNNING`` once started; these values describe
    whether the resolution poll is idle or actively watching markets.
    """

    WAITING_FOR_POSITIONS = "waiting_for_positions"
    MONITORING_POSITIONS = "monitoring_positions"


def _is_paper_leg(leg: PositionLeg) -> bool:
    """Return whether *leg* was opened in DRY_RUN (no exchange order id)."""
    return not leg.order_id


# ---------------------------------------------------------------------------
# Service
# ---------------------------------------------------------------------------


class PositionResolverService(Service):
    """Periodic poll + (PR 5+) WS trigger for Polymarket market resolution.

    PR 4 implements the poll-based path: every ``poll_interval_seconds``,
    iterate over the watch list, call ``gamma.get_market`` per
    condition, and resolve any markets that have closed. PR 5
    adds the on-chain ``redeem`` call for winning legs. The WS
    fast-path is a future PR.

    Args:
        config: The :class:`ResolverConfig`.
        gamma: A :class:`~weather_forecast.fetcher.gamma.GammaClient`
            used to look up individual market resolution state. A
            single instance is shared with the trading pipeline
            (constructed once in :func:`main._build_services`).
        redeemer: An optional :class:`~weather_forecast.services.redeemer.Redeemer`
            implementation. When provided, winning legs are redeemed
            on-chain after the DB write; when ``None``, the resolver
            records the outcome in the DB but skips the on-chain
            call. ``main._build_services`` passes a
            :class:`~weather_forecast.services.redeemer.MockRedeemer`
            (with ``simulated=settings.clob.dry_run``) so the bot
            gets DRY_RUN parity out of the box; a future PR will add
            a real ``web3.py``-based redeemer.
        redis: The shared async Redis client. Used to acquire
            a per-position lock around the resolve flow so the
            :class:`~weather_forecast.services.trading_service.TradingService`
            cannot race the resolver on the same parent row.
            ``None`` in unit tests (no lock is taken; the
            in-process asyncio bus already serialises test
            flows).
        postgres: The shared :class:`~weather_forecast.services.postgres_service.PostgresService`
            instance used to acquire pooled Postgres connections.
            ``None`` on the sqlite path and in unit tests, in which
            case :func:`~weather_forecast.db.async_connection.db_connection`
            falls back to its un-pooled connect-per-call path.
    """

    def __init__(
        self,
        config: ResolverConfig,
        gamma: GammaClient,
        redeemer: Redeemer | None = None,
        *,
        redis: Redis | None = None,
        postgres: PostgresService | None = None,
    ) -> None:
        super().__init__("position_resolver", "Position Resolver")
        self._config = config
        self._gamma = gamma
        self._redeemer = redeemer
        self._bus = get_bus()
        self._listeners: list[Listener] = []
        self._redis = redis
        self._postgres = postgres
        self._positions_by_condition: dict[str, list[Position]] = {}
        self._poll_task: asyncio.Task[None] | None = None
        self._last_poll_at: datetime | None = None
        # Track condition_ids we've already emitted RESOLUTION_UNKNOWN
        # for, so a poll that re-fetches the same disputed market
        # doesn't spam the bus. Cleared on each successful resolution
        # of that condition or when the watch list is rebuilt.
        self._unknown_emitted: set[str] = set()
        # Track consecutive not-found polls per condition. When a
        # condition is absent from Gamma's index for two consecutive
        # polls (>= 30 min) the resolver treats it as terminal and
        # emits POSITION_RESOLUTION_UNKNOWN with reason="not_found".
        # The counter is cleared whenever the condition reappears
        # (transient outage) or is removed from the watch list.
        self._not_found_streak: dict[str, int] = {}
        # How many consecutive not-found polls before we declare the
        # condition terminal. Two polls = ~30 min at the default
        # 15-min poll interval, enough to ride out a transient
        # reindex in Gamma's index without spamming the operator.
        self._not_found_threshold: int = 2

    # ------------------------------------------------------------------
    # Lifecycle (overrides the base class — same shape as
    # PositionMonitorService; see ADR-008 for the "sub-task" pattern)
    # ------------------------------------------------------------------

    async def start(self) -> None:
        """Start the resolver: subscribe to bus events and refresh once.

        Always marks ``RUNNING``. The poll sub-task is gated by the
        watch list; empty → ``WAITING_FOR_POSITIONS``, non-empty →
        ``MONITORING_POSITIONS``.
        """
        if self._status in (ServiceStatus.RUNNING, ServiceStatus.STARTING):
            return
        self._mark_starting()
        self._bus.set_loop()
        self._listeners = [
            self._bus.add_listener(
                "Position Resolver", EventType.POSITION_OPENED, self._on_position_change
            ),
            self._bus.add_listener(
                "Position Resolver", EventType.POSITION_CLOSED, self._on_position_change
            ),
        ]
        await self.refresh()
        self._mark_running()
        logger.info(
            "PositionResolver: started ({} condition(s), poll every {}s, state={})",
            len(self._positions_by_condition),
            self._config.poll_interval_seconds,
            self.operational_state,
        )

    async def stop(self) -> None:
        """Stop the resolver: unsubscribe, stop poll, mark stopped."""
        if self._status in (ServiceStatus.STOPPED, ServiceStatus.PAUSED):
            return
        for listener in self._listeners:
            self._bus.remove_listener(listener)
        self._listeners.clear()
        await self._stop_poll_loop()
        self._positions_by_condition = {}
        self._unknown_emitted.clear()
        self._not_found_streak.clear()
        self._mark_stopped()
        logger.info("PositionResolver: stopped")

    async def _run(self) -> None:  # pragma: no cover
        """Unused — :meth:`start` and :meth:`stop` are overridden directly."""
        raise NotImplementedError

    async def _on_position_change(self, _payload: Any) -> None:
        """Reload the watch list on ``position_opened`` / ``position_closed``."""
        try:
            await self.refresh()
        except Exception:  # noqa: BLE001
            logger.exception("PositionResolver: refresh() failed on position event")

    # ------------------------------------------------------------------
    # Public refresh hook (startup + bus events)
    # ------------------------------------------------------------------

    async def refresh(self) -> None:
        """Reload the watch list from the DB and gate the poll sub-task.

        Called on startup and on every ``POSITION_OPENED`` /
        ``POSITION_CLOSED`` bus event.

        - Watch list non-empty: start the poll, set
          ``MONITORING_POSITIONS``.
        - Watch list empty: stop the poll, set
          ``WAITING_FOR_POSITIONS``.

        Idempotent: a no-op when the watch-list state is unchanged.
        On DB error the existing watch list and operational state are
        kept. The service remains ``RUNNING`` either way.
        """
        await self._load_and_rebuild()
        has_positions = bool(self._positions_by_condition)

        if has_positions:
            if self._config.poll_interval_seconds > 0:
                self._start_poll_loop()
            self._set_operational_state(PositionResolverState.MONITORING_POSITIONS)
            logger.debug(
                "PositionResolver: monitoring {} condition(s)",
                len(self._positions_by_condition),
            )
        else:
            await self._stop_poll_loop()
            self._set_operational_state(PositionResolverState.WAITING_FOR_POSITIONS)
            logger.debug("PositionResolver: waiting for positions")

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

    # ------------------------------------------------------------------
    # DB loading
    # ------------------------------------------------------------------

    async def _load_and_rebuild(self) -> None:
        """Load open positions and build a ``{condition_id: [Position]}`` map.

        Multiple positions can share a ``condition_id`` (the strategy
        may have opened several signals against the same market) and
        a single position can have legs on multiple conditions. Both
        shapes are preserved here; the decision logic iterates over
        conditions and resolves each one once.

        On DB error the existing watch list is kept unchanged.
        """
        try:
            async with async_connection.db_connection(self._postgres) as conn:
                crud = PositionCrud(conn)
                positions = await crud.get_open_positions()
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
        # Conditions that fell out of the watch list (e.g. all
        # positions closed) are no longer relevant for the
        # RESOLUTION_UNKNOWN dedup set or the not-found streak
        # counter; clear them.
        current = set(watch_list)
        self._unknown_emitted &= current
        self._not_found_streak = {
            cid: count for cid, count in self._not_found_streak.items() if cid in current
        }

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
        """Run a single poll iteration: check every watched condition.

        For each ``condition_id`` in the watch list, calls
        :meth:`_check_condition` which delegates to Gamma and acts on
        the result. Also refreshes the watch list first so newly-opened
        positions (between refresh calls) are picked up.
        """
        await self._load_and_rebuild()
        self._last_poll_at = datetime.now(UTC)
        for condition_id in list(self._positions_by_condition):
            try:
                await self._check_condition(condition_id)
            except Exception:  # noqa: BLE001
                logger.exception(
                    "PositionResolver: _check_condition failed for {}; will retry next tick",
                    condition_id,
                )
        logger.debug(
            "PositionResolver: poll complete ({} condition(s))",
            len(self._positions_by_condition),
        )

    # ------------------------------------------------------------------
    # Decision logic (PR 4)
    # ------------------------------------------------------------------

    async def _check_condition(self, condition_id: str) -> None:
        """Look up *condition_id* on Gamma and act on the result.

        Four outcomes:

        1. Market not closed (Gamma says ``closed=False``): no-op.
        2. Market closed with a winning outcome: call
           :meth:`_check_position` for every open position on this
           market.
        3. Market closed without a determinable winner
           (``invalid=True`` or ``winning_outcome=None``): emit
           :attr:`EventType.POSITION_RESOLUTION_UNKNOWN` (once per
           condition) and leave the positions open for operator
           review.
        4. Market not in Gamma's index at all
           (``MarketResolution.not_found=True``): increment the
           per-condition not-found streak. After
           :attr:`_not_found_threshold` consecutive not-found
           polls the resolver emits
           :attr:`EventType.POSITION_RESOLUTION_UNKNOWN` with
           ``reason="not_found"`` and leaves the position open.
           The streak resets if the market reappears on a
           subsequent poll.

        A ``None`` return from ``gamma.get_market`` (HTTP / parse
        failure) is logged and skipped; the next poll retries.
        """
        market_resolution = self._gamma.get_market(condition_id)
        if market_resolution is None:
            logger.warning("PositionResolver: gamma.get_market returned None for {}", condition_id)
            return

        # Terminal case 4: market removed from Gamma. The condition
        # is in the watch list (we own positions on it) but Gamma
        # has no record of it. Treat as a stuck state after a
        # couple of consecutive not-found polls so a single transient
        # reindex does not produce a false alert.
        if market_resolution.not_found:
            self._not_found_streak[condition_id] = self._not_found_streak.get(condition_id, 0) + 1
            streak = self._not_found_streak[condition_id]
            if streak >= self._not_found_threshold and condition_id not in self._unknown_emitted:
                self._unknown_emitted.add(condition_id)
                logger.warning(
                    "PositionResolver: condition {} not found on Gamma after {} "
                    "consecutive polls; emitting RESOLUTION_UNKNOWN for operator review",
                    condition_id,
                    streak,
                )
                for pos in self._positions_by_condition.get(condition_id, []):
                    self._bus.emit(
                        EventType.POSITION_RESOLUTION_UNKNOWN,
                        {
                            "position_id": pos.id,
                            "run_id": pos.run_id,
                            "condition_id": condition_id,
                            "reason": "not_found",
                            "consecutive_not_found_polls": streak,
                        },
                    )
            return

        # Market is back in Gamma's index — reset the streak so a
        # future re-removal starts counting from zero.
        self._not_found_streak.pop(condition_id, None)

        if not market_resolution.closed:
            return  # not yet resolved; nothing to do

        if market_resolution.winning_outcome is None:
            # Closed but no determinable winner (UMA dispute, oracle
            # void, ambiguous price). Emit POSITION_RESOLUTION_UNKNOWN
            # once per condition so the operator is alerted; leave
            # positions open. PR 6 will add the Telegram notifier.
            if condition_id in self._unknown_emitted:
                return
            self._unknown_emitted.add(condition_id)
            logger.warning(
                "PositionResolver: market {} closed but no winning outcome "
                "(invalid={}); leaving positions open for review",
                condition_id,
                market_resolution.invalid,
            )
            for pos in self._positions_by_condition.get(condition_id, []):
                self._bus.emit(
                    EventType.POSITION_RESOLUTION_UNKNOWN,
                    {
                        "position_id": pos.id,
                        "run_id": pos.run_id,
                        "condition_id": condition_id,
                        "reason": "invalid" if market_resolution.invalid else "no_winning_outcome",
                        "market_resolution": market_resolution,
                    },
                )
            return

        # Happy path: market resolved, winning outcome known.
        # Clear any prior UNKNOWN for this condition.
        self._unknown_emitted.discard(condition_id)
        positions = self._positions_by_condition.get(condition_id, [])
        for pos in positions:
            await self._check_position(pos, market_resolution)

    async def _check_position(
        self,
        position: Position,
        market_resolution: MarketResolution,
    ) -> None:
        """Resolve a single position against a known market resolution.

        Idempotent: re-running on an already-resolved position is a
        no-op (the ``position.status`` check at the top short-
        circuits). For each still-open leg whose ``direction`` is
        the winning outcome, marks it won with ``payout_usdc =
        leg.shares`` (1 winning token = $1 USDC). For each
        still-open leg whose ``direction`` is the losing side,
        marks it lost with ``payout_usdc = 0``.

        After all legs are written, calls :meth:`PositionCrud.maybe_close`
        to update the position aggregate and emits the
        :attr:`EventType.POSITION_RESOLVED` + :attr:`EventType.POSITION_CLOSED`
        bus events.

        The entire resolve flow is wrapped in a Redis-backed
        per-position lock (when ``redis`` was provided to the
        constructor) so the
        :class:`~weather_forecast.services.trading_service.TradingService`
        cannot race the resolver on the same parent row — the
        legacy "UPDATE legs then UPDATE positions" dance forms a
        deadlock cycle on PostgreSQL when both writers hold the
        parent's FK lock in opposite orders. The lock is held
        across the leg writes and the on-chain redeem pass.

        Args:
            position: The position to finalise.
            market_resolution: The Gamma-sourced resolution for the
                market this position is on. ``winning_outcome`` must
                be set (the caller checks before calling).
        """
        if position.status != "open":
            # Idempotency: already resolved (or never opened).
            return

        winning = market_resolution.winning_outcome
        assert winning is not None  # invariant: caller checks

        open_legs: list[PositionLeg] = [leg for leg in position.legs if leg.status == "open"]
        if not open_legs:
            return

        # Acquire the per-position lock so the trading service
        # cannot race the resolver on the same parent row.
        lock: PositionLock | None = None
        if self._redis is not None:
            try:
                lock = await position_lock.acquire(self._redis, position.id)
            except position_lock.LockError:
                logger.warning(
                    "PositionResolver: lock for position {} held by another writer; "
                    "skipping resolve on this tick (will retry)",
                    position.id,
                )
                return
        try:
            # Decide per-leg outcomes and persist.
            total_payout = 0.0
            any_leg_resolved = False
            # Track winning legs separately for the on-chain redeem
            # pass (after all DB writes, so a redeem failure doesn't
            # leave the DB in an inconsistent state).
            winning_legs: list[PositionLeg] = []
            for leg in open_legs:
                if leg.condition_id != market_resolution.condition_id:
                    # Multi-leg position with a leg on a different market;
                    # that leg is resolved by a separate _check_position
                    # call (one per market in the watch list).
                    continue
                if leg.direction == winning:
                    outcome: Literal["won", "lost"] = "won"
                    payout = float(leg.shares)
                    winning_legs.append(leg)
                else:
                    outcome = "lost"
                    payout = 0.0
                # A leg without an exchange order id was opened in
                # DRY_RUN, so it is simulated whatever its outcome. The
                # redeem pass may additionally mark a live winner
                # simulated when its on-chain transfer was mocked.
                await self._write_leg_resolution(
                    leg.id, outcome, payout, simulated=_is_paper_leg(leg)
                )
                total_payout += payout
                any_leg_resolved = True

            # On-chain redeem pass (winning legs only). Runs after all
            # leg writes so a redeem failure doesn't roll back the DB.
            # Each leg's ``simulated`` flag is set to the redeemer
            # result's ``simulated`` field; on retry exhaustion the leg
            # is left with ``simulated=False`` (real) and
            # POSITION_REDEEM_FAILED is emitted.
            for leg in winning_legs:
                await self._redeem_leg(leg)

            if not any_leg_resolved:
                # No leg on this position was tied to the resolved
                # market (defensive — the watch list should map
                # condition_id -> only positions that have a leg on it,
                # but a multi-market position could have one leg on this
                # market and one on another; the other leg is processed
                # by a separate call).
                return

            # Update the position aggregate and emit events.
            try:
                await self._maybe_close_position(position.id, reason=CloseReason.RESOLUTION)
            except Exception:
                logger.exception(
                    "PositionResolver: maybe_close failed for position {}", position.id
                )
                return

            # Reload the position so we emit the post-resolution
            # ``resolution_outcome`` aggregate (won / lost / mixed) on
            # the event payload.
            try:
                reloaded = await self._reload_position(position.id)
            except Exception:
                logger.exception(
                    "PositionResolver: reload failed for position {}; emitting with stale aggregate",
                    position.id,
                )
                reloaded = None
            updated = reloaded if reloaded is not None else position

            # ``updated.resolution_outcome`` is the @property aggregate
            # over its legs. If the resolver has resolved only some of
            # a multi-leg position's markets so far, this can be
            # ``mixed`` or ``None`` — we emit it as-is so the notifier
            # (PR 6) can render the partial state. The final emit
            # happens after the last market resolves.
            outcome_aggregate: str = updated.resolution_outcome or "mixed"
            # Derive per-leg context for the notification: the first
            # resolved leg's direction is the "bet" side, and the
            # market_question gives the operator the human-readable
            # condition (e.g. "Will London reach 22 °C on July 15?").
            bet_direction = open_legs[0].direction if open_legs else None
            market_question = next(
                (leg.market_question for leg in open_legs if leg.market_question), None
            )
            event = PositionResolutionEvent(
                position_id=updated.id,
                run_id=updated.run_id,
                condition_id=market_resolution.condition_id,
                outcome=outcome_aggregate,  # type: ignore[arg-type]
                payout_usdc=float(updated.resolution_payout_usdc),
                resolved_at=datetime.now(UTC),
                winning_outcome=market_resolution.winning_outcome,
                bet_direction=bet_direction,
                market_question=market_question,
                net_pnl_usdc=updated.net_pnl,
            )
            self._bus.emit(EventType.POSITION_RESOLVED, event.model_dump())
            # Re-emit under POSITION_CLOSED so the monitor (and this
            # resolver) refresh their watch lists and drop the WS /
            # poll work for the resolved position. The token_id /
            # condition_id in the payload are the resolved market's;
            # both services ignore the payload and reload from the DB.
            self._bus.emit(
                EventType.POSITION_CLOSED,
                {
                    "position_id": updated.id,
                    "token_id": open_legs[0].token_id if open_legs else "",
                    "condition_id": market_resolution.condition_id,
                    "reason": CloseReason.RESOLUTION.value,
                },
            )
            logger.info(
                "PositionResolver: position {} resolved (outcome={}, payout=${:.2f} USDC)",
                updated.id,
                event.outcome,
                event.payout_usdc,
            )
        finally:
            if lock is not None:
                await lock.release()

    # ------------------------------------------------------------------
    # DB write helpers (kept private so the resolver owns the path)
    # ------------------------------------------------------------------

    async def _write_leg_resolution(
        self,
        leg_id: int,
        outcome: Literal["won", "lost"],
        payout_usdc: float,
        *,
        simulated: bool = False,
    ) -> None:
        """Persist one leg's resolution outcome.

        Wraps :meth:`PositionCrud.mark_resolved_leg` with a fresh
        connection. On failure the exception propagates to
        :meth:`_check_position` which logs and bails.

        Args:
            leg_id: The leg's row id.
            outcome: ``"won"`` or ``"lost"``.
            payout_usdc: The realized USDC payout.
            simulated: When ``True``, the leg's ``simulated`` column
                is set to 1. Used by the redeem pass to record
                whether the on-chain transfer was real or
                simulated.
        """
        async with async_connection.db_connection(self._postgres) as conn:
            crud = PositionCrud(conn)
            await crud.mark_resolved_leg(leg_id, outcome, payout_usdc, simulated=simulated)
            await conn.commit()

    async def _redeem_leg(self, leg: PositionLeg) -> None:
        """Redeem a winning leg's tokens on-chain, with retry + fallback.

        Flow:
        1. If no redeemer is configured (constructor ``redeemer=None``),
           log a skip and return. The leg is already marked ``won`` in
           the DB; the operator is expected to wire a redeemer for
           production use.
        2. If ``config.redeem_on_resolution`` is ``False``, log a skip
           and return. The leg is still marked ``won`` in the DB.
        3. Otherwise, call ``redeemer.redeem(leg.condition_id, leg.shares)``
           with exponential backoff per
           ``config.redeem_retry_delays``. On success, update the leg's
           ``simulated`` column from the result. CTF ``redeemPositions``
           needs the market ``condition_id`` (0x-hex), not the CLOB
           ERC-1155 ``token_id``.
        4. After all retries exhausted, leave the leg as ``simulated=False``
           (no on-chain action was taken; the leg is still ``won`` from
           the DB's perspective but the USDC transfer is pending),
           log at WARNING, and emit
           :attr:`EventType.POSITION_REDEEM_FAILED`.
        """
        if self._redeemer is None:
            logger.info(
                "PositionResolver: no redeemer configured; leg {} "
                "marked won in DB but on-chain redeem skipped",
                leg.id,
            )
            return
        if not self._config.redeem_on_resolution:
            logger.info(
                "PositionResolver: redeem_on_resolution=false; leg {} "
                "marked won in DB but on-chain redeem skipped",
                leg.id,
            )
            return

        delays = self._config.redeem_retry_delays
        last_error: Exception | None = None
        for attempt, delay in enumerate([0.0, *delays], start=1):
            if delay > 0:
                await asyncio.sleep(delay)
            try:
                result = await self._redeemer.redeem(leg.condition_id, leg.shares)
            except RedeemError as exc:
                last_error = exc
                logger.warning(
                    "PositionResolver: redeem attempt {}/{} failed for leg {}: {}",
                    attempt,
                    len(delays) + 1,
                    leg.id,
                    exc,
                )
                continue
            # Success: update the leg's simulated flag and stop.
            try:
                await self._update_leg_simulated(leg.id, result.simulated or _is_paper_leg(leg))
            except Exception:  # noqa: BLE001
                logger.exception(
                    "PositionResolver: failed to update simulated flag for leg {} "
                    "after successful redeem (tx={})",
                    leg.id,
                    result.tx_hash,
                )
            logger.info(
                "PositionResolver: redeemed leg {} ({} shares, tx={}, simulated={})",
                leg.id,
                leg.shares,
                result.tx_hash,
                result.simulated,
            )
            return

        # All retries exhausted.
        logger.error(
            "PositionResolver: redeem failed for leg {} after {} attempts: {}",
            leg.id,
            len(delays) + 1,
            last_error,
        )
        self._bus.emit(
            EventType.POSITION_REDEEM_FAILED,
            {
                "position_id": leg.position_id,
                "leg_id": leg.id,
                "token_id": leg.token_id,
                "shares": leg.shares,
                "attempts": len(delays) + 1,
                "last_error": str(last_error) if last_error else None,
            },
        )

    async def _maybe_close_position(
        self,
        position_id: int,
        *,
        reason: CloseReason | None = None,
    ) -> None:
        """Call :meth:`PositionCrud.maybe_close` on a fresh connection."""
        async with async_connection.db_connection(self._postgres) as conn:
            crud = PositionCrud(conn)
            await crud.maybe_close(position_id, reason=reason)
            await conn.commit()

    async def _reload_position(self, position_id: int) -> Position | None:
        """Reload a position from the DB (for the post-resolution event payload)."""
        async with async_connection.db_connection(self._postgres) as conn:
            crud = PositionCrud(conn)
            return await crud.get_by_id(position_id)

    async def _update_leg_simulated(self, leg_id: int, simulated: bool) -> None:
        """Update only the ``simulated`` column for an already-closed leg.

        Wraps :meth:`PositionCrud.update_leg_simulated` with a fresh
        connection. Called by :meth:`_redeem_leg` after a successful
        redeem so the leg's ``simulated`` flag reflects whether the
        on-chain transfer was real (0) or simulated (1).
        """
        async with async_connection.db_connection(self._postgres) as conn:
            crud = PositionCrud(conn)
            await crud.update_leg_simulated(leg_id, simulated)
            await conn.commit()


__all__ = ["PositionResolverService", "PositionResolverState", "ResolverConfig"]


def _unused_marker(_x: Any) -> None:  # pragma: no cover
    """Keeps the ``Any`` import alive for ruff's TCH check.

    The :class:`Any` import above is intentional (the type checker
    can use it as the boundary for ``dict[str, Any]``-style
    annotations via TYPE_CHECKING), but ruff's TC rules can flag
    an unused import. This no-op function guarantees a single
    reference site.
    """
    return None
