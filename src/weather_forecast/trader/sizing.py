"""Kelly criterion position sizing.

Implements fractional Kelly criterion with configurable safety multipliers,
position size caps, and daily exposure limits.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING

from weather_forecast.config import get_settings

if TYPE_CHECKING:
    from weather_forecast.config import Settings

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class PositionSize:
    """Result of a position sizing calculation.

    Attributes:
        size: Number of shares to purchase (may be fractional).
        kelly_fraction: The raw Kelly fraction before clamping.
        capped: True if the size was reduced due to a cap or limit.
        reason: Human-readable explanation when capped or zero.
    """

    size: float
    kelly_fraction: float
    capped: bool = False
    reason: str = ""


def _decimal_odds(market_price: float) -> float:
    """Convert a market price to decimal odds.

    Args:
        market_price: Price per share (0.01–0.99).

    Returns:
        Decimal odds = (1 - price) / price.
    """
    if market_price <= 0:
        return float("inf")
    return (1.0 - market_price) / market_price


def compute_kelly_fraction(
    forecast_prob: float,
    market_price: float,
    fraction: float | None = None,
) -> float:
    """Compute the fractional Kelly position size as a fraction of bankroll.

    Formula::

        b = (1 - market_price) / market_price   # decimal odds
        q = 1 - forecast_prob
        kelly = (b * forecast_prob - q) / b
        f_kelly = kelly * fraction

    Args:
        forecast_prob: Model's estimated win probability (0.0–1.0).
        market_price: Current market price for the outcome (0.01–0.99).
        fraction: Kelly safety multiplier (default from settings, typically 0.25).

    Returns:
        Fraction of bankroll to allocate. Zero or negative when there is no
        edge or the edge is unfavourable.

    Raises:
        ValueError: If probabilities are outside [0, 1].
    """
    if not (0.0 <= forecast_prob <= 1.0):
        raise ValueError(f"forecast_prob must be in [0, 1], got {forecast_prob}")
    if not (0.0 < market_price < 1.0):
        raise ValueError(f"market_price must be in (0, 1), got {market_price}")

    if fraction is None:
        fraction = get_settings().trading.kelly_fraction

    b = _decimal_odds(market_price)
    q = 1.0 - forecast_prob
    kelly = (b * forecast_prob - q) / b
    f_kelly = kelly * fraction

    logger.debug(
        "Kelly calc: prob=%.4f price=%.4f odds=%.4f kelly=%.4f f_kelly=%.4f",
        forecast_prob,
        market_price,
        b,
        kelly,
        f_kelly,
    )
    return f_kelly


def size_position(
    forecast_prob: float,
    market_price: float,
    bankroll: float,
    *,
    fraction: float | None = None,
    settings: Settings | None = None,
) -> PositionSize:
    """Determine the position size for a single trade.

    Applies Kelly sizing, then clamps to the configured maximum position size.

    Args:
        forecast_prob: Model's estimated win probability.
        market_price: Current market price.
        bankroll: Total available bankroll in USD.
        fraction: Optional Kelly safety multiplier override.
        settings: Optional Settings instance. If None, loads from config.

    Returns:
        PositionSize with the computed share count and metadata.
    """
    if settings is None:
        settings = get_settings()

    max_position = settings.trading.max_position_size

    f_kelly = compute_kelly_fraction(forecast_prob, market_price, fraction)

    if f_kelly <= 0:
        return PositionSize(
            size=0.0,
            kelly_fraction=f_kelly,
            reason="Kelly fraction <= 0 (no edge or negative edge)",
        )

    raw_size = f_kelly * bankroll

    if raw_size > max_position:
        return PositionSize(
            size=max_position,
            kelly_fraction=f_kelly,
            capped=True,
            reason=f"Raw size {raw_size:.2f} exceeds max_position {max_position:.2f}",
        )

    return PositionSize(size=raw_size, kelly_fraction=f_kelly)


class DailyExposureTracker:
    """Tracks cumulative daily exposure across all trades.

    Uses a simple in-memory counter. In a multi-process deployment this
    should be backed by the database or a shared cache.
    """

    def __init__(self, max_daily_exposure: float | None = None) -> None:
        """Initialise the tracker.

        Args:
            max_daily_exposure: Maximum total exposure per day in USD.
                If None, reads from settings.trading.max_daily_exposure.
        """
        if max_daily_exposure is None:
            max_daily_exposure = get_settings().trading.max_daily_exposure
        self._max = max_daily_exposure
        self._used: float = 0.0

    @property
    def remaining(self) -> float:
        """Remaining daily exposure budget in USD."""
        return max(0.0, self._max - self._used)

    @property
    def used(self) -> float:
        """Exposure already committed today in USD."""
        return self._used

    def can_allocate(self, amount: float) -> bool:
        """Check whether *amount* fits within the remaining daily budget.

        Args:
            amount: Proposed exposure in USD.

        Returns:
            True if the amount can be allocated without exceeding the limit.
        """
        return amount <= self.remaining

    def allocate(self, amount: float) -> float:
        """Record an allocation and return the actually-approved amount.

        If *amount* exceeds the remaining budget, only the remaining budget
        is consumed.

        Args:
            amount: Requested exposure in USD.

        Returns:
            The amount that was actually allocated (may be less than requested).
        """
        approved = min(amount, self.remaining)
        self._used += approved
        if approved < amount:
            logger.warning(
                "Daily exposure capped: requested %.2f, approved %.2f, "
                "remaining %.2f",
                amount,
                approved,
                self.remaining,
            )
        return approved

    def reset(self) -> None:
        """Reset the daily counter to zero."""
        self._used = 0.0


def size_position_with_exposure(
    forecast_prob: float,
    market_price: float,
    bankroll: float,
    tracker: DailyExposureTracker,
    *,
    fraction: float | None = None,
    settings: Settings | None = None,
) -> PositionSize:
    """Size a position respecting both the per-position cap and daily exposure limit.

    This is the entry-point the pipeline should use.

    Args:
        forecast_prob: Model's estimated win probability.
        market_price: Current market price.
        bankroll: Total available bankroll in USD.
        tracker: DailyExposureTracker for the current day.
        fraction: Optional Kelly safety multiplier override.
        settings: Optional Settings instance.

    Returns:
        PositionSize with the computed share count. If the daily exposure
        limit is exhausted, size will be 0.
    """
    pos = size_position(
        forecast_prob,
        market_price,
        bankroll,
        fraction=fraction,
        settings=settings,
    )

    if pos.size <= 0:
        return pos

    # The exposure of this trade is size * price (what we pay).
    exposure = pos.size * market_price

    if not tracker.can_allocate(exposure):
        return PositionSize(
            size=0.0,
            kelly_fraction=pos.kelly_fraction,
            reason=f"Daily exposure limit exhausted (used {tracker.used:.2f})",
        )

    approved_exposure = tracker.allocate(exposure)
    # Scale size down if exposure was capped
    if approved_exposure < exposure:
        pos = PositionSize(
            size=approved_exposure / market_price,
            kelly_fraction=pos.kelly_fraction,
            capped=True,
            reason="Daily exposure limit capped the position",
        )

    return pos
