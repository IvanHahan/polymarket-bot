"""Unit tests for the :class:`Position` and :class:`PositionLeg` Pydantic models.

The Pydantic-model-level logic is isolated from the DB layer here so
it can be tested with plain dict construction (no async DB). The DB
loader path is covered by ``tests/unit/db/test_queries_async.py``.

New resolution-aware properties (T-061: PositionResolverService) are
exercised here. The DB-level ``mark_resolved_leg`` writes are covered
in the DB test suite.
"""

from __future__ import annotations

from typing import Any

import pytest

from weather_forecast.models.position import Position, PositionLeg


def _leg(**overrides: Any) -> PositionLeg:
    """Build a minimal open ``YES`` leg with sensible defaults."""
    kwargs: dict[str, Any] = {
        "id": 1,
        "position_id": 100,
        "condition_id": "c1",
        "token_id": "tok1",
        "direction": "YES",
        "entry_price": 0.50,
        "cost_usdc": 1.0,
        "shares": 2.0,
        "opened_at": "2026-07-01T00:00:00",
    }
    kwargs.update(overrides)
    return PositionLeg(**kwargs)


def _pos(*legs: PositionLeg, **overrides: Any) -> Position:
    """Build a Position with the given legs."""
    kwargs: dict[str, Any] = {
        "id": 100,
        "run_id": "r1",
        "opened_at": "2026-07-01T00:00:00",
        "legs": list(legs),
    }
    kwargs.update(overrides)
    return Position(**kwargs)


class TestPositionLegGrossPnl:
    """Regression for the 2026-07-09 false stop-loss "profit" incident.

    ``entry_price``/``mark_price`` are always the traded token's own
    price (YES or NO), so P&L must use the same formula for both
    directions — a NO leg does not profit when its own price falls.
    The pre-fix formula reported a real ~$24.71 loss as a +$16.96
    "profit" for exactly this reason.
    """

    def test_no_leg_loses_money_when_price_falls(self) -> None:
        leg = _leg(
            direction="NO",
            entry_price=0.0240,
            cost_usdc=50.0,
            current_price=0.0140,
        )
        assert leg.gross_pnl is not None
        assert leg.gross_pnl < 0

    def test_yes_and_no_legs_agree_given_the_same_prices(self) -> None:
        yes_leg = _leg(direction="YES", entry_price=0.30, cost_usdc=100.0, current_price=0.45)
        no_leg = _leg(direction="NO", entry_price=0.30, cost_usdc=100.0, current_price=0.45)
        assert yes_leg.gross_pnl == no_leg.gross_pnl

    def test_position_4_incident_reproduction(self) -> None:
        leg = _leg(
            direction="NO",
            entry_price=0.0240,
            cost_usdc=50.0,
            fees_paid=2.4400 + 1.4379,
            status="closed",
            exit_price=0.0140,
        )
        assert leg.net_pnl is not None
        assert leg.net_pnl < 0
        assert leg.net_pnl == pytest.approx(-24.7112, abs=0.001)


class TestPositionResolutionOutcomeNone:
    """No leg carries a resolution outcome → aggregate is None."""

    def test_no_legs(self) -> None:
        assert _pos().resolution_outcome is None

    def test_legs_open_with_no_resolution(self) -> None:
        pos = _pos(_leg(), _leg(id=2, token_id="tok2", direction="NO"))
        assert pos.resolution_outcome is None


class TestPositionResolutionOutcomeWon:
    """All resolved legs are ``"won"`` → position aggregate is ``"won"``."""

    def test_single_leg_won(self) -> None:
        leg = _leg(resolution_outcome="won", payout_usdc=2.0)
        pos = _pos(leg)
        assert pos.resolution_outcome == "won"
        assert pos.resolution_payout_usdc == 2.0

    def test_multi_leg_all_won(self) -> None:
        pos = _pos(
            _leg(id=1, resolution_outcome="won", payout_usdc=2.0),
            _leg(id=2, token_id="tok2", direction="NO", resolution_outcome="won", payout_usdc=3.0),
        )
        assert pos.resolution_outcome == "won"
        assert pos.resolution_payout_usdc == 5.0

    def test_won_mixed_with_open_leg(self) -> None:
        """An unresolved leg doesn't change the aggregate (only resolved legs count)."""
        pos = _pos(
            _leg(id=1, resolution_outcome="won", payout_usdc=2.0),
            _leg(id=2, token_id="tok2", direction="NO"),  # still open, no resolution
        )
        assert pos.resolution_outcome == "won"
        assert pos.resolution_payout_usdc == 2.0

    def test_won_mixed_with_clob_closed_leg(self) -> None:
        """A leg closed via the CLOB SELL path (no resolution_outcome, status='closed')
        is ignored for the resolution aggregate."""
        pos = _pos(
            _leg(id=1, resolution_outcome="won", payout_usdc=2.0),
            _leg(id=2, token_id="tok2", direction="NO", status="closed", exit_price=0.55),
        )
        assert pos.resolution_outcome == "won"
        assert pos.resolution_payout_usdc == 2.0


class TestPositionResolutionOutcomeLost:
    """All resolved legs are ``"lost"`` → position aggregate is ``"lost"``."""

    def test_single_leg_lost(self) -> None:
        leg = _leg(resolution_outcome="lost", payout_usdc=0.0)
        pos = _pos(leg)
        assert pos.resolution_outcome == "lost"
        assert pos.resolution_payout_usdc == 0.0

    def test_multi_leg_all_lost(self) -> None:
        pos = _pos(
            _leg(id=1, resolution_outcome="lost", payout_usdc=0.0),
            _leg(id=2, token_id="tok2", direction="NO", resolution_outcome="lost", payout_usdc=0.0),
        )
        assert pos.resolution_outcome == "lost"
        assert pos.resolution_payout_usdc == 0.0


class TestPositionResolutionOutcomeMixed:
    """At least one won and one lost → position aggregate is ``"mixed"``."""

    def test_one_won_one_lost(self) -> None:
        pos = _pos(
            _leg(id=1, resolution_outcome="won", payout_usdc=2.0),
            _leg(id=2, token_id="tok2", direction="NO", resolution_outcome="lost", payout_usdc=0.0),
        )
        assert pos.resolution_outcome == "mixed"
        assert pos.resolution_payout_usdc == 2.0


class TestPositionResolutionOutcomeInvalid:
    """Any ``"invalid"`` leg → position aggregate is ``"invalid"`` (most severe)."""

    def test_invalid_alone(self) -> None:
        leg = _leg(resolution_outcome="invalid", payout_usdc=0.0)
        pos = _pos(leg)
        assert pos.resolution_outcome == "invalid"
        assert pos.resolution_payout_usdc == 0.0

    def test_invalid_overrides_won(self) -> None:
        """An invalid leg dominates a won leg in the aggregate."""
        pos = _pos(
            _leg(id=1, resolution_outcome="won", payout_usdc=2.0),
            _leg(
                id=2, token_id="tok2", direction="NO", resolution_outcome="invalid", payout_usdc=0.0
            ),
        )
        assert pos.resolution_outcome == "invalid"
        assert pos.resolution_payout_usdc == 2.0

    def test_invalid_overrides_lost(self) -> None:
        pos = _pos(
            _leg(id=1, resolution_outcome="lost", payout_usdc=0.0),
            _leg(
                id=2, token_id="tok2", direction="NO", resolution_outcome="invalid", payout_usdc=0.0
            ),
        )
        assert pos.resolution_outcome == "invalid"


class TestPositionResolutionPayoutDefaults:
    """Payout aggregation edge cases."""

    def test_zero_when_no_resolved_legs(self) -> None:
        pos = _pos(_leg())
        assert pos.resolution_payout_usdc == 0.0

    def test_handles_leg_with_resolution_outcome_but_null_payout(self) -> None:
        """Defensive: a leg marked resolved but with NULL payout is skipped, not crashed on."""
        pos = _pos(
            _leg(id=1, resolution_outcome="won"),  # payout_usdc=None
            _leg(id=2, token_id="tok2", direction="NO", resolution_outcome="won", payout_usdc=1.5),
        )
        assert pos.resolution_outcome == "won"
        assert pos.resolution_payout_usdc == 1.5


class TestCloseReason:
    """The close reason enum carries the expected string values."""

    def test_values(self) -> None:
        from weather_forecast.models.position import CloseReason

        assert CloseReason.MANUAL.value == "manual"
        assert CloseReason.TAKE_PROFIT.value == "take_profit"
        assert CloseReason.STOP_LOSS.value == "stop_loss"
        assert CloseReason.RESOLUTION.value == "resolution"


class TestPositionFromDbRows:
    """Loading a position from DB rows populates the close reason."""

    def test_close_reason_loaded(self) -> None:
        pos = Position.from_db_rows(
            {
                "id": 1,
                "run_id": "r1",
                "status": "closed",
                "opened_at": "2026-07-01T00:00:00",
                "closed_at": "2026-07-02T00:00:00",
                "close_reason": "take_profit",
                "target_delta": 0.20,
                "stop_loss_delta": 0.20,
            },
            [
                {
                    "id": 10,
                    "position_id": 1,
                    "condition_id": "c1",
                    "token_id": "tok1",
                    "direction": "YES",
                    "entry_price": 0.50,
                    "current_price": 0.55,
                    "exit_price": 0.75,
                    "cost_usdc": 1.0,
                    "shares": 2.0,
                    "fee_rate": None,
                    "fees_paid": 0.0,
                    "order_id": None,
                    "status": "closed",
                    "opened_at": "2026-07-01T00:00:00",
                    "closed_at": "2026-07-02T00:00:00",
                    "resolution_outcome": None,
                    "payout_usdc": None,
                    "simulated": 0,
                }
            ],
        )
        assert pos.close_reason == "take_profit"

    def test_invalid_close_reason_ignored(self) -> None:
        """Unknown reasons are treated as None so bad data doesn't crash the loader."""
        pos = Position.from_db_rows(
            {
                "id": 1,
                "run_id": "r1",
                "status": "closed",
                "opened_at": "2026-07-01T00:00:00",
                "closed_at": "2026-07-02T00:00:00",
                "close_reason": "bogus",
                "target_delta": 0.20,
                "stop_loss_delta": 0.20,
            },
            [],
        )
        assert pos.close_reason is None
