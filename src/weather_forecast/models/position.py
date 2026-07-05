"""Pydantic models for the trading bot's persisted state.

The bot persists two concepts:

- :class:`Position` — the risk-management unit opened by one strategy
  signal. Carries the aggregate exit config (target_delta,
  stop_loss_delta) and the run that opened it. Holds one or more
  :class:`PositionLeg` rows.
- :class:`PositionLeg` — one token we hold. A single (token_id,
  direction) with its own entry, size, fees, and CLOB order_id. The
  leg's P&L is computed from the leg's current_price; the position's
  P&L is the sum of its legs' P&Ls minus aggregate fees.

Today every position has exactly one leg, but the data model
supports a single position opening multiple token orders (e.g. a
YES+NO lock, a cross-bucket weather bet) without a schema change.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

PositionStatus = Literal["open", "closed"]
LegDirection = Literal["YES", "NO"]


class PositionLeg(BaseModel):
    """One token we hold — a single (token_id, direction) exposure.

    Attributes:
        id: Position leg row id.
        position_id: Foreign key to the aggregate :class:`Position`.
        condition_id: Polymarket condition id (the market this leg is on).
        token_id: Polymarket token id (the YES or NO token of the market).
        direction: ``"YES"`` if this leg holds the YES token, ``"NO"`` if
            it holds the NO token. Determines the P&L sign.
        entry_price: Fill price at open (per share).
        current_price: Latest CLOB midpoint, or ``None`` if not yet fetched.
            Set to ``exit_price`` on close.
        exit_price: Fill price at close, or ``None`` while the leg is open.
        size: Number of shares.
        fee_rate: Polymarket taker fee rate at open time (denormalized
            from the order so the close path can compute the close-leg
            fee). ``None`` for pre-fee-tracking legs.
        fees_paid: Cumulative USDC fees on this leg — open leg at insert
            time, close leg added at close time. ``0.0`` for pre-fee-tracking.
        order_id: CLOB-assigned order id from the open, or ``None`` for
            paper trades / not yet submitted.
        status: ``"open"`` or ``"closed"``. A position with multiple
            legs can have some open and some closed (partial close).
        opened_at: ISO-formatted timestamp string from the DB.
        closed_at: ISO-formatted timestamp string, or ``None`` while open.
    """

    id: int
    position_id: int
    condition_id: str
    token_id: str
    direction: LegDirection
    entry_price: float
    current_price: float | None = None
    exit_price: float | None = None
    size: float
    fee_rate: float | None = None
    fees_paid: float = 0.0
    order_id: str | None = None
    status: PositionStatus = "open"
    opened_at: str
    closed_at: str | None = None

    model_config = {"frozen": True}

    @property
    def mark_price(self) -> float | None:
        """The price to use for P&L: current_price for open, exit_price for closed."""
        if self.status == "closed":
            return self.exit_price
        return self.current_price

    @property
    def gross_pnl(self) -> float | None:
        """The mark-to-market P&L for this leg (signed by direction).

        Returns ``None`` if there is no mark price (no current_price
        for an open leg, no exit_price for a closed leg — the latter
        should not happen in practice but the type permits it).
        Sign convention: positive = profit, negative = loss.
        """
        price = self.mark_price
        if price is None:
            return None
        if self.direction == "YES":
            return (price - self.entry_price) * self.size
        return (self.entry_price - price) * self.size

    @property
    def net_pnl(self) -> float | None:
        """The P&L net of accumulated fees.

        Returns ``None`` if there is no mark price (matches the
        ``gross_pnl`` skip rule). The leg's fees_paid is the cumulative
        open + close fee for this leg.
        """
        gross = self.gross_pnl
        if gross is None:
            return None
        return gross - self.fees_paid


class Position(BaseModel):
    """The risk-management unit opened by one strategy signal.

    A position contains one or more :class:`PositionLeg` rows. The
    position's exit config (``target_delta``, ``stop_loss_delta``)
    applies to the aggregate (sum of leg P&Ls).

    Attributes:
        id: Position row id.
        run_id: UUID of the pipeline run that opened this position
            (every position is opened by exactly one strategy signal).
        status: ``"open"`` if any leg is open, ``"closed"`` if all legs
            are closed. The aggregate is updated by
            :func:`maybe_close_position` after each leg close.
        opened_at: ISO-formatted timestamp string from the DB.
        closed_at: ISO-formatted timestamp string, or ``None`` while open.
        target_delta: Price improvement required (per leg) to trigger
            a take-profit exit signal from the position monitor.
        stop_loss_delta: Adverse price move (per leg) that triggers
            a stop-loss exit signal. Stop-loss is price-only.
        legs: The position's legs, ordered by creation (id ASC). The
            list is empty only for a position whose legs have been
            physically removed — every persisted position has at least
            one leg in normal operation.
    """

    id: int
    run_id: str
    status: PositionStatus = "open"
    opened_at: str
    closed_at: str | None = None
    target_delta: float = 0.20
    stop_loss_delta: float = 0.20
    legs: list[PositionLeg] = Field(default_factory=list)

    model_config = {"frozen": False}  # legs list may be replaced on refresh

    @property
    def total_size(self) -> float:
        """Sum of leg sizes (shares across all legs)."""
        return sum(leg.size for leg in self.legs)

    @property
    def total_fees_paid(self) -> float:
        """Sum of leg fees (USDC) — open + close legs across all legs."""
        return sum(leg.fees_paid for leg in self.legs)

    @property
    def open_legs(self) -> list[PositionLeg]:
        """Legs with status='open'."""
        return [leg for leg in self.legs if leg.status == "open"]

    @property
    def gross_pnl(self) -> float | None:
        """Aggregate gross P&L across all legs.

        Returns ``None`` if any leg is missing a mark price
        (``current_price`` for open, ``exit_price`` for closed). The
        skip rule matches the operator service's aggregate: positions
        with missing marks don't contribute to the headline P&L.
        """
        leg_pnls: list[float] = []
        for leg in self.legs:
            pnl = leg.gross_pnl
            if pnl is None:
                return None
            leg_pnls.append(pnl)
        return sum(leg_pnls)

    @property
    def net_pnl(self) -> float | None:
        """Aggregate net P&L (gross minus total fees), or None if any leg has no mark."""
        gross = self.gross_pnl
        if gross is None:
            return None
        return gross - self.total_fees_paid

    def is_leg_profitable(self, leg: PositionLeg, threshold: float) -> bool:
        """True if a leg is meaningfully in profit per the threshold.

        A YES leg is profitable if its mark price has risen by
        ``threshold`` from entry; a NO leg is profitable if it has
        fallen by ``threshold``. Legs without a mark price are never
        considered profitable.

        The threshold is **price-based**, not P&L-based: the
        Polymarket taker fee comes off the realised P&L on close, not
        off the price move that triggers the take-profit.
        """
        price = leg.mark_price
        if price is None:
            return False
        if leg.direction == "YES":
            return price >= leg.entry_price + threshold
        return price <= leg.entry_price - threshold


__all__ = [
    "LegDirection",
    "Position",
    "PositionLeg",
    "PositionStatus",
]
