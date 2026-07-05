"""Pydantic models for the operator interface (Telegram bot, T-042 / T-043)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, Field

TradeSide = Literal["BUY", "SELL"]


class PositionView(BaseModel):
    """UI-facing view of an open position.

    Built by :meth:`OperatorService.list_open_positions` from a join of
    ``positions`` + ``trades`` + ``markets``. The fields are flat to
    keep the Telegram ``format_positions`` renderer simple.

    Attributes:
        id: Position row id.
        trade_id: Originating trade id.
        condition_id: Polymarket condition id.
        token_id: Polymarket token id (the side-of-the-position token).
        side: ``"BUY"`` or ``"SELL"`` — from the originating trade.
            Note: ``positions`` has no ``side`` column; the side comes
            from the ``trades`` join.
        market_question: Best-effort market question text, or ``None``
            if the market is not in the cache.
        entry_price: Price at which the position was opened.
        current_price: Latest CLOB midpoint seen, or ``None`` if not
            yet fetched.
        size: Position size in shares.
        opened_at: ISO-formatted timestamp string from the DB.
        fees_paid: Cumulative USDC fees paid on this position (open
            leg only for still-open positions; open + close leg for
            closed ones). ``0.0`` for pre-fee-tracking positions.
        fee_rate: Polymarket taker fee rate that applied at open
            time (denormalized from the trade so the close path can
            compute the close-leg fee). ``None`` for pre-fee-tracking
            positions.
    """

    id: int
    trade_id: str
    condition_id: str
    token_id: str
    side: TradeSide
    market_question: str | None = None
    entry_price: float
    current_price: float | None = None
    size: float
    opened_at: str
    fees_paid: float = 0.0
    fee_rate: float | None = None

    model_config = {"frozen": True}

    def is_profitable(self, threshold: float) -> bool:
        """True if the position is meaningfully in profit per the threshold.

        A ``BUY``-side position is profitable if
        ``current_price >= entry_price + threshold``; a ``SELL``-side
        position (rare; only opened by ``SELL``-side signals) is
        profitable if ``current_price <= entry_price - threshold``.

        Positions without a ``current_price`` (midpoint fetch never
        succeeded) are never considered profitable — the operator
        needs live data to act on the "close profitable" filter.

        The threshold is **price-based** (not P&L-based): the
        Polymarket taker fee comes off the realised P&L on close, not
        off the price move that triggers the take-profit. Use
        :attr:`net_pnl` to see the after-fee P&L of a position.

        Args:
            threshold: Minimum price improvement required to count as
                profitable. Comes from ``Settings.exit_.price_target_delta``.

        Returns:
            True if profitable, False otherwise.
        """
        if self.current_price is None:
            return False
        if self.side == "BUY":
            return self.current_price >= self.entry_price + threshold
        # SELL side: profitable when current price is lower than entry
        return self.current_price <= self.entry_price - threshold

    @property
    def net_pnl(self) -> float | None:
        """Signed P&L for the position, net of accumulated fees.

        Returns the mark-to-market P&L
        (``(current - entry) * size`` for BUY, ``(entry - current) * size``
        for SELL) minus ``fees_paid``. Returns ``None`` if
        ``current_price`` is missing — the same rows the P&L
        aggregate skips (so the per-position view matches the
        aggregate).

        Sign convention: positive = profit, negative = loss.
        """
        if self.current_price is None:
            return None
        if self.side == "BUY":
            gross = (self.current_price - self.entry_price) * self.size
        else:
            gross = (self.entry_price - self.current_price) * self.size
        return gross - self.fees_paid

    @property
    def label(self) -> str:
        """Short human-readable label for the position (used in keyboards).

        Returns:
            ``"#{id} {truncated_question_or_id}"``. The truncated form
            is the first 32 chars of the question, or the condition id
            short hash if there is no cached market question.
        """
        if self.market_question:
            short_q = self.market_question[:32]
            if len(self.market_question) > 32:
                short_q = f"{short_q}…"
            return f"#{self.id} {short_q}"
        return f"#{self.id} {self.condition_id[:8]}"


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
        error_message: Human-readable error, or ``None`` on success.
    """

    position_id: int
    success: bool
    order_id: str = ""
    status: str = "unknown"
    exit_price: float | None = None
    error_message: str | None = None


@dataclass(frozen=True)
class CloseResults:
    """Aggregate result of a batch close operation.

    The bot uses this to render a single "Closed N of M positions" line
    plus per-position details from ``results``.

    Attributes:
        results: Per-position :class:`CloseResult` entries, in the order
            they were attempted.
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

    Built by :meth:`OperatorService.compute_statistics` from a join of
    ``positions`` + ``trades``. The headline numbers (PnL, unrealized,
    realized profit, realized loss, fees paid) are independent fields
    so the renderer can show them as separate lines.

    Sign convention:
        - ``pnl``, ``unrealized_pnl`` and ``fees_paid`` are
          **signed** (P&L signed; fees are non-negative but rendered
          with a sign so the line is visually consistent).
        - ``realized_profit`` is non-negative (sum of positive realized
          P&L across closed positions).
        - ``realized_loss`` is non-positive (sum of negative realized
          P&L across closed positions, presented as a negative number).
        - Additive check: ``pnl == realized_profit + realized_loss +
          unrealized_pnl - fees_paid`` (modulo positions with missing
          prices, which are excluded from the totals, and positions
          with no fee data, which contribute 0 to ``fees_paid``).

    Attributes:
        pnl: Net P&L across all positions (realized + unrealized),
            reduced by accumulated fees. This is the operator's
            bottom-line number.
        unrealized_pnl: Mark-to-market P&L on still-open positions
            (signed). Does **not** subtract the hypothetical exit
            fee — the position is still open and the fee is not
            paid yet.
        realized_profit: Sum of gains on closed positions
            (non-negative, before fee deduction).
        realized_loss: Sum of losses on closed positions
            (non-positive — losses carry a minus sign, before fee
            deduction).
        fees_paid: Total Polymarket taker fees paid across the
            considered positions (open + closed). Open positions
            contribute only the open-leg fee; closed positions
            contribute open-leg + close-leg. Positions with NULL
            fee data (pre-fee-tracking trades) contribute 0.
        open_count: Number of open positions considered. Positions
            without a ``current_price`` are excluded from the unrealized
            P&L sum but still counted here.
        closed_count: Number of closed positions considered. Positions
            without a recorded ``current_price`` / exit price are
            excluded from the realized P&L sums but still counted here.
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
        """Net realized P&L (sum of :attr:`realized_profit` and :attr:`realized_loss`).

        Useful for the renderer / tests as a derived figure; not
        persisted independently because the two components carry more
        information (losses stay distinct from gains).
        """
        return self.realized_profit + self.realized_loss


__all__ = [
    "CloseResult",
    "CloseResults",
    "PositionView",
    "StatisticsView",
    "TradeSide",
]
