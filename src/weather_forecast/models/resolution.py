"""Pydantic models for Polymarket market resolution events (T-061).

These types are the wire format for the
:class:`~weather_forecast.services.position_resolver.PositionResolverService`
and the on-bus payloads it emits. They are kept in their own module —
not in :mod:`weather_forecast.models.position` — because they describe
**Polymarket market resolution semantics**, not the bot's persisted
position state. The :class:`~weather_forecast.models.position.Position`
and :class:`~weather_forecast.models.position.PositionLeg` types carry
the *recorded* outcome; the types here describe the *event* and the
*external market state* that triggered it.

Lifecycle
---------
1. The CLOB market WebSocket emits a price tick at the resolution
   moment (YES ≈ 1.0, NO ≈ 0.0 for the winning side), OR the
   :class:`~weather_forecast.fetcher.gamma.GammaClient` periodic poll
   returns ``closed=True`` for the market. Either trigger flows into
   :meth:`PositionResolverService._check_position` which constructs
   a :class:`MarketResolution` from the external source.
2. The resolver compares ``winning_outcome`` to each open leg's
   direction and writes a per-leg ``resolution_outcome`` via
   :meth:`weather_forecast.db.position_crud.PositionCrud.mark_resolved_leg`.
3. A :class:`PositionResolutionEvent` is built from the aggregated leg
   outcomes and emitted on the bus under :attr:`EventType.POSITION_RESOLVED`.
   The same event is also emitted under :attr:`EventType.POSITION_CLOSED`
   so the position monitor and resolver refresh their watch lists.

Edge cases
----------
- A market may resolve with ``closed=True`` but ``winning_outcome=None``
  (UMA oracle dispute, market voided). This is modelled with
  ``invalid=True`` on :class:`MarketResolution`; the resolver emits
  :attr:`EventType.POSITION_RESOLUTION_UNKNOWN` and leaves the
  position ``open`` for operator review.
- ``clob.redeem`` may fail on a winning leg (RPC, gas, contract revert).
  After all retries the resolver emits
  :attr:`EventType.POSITION_REDEEM_FAILED` so the operator can
  intervene. The DB row is still marked ``resolved_outcome="won"``
  but the actual USDC transfer is pending.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

# The four per-leg outcomes a resolver can write. ``redeem_failed`` is
# a *leg*-level transient state (the leg was identified as a winner
# but the on-chain redeem failed) and is mapped to ``None`` /
# ``won`` for the DB persistence per T-061 plan §7.
ResolutionOutcome = Literal["won", "lost", "invalid", "redeem_failed"]

# The aggregated position-level outcome (mirrors the @property on
# :class:`weather_forecast.models.position.Position`). ``mixed``
# only appears at the position level (e.g. one leg won, one lost
# because the position straddled two markets with opposite outcomes).
PositionResolutionOutcome = Literal["won", "lost", "mixed", "invalid"]

# Polymarket binary market direction — the only outcomes our positions
# can hold. Kept separate from ``weather_forecast.models.position.LegDirection``
# (which is the position-leg representation) because the
# MarketResolution model talks about the *market's* winning side, not
# the leg's held side.
MarketDirection = Literal["YES", "NO"]


class MarketResolution(BaseModel):
    """A Polymarket market's resolution state at a point in time.

    Constructed by the resolver from the CLOB WebSocket (price tick at
    the resolution moment) or the periodic Gamma poll (``closed=True``
    in the market metadata). Carries the minimum data needed to decide
    which of our open positions on this market won and which lost.

    Attributes:
        condition_id: Polymarket market condition id.
        closed: Whether the market has settled (True at the resolution
            moment). The resolver only acts on ``closed=True``.
        winning_outcome: The market's winning side (``"YES"`` or
            ``"NO"``) for a normal binary resolution. ``None`` if the
            market was voided / disputed (``invalid=True``) or if the
            source response did not include this field.
        invalid: True if the market was voided by the UMA oracle
            (dispute, ambiguous outcome, etc.) and no winning side
            will ever be paid out. When True, the resolver emits
            :attr:`EventType.POSITION_RESOLUTION_UNKNOWN` and leaves
            the position ``open``.
        not_found: True when the Gamma API has no record of this
            ``condition_id`` (the market was removed, archived, or
            never existed). Distinct from a transient HTTP error
            (which surfaces as ``None`` from
            :meth:`GammaClient.get_market`); the resolver treats
            this as a terminal "market removed" state and emits
            :attr:`EventType.POSITION_RESOLUTION_UNKNOWN` after
            debouncing consecutive not-found polls. Default ``False``.
        resolved_at: When the market resolved (UTC). ``None`` if the
            source did not include this field (e.g. CLOB WS only sends
            price ticks; the resolution moment is inferred from the
            tick time).
    """

    condition_id: str = Field(min_length=1)
    closed: bool = False
    winning_outcome: MarketDirection | None = None
    invalid: bool = False
    not_found: bool = False
    resolved_at: datetime | None = None

    @field_validator("resolved_at", mode="before")
    @classmethod
    def _parse_resolved_at(cls, value: Any) -> datetime | None:  # noqa: ANN401
        """Parse ISO datetime strings into timezone-aware datetimes."""
        if value is None or isinstance(value, datetime):
            if isinstance(value, datetime) and value.tzinfo is None:
                return value.replace(tzinfo=UTC)
            return value
        if isinstance(value, str):
            cleaned = value.replace("Z", "+00:00")
            dt = datetime.fromisoformat(cleaned)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=UTC)
            return dt
        msg = f"Expected datetime, string, or None, got {type(value).__name__}"
        raise TypeError(msg)

    model_config = {"frozen": True}


class PositionResolutionEvent(BaseModel):
    """Payload for the :attr:`EventType.POSITION_RESOLVED` bus event.

    Carries the aggregated position-level outcome (computed from the
    legs) plus enough context for downstream subscribers (Telegram
    notifier, position monitor cleanup, operator metrics) to render
    the event without re-querying the database.

    Attributes:
        position_id: The :class:`~weather_forecast.models.position.Position`
            row id that was resolved.
        run_id: The pipeline run that opened the position (correlates
            with the strategy invocation that produced it).
        condition_id: The Polymarket market this position resolved
            against. Multi-leg positions on multiple markets will
            receive one event per market that resolved.
        outcome: The aggregated position-level outcome
            (``"won"``, ``"lost"``, ``"mixed"``, or ``"invalid"``).
            Matches :attr:`Position.resolution_outcome` after the
            resolver has written its DB updates.
        payout_usdc: The realized USDC payout summed across all
            resolved legs in this position. ``0.0`` for a loss or
            invalid. Matches :attr:`Position.resolution_payout_usdc`.
            This is redemption cash only — not net profit/loss.
        net_pnl_usdc: Signed net P&L after fees
            (``payout − cost − fees`` via :attr:`Position.net_pnl`).
            Negative on a loss (money spent on the losing side);
            positive when redemption exceeds cost+fees. ``None`` if
            the reloaded position has no mark yet (should not happen
            after :meth:`mark_resolved_leg` stamps exit_price).
        resolved_at: When the resolver finalised the position (UTC).
            The market's resolution time is on the
            :class:`MarketResolution` event, not on the bus payload.
    """

    position_id: int
    run_id: str
    condition_id: str
    outcome: PositionResolutionOutcome
    payout_usdc: float = Field(ge=0.0)
    resolved_at: datetime
    winning_outcome: MarketDirection | None = None
    bet_direction: MarketDirection | None = None
    market_question: str | None = None
    net_pnl_usdc: float | None = None

    @field_validator("resolved_at", mode="before")
    @classmethod
    def _parse_resolved_at(cls, value: Any) -> datetime:  # noqa: ANN401
        """Parse ISO datetime strings into timezone-aware datetimes."""
        if isinstance(value, datetime):
            if value.tzinfo is None:
                return value.replace(tzinfo=UTC)
            return value
        if isinstance(value, str):
            cleaned = value.replace("Z", "+00:00")
            dt = datetime.fromisoformat(cleaned)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=UTC)
            return dt
        msg = f"Expected datetime or string, got {type(value).__name__}"
        raise TypeError(msg)

    model_config = {"frozen": True}


__all__ = [
    "MarketDirection",
    "MarketResolution",
    "PositionResolutionEvent",
    "PositionResolutionOutcome",
    "ResolutionOutcome",
]
