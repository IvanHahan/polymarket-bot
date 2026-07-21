"""Unit tests for the resolution Pydantic models (T-061 PR 2)."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from weather_forecast.models.resolution import (
    MarketDirection,
    MarketResolution,
    PositionResolutionEvent,
    PositionResolutionOutcome,
    ResolutionOutcome,
)


class TestMarketResolution:
    """MarketResolution — Polymarket market settlement state."""

    def test_minimal_construction(self) -> None:
        m = MarketResolution(condition_id="c1")
        assert m.condition_id == "c1"
        assert m.closed is False
        assert m.winning_outcome is None
        assert m.invalid is False
        assert m.resolved_at is None

    def test_yes_outcome(self) -> None:
        m = MarketResolution(condition_id="c1", closed=True, winning_outcome="YES")
        assert m.closed is True
        assert m.winning_outcome == "YES"

    def test_no_outcome(self) -> None:
        m = MarketResolution(condition_id="c1", closed=True, winning_outcome="NO")
        assert m.winning_outcome == "NO"

    def test_invalid_market(self) -> None:
        m = MarketResolution(condition_id="c1", closed=True, invalid=True)
        assert m.invalid is True
        assert m.winning_outcome is None

    def test_invalid_winning_outcome_rejected(self) -> None:
        """A direction outside {YES, NO} is rejected by the Literal type."""
        with pytest.raises(ValidationError):
            MarketResolution(condition_id="c1", winning_outcome="MAYBE")  # type: ignore[arg-type]

    def test_empty_condition_id_rejected(self) -> None:
        with pytest.raises(ValidationError):
            MarketResolution(condition_id="")

    def test_resolved_at_iso_string(self) -> None:
        m = MarketResolution(condition_id="c1", resolved_at="2026-07-07T12:00:00+00:00")
        assert m.resolved_at is not None
        assert m.resolved_at.year == 2026
        assert m.resolved_at.tzinfo is not None

    def test_resolved_at_iso_string_with_z_suffix(self) -> None:
        m = MarketResolution(condition_id="c1", resolved_at="2026-07-07T12:00:00Z")
        assert m.resolved_at is not None
        assert m.resolved_at.tzinfo is not None
        assert m.resolved_at.utcoffset() == UTC.utcoffset(None)

    def test_resolved_at_naive_datetime_coerced_to_utc(self) -> None:
        m = MarketResolution(
            condition_id="c1",
            resolved_at=datetime(2026, 7, 7, 12, 0, 0),  # naive
        )
        assert m.resolved_at is not None
        assert m.resolved_at.tzinfo is not None
        assert m.resolved_at.utcoffset() == UTC.utcoffset(None)

    def test_resolved_at_aware_datetime_passthrough(self) -> None:
        aware = datetime(2026, 7, 7, 12, 0, 0, tzinfo=UTC)
        m = MarketResolution(condition_id="c1", resolved_at=aware)
        assert m.resolved_at == aware

    def test_resolved_at_none_passthrough(self) -> None:
        m = MarketResolution(condition_id="c1", resolved_at=None)
        assert m.resolved_at is None

    def test_frozen(self) -> None:
        """MarketResolution is frozen — assignment raises."""
        m = MarketResolution(condition_id="c1")
        with pytest.raises(ValidationError):
            m.condition_id = "c2"  # type: ignore[misc]


class TestPositionResolutionEvent:
    """PositionResolutionEvent — bus payload for POSITION_RESOLVED."""

    def test_construction(self) -> None:
        evt = PositionResolutionEvent(
            position_id=1,
            run_id="r1",
            condition_id="c1",
            outcome="won",
            payout_usdc=10.0,
            resolved_at=datetime(2026, 7, 7, 12, 0, 0, tzinfo=UTC),
            net_pnl_usdc=3.5,
        )
        assert evt.position_id == 1
        assert evt.run_id == "r1"
        assert evt.condition_id == "c1"
        assert evt.outcome == "won"
        assert evt.payout_usdc == 10.0
        assert evt.net_pnl_usdc == 3.5

    def test_net_pnl_optional_defaults_none(self) -> None:
        evt = PositionResolutionEvent(
            position_id=1,
            run_id="r1",
            condition_id="c1",
            outcome="lost",
            payout_usdc=0.0,
            resolved_at=datetime(2026, 7, 7, 12, 0, 0, tzinfo=UTC),
        )
        assert evt.net_pnl_usdc is None

    def test_outcome_lost(self) -> None:
        evt = PositionResolutionEvent(
            position_id=1,
            run_id="r1",
            condition_id="c1",
            outcome="lost",
            payout_usdc=0.0,
            resolved_at=datetime(2026, 7, 7, 12, 0, 0, tzinfo=UTC),
            net_pnl_usdc=-5.0,
        )
        assert evt.outcome == "lost"
        assert evt.payout_usdc == 0.0
        assert evt.net_pnl_usdc == -5.0

    def test_outcome_mixed(self) -> None:
        evt = PositionResolutionEvent(
            position_id=1,
            run_id="r1",
            condition_id="c1",
            outcome="mixed",
            payout_usdc=2.5,
            resolved_at=datetime(2026, 7, 7, 12, 0, 0, tzinfo=UTC),
        )
        assert evt.outcome == "mixed"

    def test_outcome_invalid(self) -> None:
        evt = PositionResolutionEvent(
            position_id=1,
            run_id="r1",
            condition_id="c1",
            outcome="invalid",
            payout_usdc=0.0,
            resolved_at=datetime(2026, 7, 7, 12, 0, 0, tzinfo=UTC),
        )
        assert evt.outcome == "invalid"

    def test_unknown_outcome_rejected(self) -> None:
        """Only the four documented position-level outcomes are accepted."""
        with pytest.raises(ValidationError):
            PositionResolutionEvent(
                position_id=1,
                run_id="r1",
                condition_id="c1",
                outcome="maybe",  # type: ignore[arg-type]
                payout_usdc=0.0,
                resolved_at=datetime(2026, 7, 7, 12, 0, 0, tzinfo=UTC),
            )

    def test_negative_payout_rejected(self) -> None:
        """payout_usdc is non-negative (literal redemption: 1 token = $1, loss = $0)."""
        with pytest.raises(ValidationError):
            PositionResolutionEvent(
                position_id=1,
                run_id="r1",
                condition_id="c1",
                outcome="lost",
                payout_usdc=-1.0,
                resolved_at=datetime(2026, 7, 7, 12, 0, 0, tzinfo=UTC),
            )

    def test_resolved_at_iso_string(self) -> None:
        evt = PositionResolutionEvent(
            position_id=1,
            run_id="r1",
            condition_id="c1",
            outcome="won",
            payout_usdc=10.0,
            resolved_at="2026-07-07T12:00:00+00:00",
        )
        assert evt.resolved_at.tzinfo is not None

    def test_frozen(self) -> None:
        evt = PositionResolutionEvent(
            position_id=1,
            run_id="r1",
            condition_id="c1",
            outcome="won",
            payout_usdc=10.0,
            resolved_at=datetime(2026, 7, 7, 12, 0, 0, tzinfo=UTC),
        )
        with pytest.raises(ValidationError):
            evt.outcome = "lost"  # type: ignore[misc]


class TestLiteralAliases:
    """The Literal type aliases are usable as type hints in other code."""

    def test_resolution_outcome_literal_values(self) -> None:
        # The Literal must accept exactly these four strings.
        def _accepts(o: ResolutionOutcome) -> ResolutionOutcome:
            return o

        for v in ("won", "lost", "invalid", "redeem_failed"):
            assert _accepts(v) == v  # type: ignore[arg-type]

    def test_position_outcome_literal_values(self) -> None:
        def _accepts(o: PositionResolutionOutcome) -> PositionResolutionOutcome:
            return o

        for v in ("won", "lost", "mixed", "invalid"):
            assert _accepts(v) == v  # type: ignore[arg-type]

    def test_market_direction_literal_values(self) -> None:
        def _accepts(d: MarketDirection) -> MarketDirection:
            return d

        for v in ("YES", "NO"):
            assert _accepts(v) == v  # type: ignore[arg-type]
