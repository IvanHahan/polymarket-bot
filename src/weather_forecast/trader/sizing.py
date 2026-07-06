"""Kelly criterion — fractional Kelly fraction computation.

Returns a fraction of bankroll to allocate, given a forecast probability
and a market price. The ``TradingService`` is the owner of the position
cap (``settings.trading.position_budget``); the strategy emits the
Kelly fraction as the leg's ``ratio`` on the bus payload and the
trading service multiplies by ``position_budget`` to get the USDC size.
"""

from __future__ import annotations

import logging

logger = logging.getLogger(__name__)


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
