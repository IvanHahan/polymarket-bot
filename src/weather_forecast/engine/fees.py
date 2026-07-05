"""Polymarket taker-fee calculation and per-category rate resolution.

Polymarket charges a taker fee on matched orders using the formula
``fee = C * feeRate * p * (1 - p)`` where ``C`` is share count and
``p`` is the share price. Makers pay nothing; the fee is symmetric
around ``p = 0.5`` (a 30¢ trade costs the same as a 70¢ trade). The
full schedule and category list live at
https://docs.polymarket.com/trading/fees.

This module is the single source of truth for fee math. The CLOB SDK
handles the on-protocol side; we model fees client-side so they show
up in the PnL aggregate surfaced by the operator bot and recorded on
each trade row.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from weather_forecast.config import FeesConfig


def compute_taker_fee(size: float, price: float, fee_rate: float) -> float:
    """Compute the USDC taker fee for a single fill.

    Implements the Polymarket formula
    ``fee = C * feeRate * p * (1 - p)`` in USDC. Result is non-negative
    for any valid input. The fee is rounded at the protocol level (5
    decimal places; anything smaller rounds to zero) — we do not round
    here so downstream aggregations stay exact; the rounding happens
    at display time.

    Args:
        size: Number of shares traded (must be >= 0).
        price: Share price in the range [0.01, 0.99].
        fee_rate: The market's taker fee rate (e.g. 0.05 for weather,
            0.0 for geopolitics). Must be in [0.0, 1.0].

    Returns:
        The fee amount in USDC, non-negative. Returns 0.0 for any
        non-positive size — a fill of zero shares has no fee.
    """
    if size <= 0:
        return 0.0
    if fee_rate <= 0:
        return 0.0
    return size * fee_rate * price * (1.0 - price)


def resolve_fee_rate(category: str | None, fees_config: FeesConfig) -> float:
    """Look up the taker fee rate for a market category.

    Returns :attr:`FeesConfig.by_category[category]` if present, else
    :attr:`FeesConfig.default`. The category is matched case-sensitively
    against the keys of :attr:`FeesConfig.by_category`; unknown
    categories fall through to the default rate. A ``None`` or empty
    category also falls through.

    Args:
        category: Polymarket market category string (e.g. ``"weather"``),
            or ``None`` if the category is unknown.
        fees_config: The fees sub-config from :class:`Settings`.

    Returns:
        The taker fee rate in [0.0, 1.0]. Never raises; unknown
        categories are not exceptional — they just hit the default.
    """
    if category and category in fees_config.by_category:
        return float(fees_config.by_category[category])
    return float(fees_config.default)


__all__ = [
    "compute_taker_fee",
    "resolve_fee_rate",
]
