"""Global opportunity ranking for the weather strategy (ADR-014).

Scores eligible markets after edge detection and selects the top-N
candidates for signal emission, respecting open-position caps.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import TYPE_CHECKING

from weather_forecast.engine.edge import SignalDirection

if TYPE_CHECKING:
    from weather_forecast.models.market import Market


@dataclass(frozen=True)
class ScoredOpportunity:
    """A trade candidate with ranking metadata and emit payload.

    Attributes:
        score: Composite ranking score (higher is better).
        edge: Absolute forecast-vs-YES-price gap.
        kelly: Fractional Kelly sizing for the traded side.
        liquidity: Market liquidity in USD.
        city_key: Registry key for the city.
        city_name: Human-readable city name.
        market: The Polymarket market being evaluated.
        side: ``BUY_YES`` or ``BUY_NO``.
        token_id: CLOB token to trade.
        target_price: Limit price for the order.
        side_prob: Model probability for the traded side.
        side_price: Market midpoint for the traded side.
        signal: Edge-detection direction enum value.
    """

    score: float
    edge: float
    kelly: float
    liquidity: float
    city_key: str
    city_name: str
    market: Market
    side: str
    token_id: str
    target_price: float
    side_prob: float
    side_price: float
    signal: SignalDirection


def compute_opportunity_score(
    edge: float,
    kelly: float,
    liquidity: float,
    min_liquidity: float,
) -> float:
    """Return the ADR-014 composite score for a candidate.

    ``confidence_weight`` is applied upstream (low-confidence markets
    never reach scoring). ``liquidity_weight`` saturates at 1.0.

    Args:
        edge: Absolute edge magnitude (>= ``min_edge``).
        kelly: Fractional Kelly fraction (> 0).
        liquidity: Market liquidity in USD.
        min_liquidity: Liquidity floor used for normalisation.

    Returns:
        Composite score; higher is better.
    """
    liquidity_weight = (
        1.0 if min_liquidity <= 0 else min(1.0, math.sqrt(liquidity / min_liquidity))
    )
    return edge * kelly * liquidity_weight


def sort_opportunities(opportunities: list[ScoredOpportunity]) -> list[ScoredOpportunity]:
    """Sort candidates best-first with deterministic tie-breaking.

    Tie order: higher ``score``, then higher ``edge``, then higher
    ``kelly``, then higher ``liquidity``, then lexicographic
    ``condition_id``.
    """
    return sorted(
        opportunities,
        key=lambda o: (
            -o.score,
            -o.edge,
            -o.kelly,
            -o.liquidity,
            o.market.condition_id,
        ),
    )


def compute_emission_cap(
    *,
    candidate_count: int,
    max_signals_per_run: int,
    max_open_positions: int,
    open_position_count: int,
) -> int:
    """Return how many signals may be emitted this run.

    Args:
        candidate_count: Number of scored opportunities available.
        max_signals_per_run: Operator-configured per-run ceiling.
        max_open_positions: Portfolio-wide open-position ceiling.
        open_position_count: Currently open positions in the DB.

    Returns:
        Non-negative count of signals to emit.
    """
    open_slots = max(0, max_open_positions - open_position_count)
    return max(0, min(candidate_count, max_signals_per_run, open_slots))
