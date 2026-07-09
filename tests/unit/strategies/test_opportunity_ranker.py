"""Unit tests for the global opportunity ranker (ADR-014 Phase 3)."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from weather_forecast.engine.edge import SignalDirection
from weather_forecast.models.market import Market
from weather_forecast.strategies.opportunity_ranker import (
    ScoredOpportunity,
    compute_emission_cap,
    compute_opportunity_score,
    sort_opportunities,
)


def _opportunity(
    *,
    condition_id: str,
    score: float,
    edge: float,
    kelly: float,
    liquidity: float,
) -> ScoredOpportunity:
    market = Market(
        condition_id=condition_id,
        question=f"Market {condition_id}",
        city="London",
        bucket_temp=21.0,
        token_ids={"Yes": "y", "No": "n"},
        liquidity=liquidity,
        expiration_date=datetime(2026, 6, 15, tzinfo=UTC),
    )
    return ScoredOpportunity(
        score=score,
        edge=edge,
        kelly=kelly,
        liquidity=liquidity,
        city_key="london",
        city_name="London",
        market=market,
        side="BUY_YES",
        token_id="y",
        target_price=0.21,
        side_prob=0.7,
        side_price=0.2,
        signal=SignalDirection.BUY_YES,
    )


class TestComputeOpportunityScore:
    def test_formula(self) -> None:
        score = compute_opportunity_score(0.2, 0.1, 2000.0, 500.0)
        assert score == pytest.approx(0.02)

    def test_liquidity_weight_scales_down(self) -> None:
        high = compute_opportunity_score(0.1, 0.5, 500.0, 500.0)
        low = compute_opportunity_score(0.1, 0.5, 125.0, 500.0)
        assert high > low


class TestSortOpportunities:
    def test_orders_by_score_desc(self) -> None:
        low = _opportunity(condition_id="aaa", score=1.0, edge=0.1, kelly=0.1, liquidity=500.0)
        high = _opportunity(condition_id="bbb", score=2.0, edge=0.2, kelly=0.2, liquidity=500.0)
        ranked = sort_opportunities([low, high])
        assert [o.market.condition_id for o in ranked] == ["bbb", "aaa"]

    def test_tie_breaks_on_condition_id(self) -> None:
        a = _opportunity(condition_id="cond-b", score=1.0, edge=0.1, kelly=0.1, liquidity=500.0)
        b = _opportunity(condition_id="cond-a", score=1.0, edge=0.1, kelly=0.1, liquidity=500.0)
        ranked = sort_opportunities([a, b])
        assert [o.market.condition_id for o in ranked] == ["cond-a", "cond-b"]


class TestComputeEmissionCap:
    def test_limited_by_open_slots(self) -> None:
        cap = compute_emission_cap(
            candidate_count=10,
            max_signals_per_run=5,
            max_open_positions=5,
            open_position_count=4,
        )
        assert cap == 1

    def test_limited_by_max_signals_per_run(self) -> None:
        cap = compute_emission_cap(
            candidate_count=10,
            max_signals_per_run=2,
            max_open_positions=10,
            open_position_count=0,
        )
        assert cap == 2

    def test_zero_when_portfolio_full(self) -> None:
        cap = compute_emission_cap(
            candidate_count=5,
            max_signals_per_run=5,
            max_open_positions=5,
            open_position_count=5,
        )
        assert cap == 0

    def test_zero_candidates(self) -> None:
        cap = compute_emission_cap(
            candidate_count=0,
            max_signals_per_run=5,
            max_open_positions=5,
            open_position_count=0,
        )
        assert cap == 0
