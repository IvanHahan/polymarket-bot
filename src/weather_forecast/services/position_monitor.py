"""WebSocket price monitor as a Service (T-049, T-052, T-059).

The bot's long-lived price monitor: subscribes to the Polymarket CLOB
WebSocket for the open positions, and emits a ``position_exit`` event
via the :class:`EventBus` when a position's legs collectively hit the
take-profit or stop-loss threshold.

Lifecycle
---------
The service is always-on once started (``ServiceStatus.RUNNING``). It
owns both the event-bus subscription that reloads the watch list and
the WebSocket sub-task that only runs while positions exist:

- :meth:`start` subscribes to ``position_opened`` /
  ``position_closed``, performs an initial DB refresh, and marks
  ``RUNNING``. The WebSocket is a **sub-task** gated by the watch
  list; empty → :attr:`PositionMonitorState.WAITING_FOR_POSITIONS`,
  non-empty → :attr:`PositionMonitorState.MONITORING_POSITIONS`.
- :meth:`refresh` reloads open positions from the DB, rebuilds the
  watch list, and starts/stops the WS sub-task. A DB error is
  caught and logged — the monitor keeps its existing watch list and
  operational state.
- When a tick trips an exit, ``_handle_message`` emits
  ``position_exit`` on the bus and pops the position inline
  (prevents repeat signals); the next ``refresh`` realigns the
  watch list with the DB.
- :meth:`stop` unsubscribes from the bus, cancels the WS sub-task,
  and marks stopped.

Multi-leg (T-059)
-----------------
A position contains one or more :class:`PositionLeg` rows. The
monitor subscribes to every leg's ``token_id`` (the CLOB market
channel keys subscriptions by ``assets_ids`` — the Polymarket
token IDs, not condition IDs). On each tick the monitor updates
the matching leg's ``current_price`` and evaluates the position's
exit conditions:

- **Take-profit** fires when every open leg has crossed its price
  target AND the position's aggregate net P&L (after estimated
  close fees) is positive.
- **Stop-loss** fires when any open leg has crossed its stop-loss
  threshold. Stop-loss is price-only (cut losses fast).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from enum import StrEnum
from typing import TYPE_CHECKING, Any

import websockets
from loguru import logger
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict
from websockets.exceptions import ConnectionClosed

from weather_forecast.db import async_connection
from weather_forecast.db.position_crud import PositionCrud
from weather_forecast.engine.pricing import mark_from_book_side_levels, mark_from_top_of_book
from weather_forecast.events import EventType, Listener, get_bus
from weather_forecast.models.position import CloseReason, Position, PositionLeg
from weather_forecast.services.pnl_cache import PnlCache
from weather_forecast.services.service import Service, ServiceStatus

if TYPE_CHECKING:
    from weather_forecast.services.postgres_service import PostgresService


class PositionMonitorState(StrEnum):
    """Operational states for :class:`PositionMonitorService`.

    Layered on top of the fixed :class:`ServiceStatus` lifecycle:
    the service stays ``RUNNING`` once started; these values describe
    whether the WebSocket is idle or actively monitoring positions.
    """

    WAITING_FOR_POSITIONS = "waiting_for_positions"
    MONITORING_POSITIONS = "monitoring_positions"


# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------


class PriceMonitorConfig(BaseSettings):
    """Configuration for the WebSocket price monitor service.

    The deltas are the fallback values used when (re)building the watch
    list from the DB — the DB row carries no per-position exit config
    (positions are written with the configured default deltas).

    Attributes:
        price_target_delta: The price improvement required to trigger
            a take-profit exit signal (default 0.20). Ignored when
            ``hold_to_resolution`` is ``True``.
        stop_loss_delta: The adverse price move that triggers
            a stop-loss exit signal (default 0.20). Ignored when
            ``hold_to_resolution`` is ``True``.
        hold_to_resolution: When ``True``, never emit take-profit or
            stop-loss closes — positions stay open until Polymarket
            resolution (or a manual operator close). Mark prices are
            still updated for live P&L display.
    """

    model_config = SettingsConfigDict(extra="ignore", env_prefix="PRICE_MONITOR__")

    price_target_delta: float = Field(default=0.20, ge=0.0, le=1.0)
    stop_loss_delta: float = Field(default=0.20, ge=0.0, le=1.0)
    hold_to_resolution: bool = True


# Polymarket CLOB WebSocket endpoint
_CLOB_WS_URL = "wss://ws-subscriptions-clob.polymarket.com/ws/market"

# Reconnection settings (exponential backoff)
_INITIAL_BACKOFF_SECONDS = 1.0
_MAX_BACKOFF_SECONDS = 60.0
_BACKOFF_MULTIPLIER = 2.0

# Heartbeat (PING) interval, seconds. The CLOB docs require a PING at
# least every 10s on the market channel or the server closes the
# connection. 10s matches the docs exactly; the previous 30s likely
# caused the recurring "no close frame received" disconnects.
_WS_PING_INTERVAL_SECONDS = 10
_WS_PING_TIMEOUT_SECONDS = 10

# Initial subscribe message base. The current CLOB WS protocol uses
# ``type=market`` plus ``assets_ids`` (token IDs, NOT condition IDs) and
# ``custom_feature_enabled=true`` to receive ``best_bid_ask`` /
# ``new_market`` / ``market_resolved`` events. The legacy
# ``channel: live_activity`` / ``market: <condition_id>`` template the
# bot used to send was silently rejected by the server (T-049 protocol
# drift), so the monitor received zero events for every position. See
# https://docs.polymarket.com/developers/CLOB/websocket/wss-overview
_SUBSCRIBE_BASE: dict[str, Any] = {
    "type": "market",
    "custom_feature_enabled": True,
}


def _build_subscribe_msg(token_ids: list[str]) -> str:
    """Build the initial subscribe message for the given tokens.

    The CLOB accepts one subscribe with an ``assets_ids`` array covering
    every token we care about. The current watch list is re-sent on
    every reconnect, so this is the only subscribe shape we need.
    """
    return json.dumps({**_SUBSCRIBE_BASE, "assets_ids": list(token_ids)})


# ---------------------------------------------------------------------------
# Public model types
# ---------------------------------------------------------------------------


class ExitSignal:
    """An exit signal emitted when a price target or stop loss is hit.

    Attributes:
        token_id: The Polymarket token ID that triggered the signal
            (the leg's token, not the position's).
        condition_id: The market condition ID.
        position_id: The position row ID.
        leg_id: The leg row ID that triggered the signal.
        entry_price: The price at which the leg was entered.
        current_price: The current market price (the leg's tick).
        target_delta: The price move that triggered the signal.
        direction: ``"YES"`` or ``"NO"`` — the leg's direction.
        reason: CloseReason.
    """

    def __init__(
        self,
        token_id: str,
        condition_id: str,
        position_id: int,
        leg_id: int,
        entry_price: float,
        current_price: float,
        target_delta: float,
        direction: str,
        reason: CloseReason,
    ) -> None:
        self.token_id = token_id
        self.condition_id = condition_id
        self.position_id = position_id
        self.leg_id = leg_id
        self.entry_price = entry_price
        self.current_price = current_price
        self.target_delta = target_delta
        self.direction = direction
        self.reason = reason


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _leg_gross_pnl(leg: PositionLeg, current_price: float) -> float:
    """Compute the gross (pre-fee) mark-to-market P&L for a leg.

    Money-only: no persisted token count. ``entry_price`` and
    ``current_price`` are always the *traded token's own* price
    (YES or NO — whichever ``leg.token_id`` refers to), so profit is
    simply "worth more now than what was paid", the same formula for
    either direction. (Fixed 2026-07-09: a prior NO-direction special
    case computed the negative of this, inverting P&L for every NO
    leg — see the 2026-07-09 false stop-loss incident.)
    """
    if leg.entry_price <= 0:
        return 0.0
    return leg.cost_usdc * (current_price / leg.entry_price - 1.0)


def _position_estimated_net_pnl(position: Position) -> float | None:
    """Compute the estimated net P&L if all open legs were closed now.

    Delegates to :attr:`Position.net_pnl` — fee-aware for open legs
    (paid fees plus the projected close-order fee). Returns ``None``
    if any leg is missing a mark price.
    """
    return position.net_pnl


def _should_take_profit(position: Position) -> bool:
    """Check whether a position warrants a take-profit signal.

    Two checks, both must pass:

    1. **Price target** — for every open leg, the leg's current price
       has crossed ``entry + target_delta``.
    2. **Net P&L is positive** — the position's aggregate estimated
       net P&L (after estimated close fees) is positive.

    The same price-target direction applies to YES and NO legs alike:
    ``entry_price``/``current_price`` are always the *traded token's
    own* price (fetched via that leg's specific ``token_id``), so
    "the price rose above entry" is the profitable direction for
    either side — there is no direction-dependent sign flip. (Fixed
    2026-07-09 alongside the P&L sign fix: a prior NO-direction
    special case checked ``price <= entry - target_delta`` — i.e.
    treated a *falling* NO price as the profit-taking signal, the
    same inverted assumption as the P&L bug. See the 2026-07-09
    false stop-loss incident.)

    The fee-aware check is skipped for legs without a fee_rate
    (pre-fee-tracking); the existing price-target behavior is
    preserved for those.
    """
    for leg in position.open_legs:
        price = leg.current_price
        if price is None:
            return False
        if price < leg.entry_price + position.target_delta:
            return False
    net_pnl = _position_estimated_net_pnl(position)
    return net_pnl is not None and net_pnl > 0


def _should_stop_loss(position: Position) -> PositionLeg | None:
    """Check whether any open leg has crossed its stop-loss threshold.

    Returns the first crossing leg (or None). Stop-loss is
    price-only — we cut losses fast, we do not wait for fees to
    "recover". The threshold (``price <= entry - stop_loss_delta``)
    applies identically to YES and NO legs — see :func:`_should_take_profit`
    for why direction doesn't flip the comparison.
    """
    for leg in position.open_legs:
        price = leg.current_price
        if price is None:
            continue
        if price <= leg.entry_price - position.stop_loss_delta:
            return leg
    return None


# ---------------------------------------------------------------------------
# Service
# ---------------------------------------------------------------------------


class PositionMonitorService(Service):
    """WebSocket-based price monitor for open positions.

    Lifecycle
    ---------
    :meth:`start` always marks the service ``RUNNING``, subscribes to
    position bus events, and performs an initial watch-list refresh.
    The WebSocket sub-task is gated by the watch list; the service
    publishes :class:`PositionMonitorState` via
    :attr:`~Service.operational_state` to distinguish idle vs active
    monitoring.

    :meth:`refresh` reloads the watch list from the DB and starts or
    stops the WS sub-task when the existence of positions changes.
    On DB error the existing watch list and operational state are kept.

    ``start`` / ``stop`` override the base class directly (the monitor
    manages its own sub-task rather than a long-running ``_run``).
    """

    def __init__(
        self,
        config: PriceMonitorConfig,
        *,
        pnl_cache: PnlCache | None = None,
        postgres: PostgresService | None = None,
    ) -> None:
        super().__init__("price_monitor", "WebSocket Price Monitor")
        self._config = config
        self._positions: dict[int, Position] = {}
        self._bus = get_bus()
        self._listeners: list[Listener] = []
        self._ws: Any | None = None
        self._ws_task: asyncio.Task[None] | None = None
        self._pending_price_persists: dict[int, asyncio.Task[None]] = {}
        # The cache the monitor writes the live midpoint into on
        # every WS tick. ``None`` in unit tests that don't care
        # about the PnL side effect; the monitor then falls back
        # to a no-op (no write at all, not even a DB write — the
        # DB column for ``current_price`` is no longer touched
        # here, the trading service writes ``exit_price`` on close).
        self._pnl_cache = pnl_cache
        # The shared PostgresService, passed to db_connection() by
        # _load_and_rebuild. None in unit tests and for the sqlite
        # dev/test path — falls back to the un-pooled connect-per-call
        # path.
        self._postgres = postgres

    # ------------------------------------------------------------------
    # Lifecycle (overrides the base class — see ADR-008)
    # ------------------------------------------------------------------

    async def start(self) -> None:
        """Start the monitor: subscribe to bus events and refresh once."""
        if self._status in (ServiceStatus.RUNNING, ServiceStatus.STARTING):
            return
        self._mark_starting()
        self._bus.set_loop()
        self._listeners = [
            self._bus.add_listener(
                "Position Monitor", EventType.POSITION_OPENED, self._on_position_change
            ),
            self._bus.add_listener(
                "Position Monitor", EventType.POSITION_CLOSED, self._on_position_change
            ),
        ]
        await self.refresh()
        self._mark_running()
        logger.info(
            "PositionMonitor: started ({} position(s), state={}, hold_to_resolution={})",
            len(self._positions),
            self.operational_state,
            self._config.hold_to_resolution,
        )

    async def stop(self) -> None:
        """Stop the monitor: unsubscribe, stop WS, mark stopped."""
        if self._status in (ServiceStatus.STOPPED, ServiceStatus.PAUSED):
            return
        for listener in self._listeners:
            self._bus.remove_listener(listener)
        self._listeners.clear()
        await self._stop_ws_loop()
        self._mark_stopped()
        logger.info("PositionMonitor: stopped")

    async def _run(self) -> None:  # pragma: no cover
        """Unused — :meth:`start` and :meth:`stop` are overridden directly."""
        raise NotImplementedError

    async def _on_position_change(self, _payload: Any) -> None:
        """Reload the watch list on ``position_opened`` / ``position_closed``.

        The payload is intentionally ignored — a full DB reload is cheap
        and avoids missing cross-position state changes.
        """
        try:
            await self.refresh()
        except Exception:  # noqa: BLE001
            logger.exception("PositionMonitor: refresh() failed on position event")

    async def refresh(self) -> None:
        """Reload the watch list from DB and gate the WS sub-task.

        Called on startup and on every ``position_opened`` /
        ``position_closed`` bus event. Starts the WebSocket when the
        first position appears and stops it when the last disappears.
        On DB error the existing watch list and operational state are
        kept unchanged. The service remains ``RUNNING`` either way.
        """
        await self._load_and_rebuild()
        has_positions = bool(self._positions)

        if has_positions:
            self._start_ws_loop()
            self._set_operational_state(PositionMonitorState.MONITORING_POSITIONS)
            logger.debug(
                "PositionMonitor: monitoring {} position(s)",
                len(self._positions),
            )
        else:
            await self._stop_ws_loop()
            self._set_operational_state(PositionMonitorState.WAITING_FOR_POSITIONS)
            logger.debug("PositionMonitor: waiting for positions")

    # ------------------------------------------------------------------
    # DB loading
    # ------------------------------------------------------------------

    async def _load_and_rebuild(self) -> None:
        """Load open positions from the DB and rebuild the watch list.

        The WebSocket is forced to reconnect after the rebuild so the
        next ``_ws_loop`` iteration subscribes to the freshly-loaded
        token set. The reconnect costs ~1s of latency (one network
        round-trip + the backoff sleep) and only happens on watch-list
        changes (position_opened / position_closed events), which are
        rare — the alternative of per-token dynamic
        subscribe/unsubscribe was not worth the bookkeeping complexity.
        On DB error the existing watch list is kept unchanged.
        """
        try:
            async with async_connection.db_connection(self._postgres) as conn:
                crud = PositionCrud(conn)
                positions = await crud.get_open_positions()
        except Exception:
            logger.exception(
                "PositionMonitor: failed to load positions; keeping current watch list"
            )
            return

        self._positions = {p.id: p for p in positions}
        logger.debug("PositionMonitor: watch list rebuilt ({} position(s))", len(self._positions))

        # Force the WS to close so the loop reconnects and re-subscribes
        # with the fresh watch list. ``await ws.close()`` sends a CLOSE
        # frame; the ``async for`` inside ``_ws_loop`` will then exit
        # with ``ConnectionClosed`` and the reconnect logic kicks in.
        ws = self._ws
        if ws is not None:
            try:
                await ws.close()
            except Exception:
                logger.debug("PositionMonitor: WS close for reconnect failed (loop will retry)")

    @property
    def has_positions(self) -> bool:
        """Whether the watch list is non-empty."""
        return bool(self._positions)

    # ------------------------------------------------------------------
    # WS sub-task management
    # ------------------------------------------------------------------

    def _start_ws_loop(self) -> None:
        """Start the WS sub-task if not already running."""
        if self._ws_task is not None and not self._ws_task.done():
            return
        self._ws_task = asyncio.create_task(self._ws_loop(), name="price_monitor_ws")

    async def _stop_ws_loop(self) -> None:
        """Cancel and await the WS sub-task."""
        if self._ws_task is None:
            return
        task, self._ws_task = self._ws_task, None
        if not task.done():
            task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task

    async def _ws_loop(self) -> None:
        """Connect, subscribe the watch list, listen; reconnect with backoff."""
        backoff = _INITIAL_BACKOFF_SECONDS

        while True:
            try:
                async with websockets.connect(
                    _CLOB_WS_URL,
                    ping_interval=_WS_PING_INTERVAL_SECONDS,
                    ping_timeout=_WS_PING_TIMEOUT_SECONDS,
                ) as ws:
                    self._ws = ws
                    token_ids: set[str] = set()
                    for pos in self._positions.values():
                        for leg in pos.legs:
                            if leg.status == "open":
                                token_ids.add(leg.token_id)
                    if token_ids:
                        await ws.send(_build_subscribe_msg(sorted(token_ids)))
                    backoff = _INITIAL_BACKOFF_SECONDS
                    async for message in ws:
                        await self._handle_message(message)
            except ConnectionClosed as exc:
                logger.warning(
                    "PositionMonitor: WS closed ({}); reconnecting in {:.1f}s",
                    exc,
                    backoff,
                )
            except asyncio.CancelledError:
                logger.info("PositionMonitor: WS loop cancelled; shutting down")
                raise
            except TimeoutError as exc:
                logger.warning(
                    "PositionMonitor: WS connect timed out ({}); reconnecting in {:.1f}s",
                    exc,
                    backoff,
                )
            except OSError as exc:
                logger.warning(
                    "PositionMonitor: WS network error ({}); reconnecting in {:.1f}s",
                    exc,
                    backoff,
                )
            except Exception:
                logger.exception(
                    "PositionMonitor: WS loop error; reconnecting in {:.1f}s",
                    backoff,
                )
            finally:
                self._ws = None

            await asyncio.sleep(backoff)
            backoff = min(backoff * _BACKOFF_MULTIPLIER, _MAX_BACKOFF_SECONDS)

    # ------------------------------------------------------------------
    # Message handling
    # ------------------------------------------------------------------

    async def _handle_message(self, message: str | bytes) -> None:
        """Parse a WebSocket message and check exit conditions.

        When an exit is detected, emits ``position_exit`` on the bus
        and removes the position from the watch list. The
        ``TradingService`` consumes ``position_exit``, closes the
        position, and emits ``position_closed`` — the watcher forwards
        it to :meth:`refresh`, which realigns the watch list with the DB.

        The leg's live midpoint is written to Redis on every tick
        so the operator Telegram UI sees live P&L on refresh. The
        ``position_legs.current_price`` DB column is no longer
        touched by this service — it stays at the entry price for
        open legs and the trading service writes ``exit_price`` on
        close.
        """
        if isinstance(message, bytes):
            try:
                message = message.decode("utf-8")
            except UnicodeDecodeError:
                return
        try:
            data = json.loads(message)
        except json.JSONDecodeError:
            return

        raw_by_asset = _raw_ticks_by_asset(data)
        for asset_id, current_price in _extract_price_updates(data):
            await self._apply_tick(asset_id, current_price, raw_by_asset.get(asset_id))

    async def _apply_tick(self, asset_id: str, current_price: float, raw_tick: Any = None) -> None:
        """Update the matching leg's mark price and check exit conditions.

        ``raw_tick`` is the literal WS fragment (book/price_change/
        best_bid_ask/last_trade_price payload) that produced
        ``current_price`` — diagnostic-only, logged alongside a
        TAKE_PROFIT/STOP_LOSS trigger so a spurious price (e.g. a
        midpoint derived from a near-empty book) can be traced back
        to the exact wire message instead of just the derived number.
        """
        position, leg = self._find_by_token(asset_id)
        if position is None or leg is None:
            return

        # Update the leg's current_price on the in-memory Position.
        # ``PositionLeg`` is a frozen Pydantic model (the persisted
        # state is immutable), so we bypass the freeze with
        # ``object.__setattr__`` — this is the canonical Pydantic
        # idiom for in-place mutation of a frozen model and is safe
        # because the model is local to this service.
        object.__setattr__(leg, "current_price", current_price)

        # Persist to DB so the Telegram Refresh button shows live P&L.
        # Fire-and-forget with a per-leg in-flight guard: skip if the
        # previous write for this leg hasn't completed yet.
        leg_id = leg.id
        if leg_id not in self._pending_price_persists:
            task = asyncio.create_task(self._persist_leg_price(leg_id, current_price))
            self._pending_price_persists[leg_id] = task

            def _on_persist_done(_task: asyncio.Task[None]) -> None:
                self._pending_price_persists.pop(leg_id, None)

            task.add_done_callback(_on_persist_done)

        if self._config.hold_to_resolution:
            return

        if _should_take_profit(position):
            logger.info(
                "PositionMonitor: TAKE_PROFIT signal for position {} leg {} "
                "token={} entry={:.4f} current={:.4f} direction={}",
                position.id,
                leg.id,
                leg.token_id[:8],
                leg.entry_price,
                current_price,
                leg.direction,
            )
            logger.debug(
                "PositionMonitor: raw WS tick behind TAKE_PROFIT for token={}...: {}",
                leg.token_id[:8],
                raw_tick,
            )
            self._on_exit(
                ExitSignal(
                    token_id=leg.token_id,
                    condition_id=leg.condition_id,
                    position_id=position.id,
                    leg_id=leg.id,
                    entry_price=leg.entry_price,
                    current_price=current_price,
                    target_delta=position.target_delta,
                    direction=leg.direction,
                    reason=CloseReason.TAKE_PROFIT,
                )
            )
            self._positions.pop(position.id, None)
        elif (stop_leg := _should_stop_loss(position)) is not None:
            logger.info(
                "PositionMonitor: STOP_LOSS signal for position {} leg {} "
                "token={} entry={:.4f} current={:.4f} direction={}",
                position.id,
                stop_leg.id,
                stop_leg.token_id[:8],
                stop_leg.entry_price,
                current_price,
                stop_leg.direction,
            )
            logger.debug(
                "PositionMonitor: raw WS tick behind STOP_LOSS for token={}...: {}",
                stop_leg.token_id[:8],
                raw_tick,
            )
            self._on_exit(
                ExitSignal(
                    token_id=stop_leg.token_id,
                    condition_id=stop_leg.condition_id,
                    position_id=position.id,
                    leg_id=stop_leg.id,
                    entry_price=stop_leg.entry_price,
                    current_price=current_price,
                    target_delta=position.stop_loss_delta,
                    direction=stop_leg.direction,
                    reason=CloseReason.STOP_LOSS,
                )
            )
            self._positions.pop(position.id, None)

    async def _persist_leg_price(self, leg_id: int, price: float) -> None:
        """Write the leg's live midpoint to Redis (fire-and-forget).

        Replaces the legacy ``position_legs.current_price`` DB
        write. Redis is the live PnL cache; the DB is the system
        of record and is touched only at open (entry price) and
        close (exit price). The operator's ``/refresh`` button
        and the next position-load read the Redis value via
        :class:`~weather_forecast.services.position_enricher.PositionEnricher`.

        No-op when no ``PnlCache`` was injected (unit-test
        path). Errors are swallowed inside ``PnlCache.write``
        — a missed write means the next refresh sees the
        previous value (or the entry price on a fresh
        position), which is acceptable for a best-effort
        fire-and-forget path.
        """
        if self._pnl_cache is not None:
            await self._pnl_cache.write(leg_id, price)

    def _find_by_token(
        self,
        token_id: str,
    ) -> tuple[Position | None, PositionLeg | None]:
        """Find the position + leg whose ``token_id`` matches the tick."""
        for pos in self._positions.values():
            for leg in pos.legs:
                if leg.token_id == token_id:
                    return pos, leg
        return None, None

    def _on_exit(self, signal: ExitSignal) -> None:
        """Emit ``position_close`` on the bus for the ``TradingService``.

        The close handler closes every open leg of the position at a
        freshly-fetched price, so only the ``position_id`` is strictly
        needed. The ``reason`` is preserved so the position aggregate
        can record why the close happened. ``signal_price`` (the tick
        price that satisfied the exit check) is carried along purely
        for diagnostics: the close handler logs the drift between this
        price and the price it actually sells at, which is otherwise
        invisible when the market moves between signal and execution.
        """
        logger.info(
            "PositionMonitor: emitting position_close for position {} "
            "reason={} signal_price={:.4f} entry_price={:.4f}",
            signal.position_id,
            signal.reason.value,
            signal.current_price,
            signal.entry_price,
        )
        self._bus.emit(
            EventType.POSITION_CLOSE,
            {
                "position_id": signal.position_id,
                "reason": signal.reason.value,
                "signal_price": signal.current_price,
            },
        )


def _extract_price_updates(data: Any) -> list[tuple[str, float]]:
    """Extract ``(asset_id, mark_price)`` pairs from any CLOB market event.

    The CLOB market channel carries four event types of interest
    (per the official docs):

    - ``book`` — full order-book snapshot. Sent as a **top-level
      JSON list** (one snapshot per asset). The midpoint is the
      average of the top-of-book bid/ask — the best bid is the
      *highest*-priced entry in ``bids`` and the best ask is the
      *lowest*-priced entry in ``asks``, found by scanning rather
      than assumed from array position 0 (the CLOB has been
      observed sending ``bids`` sorted ascending and ``asks``
      sorted descending, i.e. index 0 is the *worst* level on
      both sides, not the top of book — see the 2026-07-09
      false-exit incident, where this produced a bogus 0.5
      midpoint from averaging the two worst levels). If there are
      no bids but there is an ask side (common for near-zero-probability
      weather markets, which only see offers, not bids), the best ask
      alone (not the mid) is used as the mark; ``last_trade_price`` is
      *not* used here even as a fallback — it can be an arbitrarily
      stale/off-market print. It was observed sending a spurious
      ``0.999`` last-trade print while the live ask book was still
      quoting down to ``0.001``, which falsely tripped take-profit on
      two positions (see the 2026-07-09 stale-last-trade-price
      incident). ``last_trade_price`` is only used as a last resort
      when there is no book data at all (empty ``bids`` and ``asks``).
    - ``price_change`` — per-asset price-level update. A single
      dict with a ``price_changes`` array. Each change carries
      ``best_bid`` and ``best_ask`` directly; the mark is derived
      via :func:`~weather_forecast.engine.pricing.mark_from_top_of_book`
    - ``last_trade_price`` — a trade execution. The trade price is
      the mark (good enough; the next book/price_change will refine
      it).
    - ``best_bid_ask`` — top-of-book update (requires
      ``custom_feature_enabled: true``). Same mark derivation as
      ``price_change`` via :func:`~weather_forecast.engine.pricing.mark_from_top_of_book`.

    Returns a flat list of ``(asset_id, price)`` pairs ready for the
    leg update path. Empty list for unknown shapes.
    """
    if isinstance(data, list):
        out: list[tuple[str, float]] = []
        for item in data:
            out.extend(_extract_price_updates(item))
        return out
    if not isinstance(data, dict):
        return []

    event_type = data.get("event_type") or data.get("type")

    if event_type == "book":
        asset_id = data.get("asset_id")
        if not asset_id:
            return []
        bids = data.get("bids") or []
        asks = data.get("asks") or []
        try:
            last_raw = data.get("last_trade_price")
            last = float(last_raw) if last_raw is not None else None
            mark = mark_from_book_side_levels(bids, asks, last_trade_price=last)
            if mark is not None:
                return [(asset_id, mark)]
            return []
        except (ValueError, TypeError):
            return []

    if event_type == "price_change":
        out = []
        for change in data.get("price_changes") or []:
            asset_id = change.get("asset_id")
            best_bid = change.get("best_bid")
            best_ask = change.get("best_ask")
            if not asset_id or best_bid is None or best_ask is None:
                continue
            try:
                mark = mark_from_top_of_book(float(best_bid), float(best_ask))
            except (ValueError, TypeError):
                continue
            if mark is not None:
                out.append((asset_id, mark))
        return out

    if event_type == "best_bid_ask":
        bba_asset_id = data.get("asset_id")
        bba_bid = data.get("best_bid")
        bba_ask = data.get("best_ask")
        if not bba_asset_id or bba_bid is None or bba_ask is None:
            return []
        try:
            mark = mark_from_top_of_book(float(bba_bid), float(bba_ask))
        except (ValueError, TypeError):
            return []
        if mark is None:
            return []
        return [(bba_asset_id, mark)]

    if event_type == "last_trade_price":
        asset_id = data.get("asset_id")
        price = data.get("price")
        if not asset_id or price is None:
            return []
        try:
            return [(asset_id, float(price))]
        except (ValueError, TypeError):
            return []

    return []


def _raw_ticks_by_asset(data: Any) -> dict[str, Any]:
    """Map each asset_id in a WS message to the raw fragment behind its price.

    Diagnostic helper (mirrors :func:`_extract_price_updates`'s event-type
    dispatch, but keeps the literal payload instead of the derived
    midpoint) — lets :meth:`PositionMonitorService._apply_tick` log the
    exact ``bids``/``asks``/trade data that produced a suspicious tick
    (e.g. a midpoint from a near-empty book) instead of only the number
    that came out of it.
    """
    out: dict[str, Any] = {}
    if isinstance(data, list):
        for item in data:
            out.update(_raw_ticks_by_asset(item))
        return out
    if not isinstance(data, dict):
        return out

    event_type = data.get("event_type") or data.get("type")

    if event_type == "book":
        asset_id = data.get("asset_id")
        if asset_id:
            out[asset_id] = data
    elif event_type == "price_change":
        for change in data.get("price_changes") or []:
            asset_id = change.get("asset_id")
            if asset_id:
                out[asset_id] = change
    elif event_type in ("best_bid_ask", "last_trade_price"):
        asset_id = data.get("asset_id")
        if asset_id:
            out[asset_id] = data

    return out


__all__ = [
    "ExitSignal",
    "PositionMonitorService",
    "PositionMonitorState",
    "PriceMonitorConfig",
    "_extract_price_updates",
    "_should_stop_loss",
    "_should_take_profit",
]
