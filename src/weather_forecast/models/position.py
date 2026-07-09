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

import enum
from typing import Any, Literal

from pydantic import BaseModel, Field

from weather_forecast.engine.fees import compute_taker_fee


class CloseReason(enum.StrEnum):
    """Why a position was closed."""

    MANUAL = "manual"
    TAKE_PROFIT = "take_profit"
    STOP_LOSS = "stop_loss"
    RESOLUTION = "resolution"


PositionStatus = Literal["open", "closed"]
LegDirection = Literal["YES", "NO"]


class PositionLeg(BaseModel):
    """One token we hold — a single (token_id, direction) exposure.

    The leg is recorded in **money terms**: ``cost_usdc`` is what we spent
    to open it and ``entry_price`` is the per-share fill price. The number
    of tokens ("shares") is only ever needed at close time to size the
    SELL order, where it is derived as ``cost_usdc / entry_price`` — it is
    not persisted.

    Attributes:
        id: Position leg row id.
        position_id: Foreign key to the aggregate :class:`Position`.
        condition_id: Polymarket condition id (the market this leg is on).
        token_id: Polymarket token id (the YES or NO token of the market).
        direction: ``"YES"`` if this leg holds the YES token, ``"NO"`` if
            it holds the NO token. Identifies which token was traded
            (and hence which token's price ``entry_price``/
            ``current_price``/``exit_price`` refer to) — it does
            *not* flip the P&L sign; see :attr:`gross_pnl`.
        entry_price: Fill price at open (per share).
        current_price: Latest CLOB midpoint, or ``None`` if not yet fetched.
            Set to ``exit_price`` on close.
        exit_price: Fill price at close, or ``None`` while the leg is open.
        cost_usdc: USDC spent to open this leg. P&L is derived from this
            and the entry/mark prices (no persisted share count).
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
        resolution_outcome: Set by the resolver when a market resolves.
        payout_usdc: Realized payout from token redemption (resolver only).
        simulated: Whether the on-chain redeem was simulated.
        market_question: The Gamma market question text (event title),
            e.g. "Will the temperature in London reach at least 18°C on
            2025-07-15?". ``None`` for legs opened before this field was
            added to the schema.
    """

    id: int
    position_id: int
    condition_id: str
    token_id: str
    direction: LegDirection
    entry_price: float
    current_price: float | None = None
    exit_price: float | None = None
    cost_usdc: float
    # Number of tokens held (the SELL amount). Set from the open fill
    # (``OrderResult.filled_amount``) when the exchange reports it;
    # otherwise estimated as ``cost_usdc / entry_price`` in dry-run.
    shares: float
    fee_rate: float | None = None
    fees_paid: float = 0.0
    order_id: str | None = None
    status: PositionStatus = "open"
    opened_at: str
    closed_at: str | None = None
    resolution_outcome: Literal["won", "lost", "invalid"] | None = None
    payout_usdc: float | None = None
    simulated: bool = False
    market_question: str | None = None

    model_config = {"frozen": True}

    @property
    def mark_price(self) -> float | None:
        """The price to use for P&L: current_price for open, exit_price for closed."""
        if self.status == "closed":
            return self.exit_price
        return self.current_price

    @property
    def gross_pnl(self) -> float | None:
        """The mark-to-market P&L for this leg.

        Computed purely from money and prices — no persisted share count::

            gross = cost_usdc * (mark / entry - 1)

        This holds for **both** YES and NO legs: ``entry_price`` and
        ``mark_price`` are always the *traded token's own* price
        (fetched via that leg's specific ``token_id``, whichever side
        it is), so profit is simply "worth more now than what was
        paid" regardless of direction — a NO leg does not profit when
        its own price falls any more than a YES leg would. (Fixed
        2026-07-09: the NO branch previously used
        ``cost_usdc * (1 - mark / entry)``, which is the exact
        negative of the real cash P&L for a buy-then-resell of the
        same token — see the 2026-07-09 false stop-loss incident,
        where a real ~$24.71 loss was reported as a +$16.96 "profit".)

        Returns ``None`` if there is no mark price or the entry price is
        non-positive. Sign convention: positive = profit, negative = loss.
        """
        price = self.mark_price
        if price is None or self.entry_price <= 0:
            return None
        return self.cost_usdc * (price / self.entry_price - 1.0)

    @property
    def net_pnl(self) -> float | None:
        """The P&L this leg would realize if closed right now, net of every fee.

        For a **closed** leg, ``fees_paid`` already holds the real
        open + close fee, so ``net = gross - fees_paid`` is exact.

        For an **open** leg, ``fees_paid`` only holds the entry fee —
        the close-order taker fee hasn't been charged yet. This
        property also subtracts that fee, estimated at the current
        mark via :func:`~weather_forecast.engine.fees.compute_taker_fee`
        (skipped for pre-fee-tracking legs, ``fee_rate is None``), so
        ``net_pnl`` always answers "what would I actually pocket if I
        closed this leg right now" rather than "paper gain minus fees
        paid so far" — a leg can show a positive gross/paper gain yet
        still be a net loss once the pending close fee is counted.

        This is the single source of truth for fee-aware P&L; callers
        that need "would closing now actually make money" (the
        take-profit check, the "close profitable" filter, the
        statistics view's unrealized P&L) all read this property
        instead of re-deriving their own fee estimate.

        Returns ``None`` if there is no mark price (matches the
        ``gross_pnl`` skip rule).
        """
        price = self.mark_price
        gross = self.gross_pnl
        if price is None or gross is None:
            return None
        net = gross - self.fees_paid
        if self.status == "open" and self.fee_rate is not None:
            net -= compute_taker_fee(self.shares, price, self.fee_rate)
        return net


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
        close_reason: Why the position was closed (``None`` while open).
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
    close_reason: CloseReason | None = None
    target_delta: float = 0.20
    stop_loss_delta: float = 0.20
    legs: list[PositionLeg] = Field(default_factory=list)

    model_config = {"frozen": False}  # legs list may be replaced on refresh

    @classmethod
    def from_db_rows(
        cls,
        position_row: dict[str, Any],
        leg_rows: list[dict[str, Any]],
    ) -> Position:
        """Build a :class:`Position` from an aggregate row + its leg rows.

        The single entry point for constructing a Position from the DB;
        the trading service, the operator service, and the position
        monitor all use this so there is exactly one loader.
        """
        legs = [
            PositionLeg(
                id=int(lr["id"]),
                position_id=int(lr["position_id"]),
                condition_id=str(lr["condition_id"]),
                token_id=str(lr["token_id"]),
                direction=lr["direction"],
                entry_price=float(lr["entry_price"]),
                current_price=(
                    float(lr["current_price"]) if lr.get("current_price") is not None else None
                ),
                exit_price=(float(lr["exit_price"]) if lr.get("exit_price") is not None else None),
                cost_usdc=float(lr["cost_usdc"]),
                shares=float(lr["shares"]),
                fee_rate=float(lr["fee_rate"]) if lr.get("fee_rate") is not None else None,
                fees_paid=float(lr.get("fees_paid") or 0.0),
                order_id=lr.get("order_id"),
                status=lr.get("status", "open"),
                opened_at=str(lr["opened_at"]),
                closed_at=(str(lr["closed_at"]) if lr.get("closed_at") is not None else None),
                resolution_outcome=(
                    lr.get("resolution_outcome")
                    if lr.get("resolution_outcome") in ("won", "lost", "invalid")
                    else None
                ),
                payout_usdc=(
                    float(lr["payout_usdc"]) if lr.get("payout_usdc") is not None else None
                ),
                simulated=bool(lr.get("simulated", 0)),
                market_question=lr.get("market_question"),
            )
            for lr in leg_rows
        ]
        return cls(
            id=int(position_row["id"]),
            run_id=str(position_row["run_id"]),
            status=position_row.get("status", "open"),
            opened_at=str(position_row["opened_at"]),
            closed_at=(
                str(position_row["closed_at"])
                if position_row.get("closed_at") is not None
                else None
            ),
            close_reason=(
                position_row["close_reason"]
                if position_row.get("close_reason")
                in (
                    CloseReason.MANUAL,
                    CloseReason.TAKE_PROFIT,
                    CloseReason.STOP_LOSS,
                    CloseReason.RESOLUTION,
                )
                else None
            ),
            target_delta=float(position_row.get("target_delta") or 0.20),
            stop_loss_delta=float(position_row.get("stop_loss_delta") or 0.20),
            legs=legs,
        )

    @property
    def total_cost(self) -> float:
        """Total USDC deployed across all legs (sum of ``cost_usdc``)."""
        return sum(leg.cost_usdc for leg in self.legs)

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
        """Aggregate net P&L — sum of each leg's :attr:`PositionLeg.net_pnl`.

        Fee-aware for open legs (includes the projected close fee, not
        just fees paid so far — see :attr:`PositionLeg.net_pnl`).
        ``None`` if any leg has no mark price, matching :attr:`gross_pnl`.
        """
        leg_pnls: list[float] = []
        for leg in self.legs:
            pnl = leg.net_pnl
            if pnl is None:
                return None
            leg_pnls.append(pnl)
        return sum(leg_pnls)

    @property
    def resolution_outcome(self) -> Literal["won", "lost", "mixed", "invalid"] | None:
        """The position's aggregate resolution outcome, derived from its legs.

        Only legs that carry a non-null ``resolution_outcome`` contribute
        (those written by the position resolver on Polymarket market
        resolution). Legs closed via the CLOB SELL path (take-profit,
        stop-loss, manual operator close) are not "resolved" in this
        sense and are ignored for this aggregation.

        Returns:
            ``None`` if no leg has been resolved yet (the position has
            no exposure to any market that Polymarket has settled).

            ``"invalid"`` if any resolved leg is ``"invalid"`` — the
            most severe state; the operator should review.

            ``"won"`` if every resolved leg is ``"won"``.

            ``"lost"`` if every resolved leg is ``"lost"``.

            ``"mixed"`` if the resolved legs have at least one ``"won"``
            and at least one ``"lost"`` (only possible for a multi-leg
            position whose legs are on different markets with
            contradicting outcomes, or where some legs were
            CLOB-SELL-closed and others got resolved as opposite sides).
        """
        outcomes: set[Literal["won", "lost", "invalid"]] = {
            leg.resolution_outcome for leg in self.legs if leg.resolution_outcome is not None
        }
        if not outcomes:
            return None
        if "invalid" in outcomes:
            return "invalid"
        if outcomes == {"won"}:
            return "won"
        if outcomes == {"lost"}:
            return "lost"
        return "mixed"

    @property
    def resolution_payout_usdc(self) -> float:
        """The position's aggregate resolution payout in USDC.

        Sum of ``payout_usdc`` across every leg that carries a
        ``resolution_outcome`` (i.e., every leg that was finalized by
        the position resolver, not by the CLOB SELL path). Returns
        ``0.0`` if no leg has been resolved.
        """
        return sum(
            leg.payout_usdc
            for leg in self.legs
            if leg.resolution_outcome is not None and leg.payout_usdc is not None
        )

    def is_leg_profitable(self, leg: PositionLeg) -> bool:
        """True if closing this leg right now would realize a net gain.

        Delegates entirely to :attr:`PositionLeg.net_pnl` — the
        single source of truth for "what would I actually pocket if I
        closed this leg right now", already fee-aware (paid fees
        *and* the projected close-order fee for an open leg). No
        separate price-move threshold and no per-direction branching
        here: both were previous sources of drift from the real P&L
        sign/fee logic (see the 2026-07-09 false stop-loss incident
        and ``PositionLeg.net_pnl``'s docstring). Legs without a mark
        price (``net_pnl is None``) are never considered profitable.
        """
        pnl = leg.net_pnl
        return pnl is not None and pnl > 0.0


__all__ = [
    "CloseReason",
    "LegDirection",
    "Position",
    "PositionLeg",
    "PositionStatus",
]
