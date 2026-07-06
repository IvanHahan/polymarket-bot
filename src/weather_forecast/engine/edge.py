"""Edge detection engine.

Compares forecast probability to market price and emits a trade direction
signal when the mispricing exceeds a configurable threshold.

This module is config-agnostic: the minimum edge threshold must be
passed in by the caller (typically the strategy that already holds a
resolved :class:`Settings`). Edge detection does not import
:mod:`weather_forecast.config` so it can be loaded during
``config`` package initialization without circular imports.
"""

from __future__ import annotations

import logging
from enum import Enum

logger = logging.getLogger(__name__)


class SignalDirection(str, Enum):
    """Trade signal directions produced by edge detection."""

    BUY_YES = "BUY_YES"
    BUY_NO = "BUY_NO"


def detect_edge(
    forecast_prob: float,
    market_price: float,
    min_edge: float,
) -> SignalDirection | None:
    """Compare forecast probability to market price and return a trade signal.

    The edge threshold determines how large a gap between the model's
    estimate and the market price must be before a trade is warranted.

    Args:
        forecast_prob: Model's estimated probability (0.0–1.0).
        market_price: Current market price for the outcome (0.01–0.99).
        min_edge: Minimum edge required to trade. Required — the caller
            (which already holds a resolved ``Settings``) supplies it.

    Returns:
        ``BUY_YES`` if the market underprices YES (forecast > market + edge).
        ``BUY_NO`` if the market overprices YES (market > forecast + edge).
        ``None`` if the gap is below the threshold.

    Raises:
        ValueError: If either probability is outside [0, 1].
    """
    if not (0.0 <= forecast_prob <= 1.0):
        raise ValueError(f"forecast_prob must be in [0, 1], got {forecast_prob}")
    if not (0.0 <= market_price <= 1.0):
        raise ValueError(f"market_price must be in [0, 1], got {market_price}")

    diff = forecast_prob - market_price

    if diff > min_edge:
        logger.debug(
            "Edge detected: BUY_YES (forecast=%.4f, market=%.4f, edge=%.4f)",
            forecast_prob,
            market_price,
            diff,
        )
        return SignalDirection.BUY_YES

    if -diff > min_edge:
        logger.debug(
            "Edge detected: BUY_NO (forecast=%.4f, market=%.4f, edge=%.4f)",
            forecast_prob,
            market_price,
            diff,
        )
        return SignalDirection.BUY_NO

    logger.debug(
        "No edge (forecast=%.4f, market=%.4f, diff=%.4f, min_edge=%.4f)",
        forecast_prob,
        market_price,
        diff,
        min_edge,
    )
    return None


def detect_edges_for_buckets(
    bucket_probs: dict[str, float],
    market_prices: dict[str, float],
    min_edge: float,
) -> dict[str, SignalDirection | None]:
    """Run edge detection across multiple market buckets.

    Args:
        bucket_probs: Mapping from bucket label (e.g. "18–19°C") to model
            probability.
        market_prices: Mapping from bucket label to current market price.
        min_edge: Minimum edge threshold. Required — supplied by the
            caller (which already holds a resolved ``Settings``).

    Returns:
        Mapping from bucket label to signal direction or None.

    Raises:
        ValueError: If a probability or price is out of range.
    """
    results: dict[str, SignalDirection | None] = {}
    for bucket, prob in bucket_probs.items():
        price = market_prices.get(bucket)
        if price is None:
            results[bucket] = None
            continue
        results[bucket] = detect_edge(prob, price, min_edge)
    return results
