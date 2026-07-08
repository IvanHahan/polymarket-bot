"""Pydantic models for the operator interface (Telegram bot, T-042 / T-043).

T-059: collapsed from ``PositionView`` (the legacy single-position UI
model) to a thin re-export of the new shared :class:`Position` and
:class:`PositionLeg` from :mod:`weather_forecast.models.position`. The
operator bot, the position monitor, and the trading service all share
the same model now; the previous triplication (PositionView +
PositionWatch + the raw position dict) is gone.
"""

from __future__ import annotations

from dataclasses import dataclass

from pydantic import BaseModel, Field

from weather_forecast.models.position import (
    CloseReason,
    LegDirection,
    Position,
    PositionLeg,
    PositionStatus,
)

# Backward-compat alias: the operator bot and tests used to import
# ``PositionView`` from this module. The new shared model is ``Position``.
# The alias keeps the rename non-breaking for downstream code.
PositionView = Position

# The previous ``TradeSide`` Literal was a vestigial 'BUY'/'SELL' from
# the deleted trades table. The new ``LegDirection`` uses the YES/NO
# vocabulary of Polymarket market tokens. The alias is kept for any
# out-of-tree consumer that imported it.
TradeSide = LegDirection

__all__ = [
    "CloseReason",
    "CloseResult",
    "CloseResults",
    "LegDirection",
    "Position",
    "PositionLeg",
    "PositionStatus",
    "PositionView",
    "StatisticsView",
    "TradeSide",
]


@dataclass(frozen=True)
class CloseResult:
    """Result of a single manual close operation.

    Used by ``CloseResults`` (a list of these) for batch operations
    like "close all" or "close profitable". The bot renders one of
    these per position back to the operator.

    Attributes:
        position_id: The position that was targeted.
        success: True if the position is now closed (or was already
            closed in dry-run mode where the order is a no-op).
        order_id: Exchange-assigned order id, or empty string in
            dry-run or if the order was not submitted.
        status: Short status string (``"dry_run"``, ``"filled"``,
            ``"submitted"``, ``"partially_filled"``, ``"failed"``).
        exit_price: Price at which the close was submitted, or
            ``None`` if the order was not submitted.
        net_pnl: Realized net P&L after the close, or ``None`` if
            the position could not be reloaded.
        reason: Why the close was requested (``manual`` for operator
            actions).
        error_message: Human-readable error, or ``None`` on success.
    """

    position_id: int
    success: bool
    order_id: str = ""
    status: str = "unknown"
    exit_price: float | None = None
    net_pnl: float | None = None
    reason: CloseReason | None = None
    error_message: str | None = None


@dataclass(frozen=True)
class CloseResults:
    """Aggregate result of a batch close operation.

    The bot uses this to render a single "Closed N of M positions" line
    plus per-position details from ``results``.
    """

    results: list[CloseResult] = Field(default_factory=list)

    @property
    def succeeded(self) -> int:
        """Number of positions that were successfully closed."""
        return sum(1 for r in self.results if r.success)

    @property
    def total(self) -> int:
        """Total positions attempted (== len(results))."""
        return len(self.results)

    @property
    def all_succeeded(self) -> bool:
        """True if every position in this batch succeeded."""
        return self.total > 0 and all(r.success for r in self.results)


class StatisticsView(BaseModel):
    """UI-facing view of trading P&L statistics.

    Built by :meth:`OperatorService.compute_statistics` from the
    positions + position_legs tables. The headline numbers (PnL,
    unrealized, realized profit, realized loss, fees paid) are
    independent fields so the renderer can show them as separate
    lines. Each is computed as a sum across the position's legs
    (the leg is the atomic unit of exposure; the position is the
    aggregate).

    Sign convention:
        - ``pnl``, ``unrealized_pnl`` and ``fees_paid`` are signed
          (P&L signed; fees are non-negative but rendered with a
          sign so the line is visually consistent).
        - ``realized_profit`` is non-negative (sum of positive
          realized P&L across closed legs).
        - ``realized_loss`` is non-positive (sum of negative realized
          P&L across closed legs, presented as a negative number).
        - Additive check: ``pnl == realized_profit + realized_loss +
          unrealized_pnl - fees_paid`` (modulo positions with missing
          marks, which are excluded from the totals).

    Attributes:
        pnl: Net P&L across all positions (realized + unrealized),
            reduced by accumulated fees.
        unrealized_pnl: Mark-to-market P&L on still-open positions
            (signed). Does not subtract the hypothetical exit fee —
            the position is still open and the fee is not paid yet.
        realized_profit: Sum of gains on closed positions
            (non-negative, before fee deduction).
        realized_loss: Sum of losses on closed positions
            (non-positive, before fee deduction).
        fees_paid: Total Polymarket taker fees paid across the
            considered positions (open + closed).
        open_count: Number of open positions considered.
        closed_count: Number of closed positions considered.
    """

    pnl: float
    unrealized_pnl: float
    realized_profit: float
    realized_loss: float
    fees_paid: float = 0.0
    open_count: int
    closed_count: int

    model_config = {"frozen": True}

    @property
    def realized_pnl(self) -> float:
        """Net realized P&L (sum of realized_profit and realized_loss)."""
        return self.realized_profit + self.realized_loss
