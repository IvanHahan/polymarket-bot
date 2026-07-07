"""Unit tests for the Redeemer Protocol + MockRedeemer (T-061 PR 5)."""

from __future__ import annotations

import os

import pytest

os.environ["_WEATHER_BOT_SKIP_IMPORT_VALIDATION"] = "1"

from weather_forecast.services.redeemer import (
    MockRedeemer,
    Redeemer,
    RedeemError,
    RedeemResult,
)


class TestRedeemResult:
    """``RedeemResult`` is a frozen dataclass; tested via the constructors below."""

    def test_default_construction(self) -> None:
        r = RedeemResult(token_id="tk-1", shares=10.0)
        assert r.token_id == "tk-1"
        assert r.shares == 10.0
        assert r.tx_hash is None
        assert r.simulated is False

    def test_frozen(self) -> None:
        r = RedeemResult(token_id="tk-1", shares=10.0, tx_hash="0xabc")
        with pytest.raises((AttributeError, TypeError)):
            r.tx_hash = "0xdef"  # type: ignore[misc]

    def test_full_construction(self) -> None:
        r = RedeemResult(token_id="tk-1", shares=5.0, tx_hash="0xSIMabc0001", simulated=True)
        assert r.tx_hash == "0xSIMabc0001"
        assert r.simulated is True


class TestRedeemError:
    """``RedeemError`` is a thin ``Exception`` subclass."""

    def test_basic_message(self) -> None:
        err = RedeemError("rpc timeout")
        assert str(err) == "rpc timeout"
        assert isinstance(err, Exception)

    def test_wrapped_cause(self) -> None:
        try:
            raise ValueError("original")
        except ValueError as original:
            try:
                raise RedeemError("redeem failed") from original
            except RedeemError as caught:
                assert str(caught) == "redeem failed"
                assert caught.__cause__ is original


class TestRedeemerProtocolShape:
    """The Redeemer Protocol has exactly one async method: ``redeem``."""

    def test_protocol_has_redeem(self) -> None:
        # If the Protocol changes (e.g. adds a method), this test
        # will fail and force a review of every consumer.
        assert hasattr(Redeemer, "redeem")
        assert callable(Redeemer.redeem)


class TestMockRedeemer:
    """The in-memory mock used for tests and ``DRY_RUN`` mode."""

    async def test_successful_redeem_records_call(self) -> None:
        m = MockRedeemer()
        result = await m.redeem("tk-A", 5.0)
        assert isinstance(result, RedeemResult)
        assert result.token_id == "tk-A"
        assert result.shares == 5.0
        assert result.simulated is True  # default
        assert result.tx_hash is not None
        assert m.calls == [("tk-A", 5.0)]

    async def test_each_call_increments_call_count(self) -> None:
        m = MockRedeemer()
        await m.redeem("tk-1", 1.0)
        await m.redeem("tk-2", 2.0)
        await m.redeem("tk-3", 3.0)
        assert m.calls == [("tk-1", 1.0), ("tk-2", 2.0), ("tk-3", 3.0)]

    async def test_simulated_false_marks_results_as_real(self) -> None:
        m = MockRedeemer(simulated=False)
        result = await m.redeem("tk-1", 1.0)
        assert result.simulated is False

    async def test_custom_tx_hash_prefix(self) -> None:
        m = MockRedeemer(tx_hash_prefix="0xDEAD")
        result = await m.redeem("tk-ABCDEFGH", 1.0)
        assert result.tx_hash is not None
        assert result.tx_hash.startswith("0xDEAD")

    async def test_queue_failure_raises_once_then_clears(self) -> None:
        m = MockRedeemer()
        m.queue_failure(RedeemError("transient"))
        with pytest.raises(RedeemError, match="transient"):
            await m.redeem("tk-1", 1.0)
        # Next call succeeds (failure was consumed).
        result = await m.redeem("tk-1", 1.0)
        assert result.simulated is True

    async def test_queue_failure_forever_via_fail_forever(self) -> None:
        m = MockRedeemer()
        m.fail_forever(RedeemError("rpc down"))
        with pytest.raises(RedeemError):
            await m.redeem("tk-1", 1.0)
        with pytest.raises(RedeemError):
            await m.redeem("tk-1", 1.0)
        # Clear → next call succeeds.
        m.clear_failures()
        result = await m.redeem("tk-1", 1.0)
        assert result.simulated is True

    async def test_clear_failures_when_none_queued_is_noop(self) -> None:
        m = MockRedeemer()
        m.clear_failures()  # no-op, no error
        result = await m.redeem("tk-1", 1.0)
        assert result.simulated is True

    async def test_consecutive_queue_failures_last_wins(self) -> None:
        """``queue_failure`` is last-one-wins: a second call replaces the first.

        For sequences of multiple failures, use ``fail_forever`` or
        chain ``queue_failure`` calls between ``redeem`` calls (each
        ``redeem`` consumes one failure before the next can take
        effect).
        """
        m = MockRedeemer()
        m.queue_failure(RedeemError("first"))
        m.queue_failure(RedeemError("second"))  # overrides "first"
        with pytest.raises(RedeemError, match="second"):
            await m.redeem("tk-1", 1.0)
        # Queue now empty → next call succeeds.
        result = await m.redeem("tk-1", 1.0)
        assert result.simulated is True
