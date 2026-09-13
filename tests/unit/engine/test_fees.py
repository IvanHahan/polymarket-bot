"""Unit tests for the Polymarket taker-fee calculation helpers.

The fee math here is the single source of truth for fee estimates on
the client side (the CLOB itself applies the fee at match time — we
just project it forward for PnL tracking). These tests pin the formula
``fee = C * feeRate * p * (1 - p)`` and the per-category rate
resolution against the Polymarket schedule.
"""

from __future__ import annotations

import os

import pytest

os.environ["_WEATHER_BOT_SKIP_IMPORT_VALIDATION"] = "1"

from weather_forecast.engine.fees import (
    FeesConfig,
    compute_taker_fee,
    open_fee_drag,
    resolve_fee_rate,
)

# ---------------------------------------------------------------------------
# compute_taker_fee
# ---------------------------------------------------------------------------


class TestComputeTakerFee:
    """``compute_taker_fee`` implements the Polymarket taker-fee formula."""

    def test_zero_size_yields_zero_fee(self) -> None:
        """A zero-share fill has no fee regardless of price or rate."""
        assert compute_taker_fee(0.0, 0.5, 0.05) == 0.0
        assert compute_taker_fee(0.0, 0.99, 0.07) == 0.0

    def test_zero_rate_yields_zero_fee(self) -> None:
        """A zero fee rate (e.g. geopolitics markets) charges nothing."""
        assert compute_taker_fee(100.0, 0.5, 0.0) == 0.0
        assert compute_taker_fee(10.0, 0.7, 0.0) == 0.0

    def test_negative_size_clamped_to_zero(self) -> None:
        """A negative size is a malformed input — treated as zero fee."""
        # Polymarket's order validation already rejects negative size;
        # the helper just must not produce a negative fee number.
        assert compute_taker_fee(-5.0, 0.5, 0.05) == 0.0

    def test_formula_at_50_percent(self) -> None:
        """At p=0.5 the formula peaks at 0.25 * C * rate (100 shares @ 5% = $1.25)."""
        # 100 * 0.05 * 0.5 * 0.5 = 1.25
        assert compute_taker_fee(100.0, 0.5, 0.05) == pytest.approx(1.25)
        # 100 * 0.07 * 0.5 * 0.5 = 1.75 (crypto)
        assert compute_taker_fee(100.0, 0.5, 0.07) == pytest.approx(1.75)
        # 100 * 0.03 * 0.5 * 0.5 = 0.75 (sports)
        assert compute_taker_fee(100.0, 0.5, 0.03) == pytest.approx(0.75)

    def test_formula_symmetric_around_half(self) -> None:
        """A 30¢ trade incurs the same dollar fee as a 70¢ trade."""
        # 100 * 0.05 * 0.3 * 0.7 = 1.05
        assert compute_taker_fee(100.0, 0.3, 0.05) == pytest.approx(1.05)
        # 100 * 0.05 * 0.7 * 0.3 = 1.05 (same)
        assert compute_taker_fee(100.0, 0.7, 0.05) == pytest.approx(1.05)

    def test_formula_at_extremes(self) -> None:
        """At p→0 or p→1 the fee approaches zero (vanishing payoff)."""
        # 100 * 0.05 * 0.01 * 0.99 = 0.0495
        assert compute_taker_fee(100.0, 0.01, 0.05) == pytest.approx(0.0495)
        # 100 * 0.05 * 0.99 * 0.01 = 0.0495
        assert compute_taker_fee(100.0, 0.99, 0.05) == pytest.approx(0.0495)

    def test_fee_scales_linearly_with_size(self) -> None:
        """Doubling the size doubles the fee at a fixed price and rate."""
        small = compute_taker_fee(50.0, 0.5, 0.05)
        big = compute_taker_fee(100.0, 0.5, 0.05)
        assert big == pytest.approx(2 * small)

    def test_fee_never_negative(self) -> None:
        """The result is non-negative for any valid (size, price, rate)."""
        for size in (1.0, 10.0, 100.0, 1000.0):
            for price in (0.01, 0.3, 0.5, 0.7, 0.99):
                for rate in (0.0, 0.03, 0.05, 0.07):
                    assert compute_taker_fee(size, price, rate) >= 0.0


# ---------------------------------------------------------------------------
# resolve_fee_rate
# ---------------------------------------------------------------------------


class TestResolveFeeRate:
    """``resolve_fee_rate`` looks up the per-category fee rate from config."""

    def test_known_category_returns_configured_rate(self) -> None:
        """A category in the config map returns its configured rate."""
        cfg = FeesConfig()
        assert resolve_fee_rate("weather", cfg) == 0.05
        assert resolve_fee_rate("crypto", cfg) == 0.07
        assert resolve_fee_rate("sports", cfg) == 0.03
        assert resolve_fee_rate("geopolitics", cfg) == 0.0

    def test_unknown_category_falls_back_to_default(self) -> None:
        """An unknown category returns ``FeesConfig.default``."""
        cfg = FeesConfig(default=0.05)
        assert resolve_fee_rate("mystery-category", cfg) == 0.05

    def test_none_category_falls_back_to_default(self) -> None:
        """A ``None`` category (e.g. uncached market) hits the default."""
        cfg = FeesConfig(default=0.05)
        assert resolve_fee_rate(None, cfg) == 0.05

    def test_empty_string_category_falls_back_to_default(self) -> None:
        """An empty-string category also hits the default (no match)."""
        cfg = FeesConfig(default=0.05)
        assert resolve_fee_rate("", cfg) == 0.05

    def test_custom_default_takes_effect(self) -> None:
        """A custom ``default`` value flows through the fallback path."""
        cfg = FeesConfig(default=0.10)
        assert resolve_fee_rate("not-a-real-category", cfg) == 0.10
        assert resolve_fee_rate(None, cfg) == 0.10

    def test_custom_by_category_overrides_default(self) -> None:
        """A custom category map can override the schedule entries."""
        cfg = FeesConfig(
            by_category={"weather": 0.99, "geopolitics": 0.42},
            default=0.01,
        )
        assert resolve_fee_rate("weather", cfg) == 0.99
        assert resolve_fee_rate("geopolitics", cfg) == 0.42
        # Other schedule categories are gone in this custom config;
        # unknown keys fall back to ``default``.
        assert resolve_fee_rate("crypto", cfg) == 0.01


class TestOpenFeeDrag:
    """``open_fee_drag`` is fee/cost when buying at ``price``."""

    def test_weather_mid_price(self) -> None:
        # fee/cost = 0.05 * (1 - 0.5) = 0.025
        assert open_fee_drag(0.5, 0.05) == pytest.approx(0.025)

    def test_cheap_ticket_drag_is_larger(self) -> None:
        # At 10¢, drag is 0.05 * 0.9 = 0.045 of stake.
        assert open_fee_drag(0.10, 0.05) == pytest.approx(0.045)

    def test_zero_rate_or_bad_price(self) -> None:
        assert open_fee_drag(0.5, 0.0) == 0.0
        assert open_fee_drag(0.0, 0.05) == 0.0
        assert open_fee_drag(1.0, 0.05) == 0.0
