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

The fee schedule itself lives here (:class:`FeesConfig`) so this
module is self-contained and does not import from
:mod:`weather_forecast.config`. The aggregator re-imports
:class:`FeesConfig` to assemble the ``Settings`` model.
"""

from __future__ import annotations

from pydantic import BaseModel, Field, field_validator


class FeesConfig(BaseModel):
    """Per-market-category Polymarket taker fee rates.

    Polymarket charges a taker fee on matched orders using the formula
    ``fee = C * feeRate * p * (1 - p)`` where ``C`` is share count and
    ``p`` is the share price. Makers pay nothing. The fee is applied
    at match time by the CLOB; we model it on the client side for PnL
    tracking. Categories follow the Polymarket fee schedule as of
    2026-Q3 (https://docs.polymarket.com/trading/fees):

    ============ =====================
    Category     Taker fee rate
    ============ =====================
    crypto       0.07
    sports       0.03
    finance      0.04
    politics     0.04
    economics    0.05
    culture      0.05
    weather      0.05
    other        0.05
    mentions     0.04
    tech         0.04
    geopolitics  0.0
    ============ =====================

    Attributes:
        by_category: Mapping from category key to fee rate. Categories
            not present here use :attr:`default`.
        default: Fallback fee rate when a market's category is not in
            :attr:`by_category` (e.g. a new category not yet listed in
            Polymarket's schedule, or a market whose category we have
            not cached).
        conservative_taker: If ``True`` (default), every order's
            filled size is treated as a taker fill for fee purposes.
            The real CLOB only charges fees on taker matches — a
            resting limit order that matches later as a maker is free
            — but the bot does not know at placement time which side
            it will be. The conservative model overstates fees on
            orders that ultimately rest on the book; it understates
            them only if the operator is paying FOK / IOC fees that
            they should not be.
        apply_to_realized_pnl: If ``True`` (default), accumulated fees
            are subtracted from realized PnL. When ``False``, fees are
            still tracked and displayed but do not move the PnL
            totals (useful for comparing gross vs net PnL in the
            statistics view).
    """

    by_category: dict[str, float] = Field(
        default_factory=lambda: {
            "crypto": 0.07,
            "sports": 0.03,
            "finance": 0.04,
            "politics": 0.04,
            "economics": 0.05,
            "culture": 0.05,
            "weather": 0.05,
            "other": 0.05,
            "mentions": 0.04,
            "tech": 0.04,
            "geopolitics": 0.0,
        }
    )
    default: float = Field(ge=0.0, le=1.0, default=0.05)
    conservative_taker: bool = True
    apply_to_realized_pnl: bool = True

    @field_validator("by_category", mode="after")
    @classmethod
    def _validate_rates(cls, v: dict[str, float]) -> dict[str, float]:
        """Reject negative or out-of-range fee rates on the category map."""
        for cat, rate in v.items():
            if not (0.0 <= rate <= 1.0):
                raise ValueError(f"Fee rate for category {cat!r} must be in [0.0, 1.0], got {rate}")
        return v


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


def open_fee_drag(price: float, fee_rate: float) -> float:
    """Taker fee as a fraction of USDC spent when buying at ``price``.

    With cost ``C * p`` and fee ``C * feeRate * p * (1 - p)``::

        fee / cost = feeRate * (1 - p)

    This is the minimum probability edge that fees alone consume on
    the open leg (before any exit / resolution). Used by the strategy
    so ``min_edge`` is applied on top of fee drag, not instead of it.

    Args:
        price: Share price in ``(0, 1)``.
        fee_rate: Category taker fee rate (e.g. ``0.05`` for weather).

    Returns:
        Drag in probability units (same scale as ``min_edge``). ``0.0``
        when price/fee_rate are non-positive or price is out of range.
    """
    if fee_rate <= 0 or not (0.0 < price < 1.0):
        return 0.0
    return fee_rate * (1.0 - price)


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
    "FeesConfig",
    "compute_taker_fee",
    "open_fee_drag",
    "resolve_fee_rate",
]
