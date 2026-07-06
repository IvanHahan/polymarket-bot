"""Kelly criterion position sizing.

Implements fractional Kelly criterion with configurable safety multipliers,
position size caps, and daily exposure limits.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from weather_forecast.config import Settings

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class PositionSize:
    """Result of a position sizing calculation.

    ``size`` is expressed in **USDC to spend** on the position (the
    Polymarket market-order BUY primitive takes a USDC amount; the
    share count is determined by the fill). Downstream code converts
    USDC to shares via ``size / fill_price`` once the order resolves.

    Attributes:
        size: USDC to spend on this position (may be fractional).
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
        # Deferred: trader.sizing is imported by strategies.weather_strategy,
        # which transitively imports config. An eager import here would
        # create the cycle config → strategies → sizing → config.
        from weather_forecast.config import get_settings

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
    f_kelly: float | None = None,
) -> PositionSize:
    """Determine the USDC position size for a single trade.

    Applies Kelly sizing, then clamps to the configured maximum position
    size. The returned ``size`` is **USDC to spend** (see
    :class:`PositionSize`).

    Args:
        forecast_prob: Model's estimated win probability.
        market_price: Current market price.
        bankroll: Total available bankroll in USD.
        fraction: Optional Kelly safety multiplier override.
        settings: Optional Settings instance. If None, loads from config.
        f_kelly: Optional precomputed Kelly fraction (e.g. a side-aware
            value computed by the caller). When provided, ``compute_kelly_fraction``
            is skipped and this value is used directly. Useful when the
            caller has already inverted probabilities/prices for a BUY_NO.

    Returns:
        PositionSize with the computed USDC size and metadata.
    """
    if settings is None:
        # Deferred: see the comment in ``compute_kelly_fraction`` for the
        # rationale on the deferred import.
        from weather_forecast.config import get_settings

        settings = get_settings()

    max_position = settings.trading.max_position_size

    if f_kelly is None:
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
