"""Unit tests for book-derived mark pricing helpers."""

from __future__ import annotations

import pytest

from weather_forecast.engine.pricing import (
    best_ask_from_book_side_levels,
    buy_vwap_for_usdc,
    is_plausible_mark_for_entry,
    mark_from_book_side_levels,
    mark_from_top_of_book,
    recent_buy_usdc,
)


class TestMarkFromTopOfBook:
    def test_tight_spread_uses_midpoint(self) -> None:
        assert mark_from_top_of_book(0.4, 0.6) == 0.5

    def test_zero_bid_placeholder_ask_returns_none(self) -> None:
        assert mark_from_top_of_book(0.0, 1.0) is None

    def test_zero_bid_real_ask_uses_ask(self) -> None:
        assert mark_from_top_of_book(0.0, 0.001) == pytest.approx(0.001)

    def test_wide_spread_returns_none(self) -> None:
        assert mark_from_top_of_book(0.001, 0.999) is None


class TestMarkFromBookSideLevels:
    def test_ws_shape_scans_best_levels(self) -> None:
        bids = [{"price": "0.001"}, {"price": "0.002"}]
        asks = [{"price": "0.999"}, {"price": "0.026"}]
        assert mark_from_book_side_levels(bids, asks) == pytest.approx(0.014)

    def test_rest_shape_scans_best_levels(self) -> None:
        bids = [["0.001", "10"], ["0.002", "5"]]
        asks = [["0.999", "10"], ["0.026", "5"]]
        assert mark_from_book_side_levels(bids, asks) == pytest.approx(0.014)

    def test_ask_only_uses_best_ask(self) -> None:
        asks = [["0.999", "10"], ["0.001", "100"]]
        assert mark_from_book_side_levels([], asks) == pytest.approx(0.001)


class TestIsPlausibleMarkForEntry:
    def test_rejects_bogus_half_dollar_on_penny_entry(self) -> None:
        assert is_plausible_mark_for_entry(0.0145, 0.50) is False

    def test_accepts_small_move_on_penny_entry(self) -> None:
        assert is_plausible_mark_for_entry(0.0145, 0.0200) is True

    def test_accepts_normal_entries_without_extra_guard(self) -> None:
        assert is_plausible_mark_for_entry(0.50, 0.75) is True


class TestBestAskFromBook:
    def test_lowest_ask(self) -> None:
        assert best_ask_from_book_side_levels([[0.40, 10], [0.35, 5]]) == 0.35

    def test_dict_levels(self) -> None:
        assert best_ask_from_book_side_levels([{"price": "0.22", "size": "1"}]) == 0.22

    def test_empty_or_placeholder(self) -> None:
        assert best_ask_from_book_side_levels([]) is None
        assert best_ask_from_book_side_levels([[1.0, 1]]) is None


class TestBuyVwapForUsdc:
    def test_fills_within_best_level(self) -> None:
        asks = [{"price": "0.70", "size": "100"}, {"price": "0.60", "size": "100"}]
        assert buy_vwap_for_usdc(asks, 20.0) == pytest.approx(0.60)

    def test_walks_multiple_levels(self) -> None:
        # $6 at 0.60 buys 10 shares, remaining $14 at 0.70 buys 20 shares.
        asks = [["0.70", "100"], ["0.60", "10"]]
        assert buy_vwap_for_usdc(asks, 20.0) == pytest.approx(20.0 / 30.0)

    def test_insufficient_depth_returns_none(self) -> None:
        assert buy_vwap_for_usdc([["0.66", "5"]], 20.0) is None

    def test_bid_only_book_is_unfillable(self) -> None:
        assert buy_vwap_for_usdc([], 20.0) is None

    def test_placeholder_asks_ignored(self) -> None:
        assert buy_vwap_for_usdc([["1.0", "1000"]], 20.0) is None


class TestRecentBuyUsdc:
    def test_sums_buys_near_the_ask(self) -> None:
        now = 1_700_000_000.0
        trades = [
            {"side": "BUY", "outcome": "No", "price": "0.56", "size": "10", "timestamp": now - 60},
            {"side": "BUY", "outcome": "No", "price": "0.90", "size": "100", "timestamp": now - 60},
            {
                "side": "SELL",
                "outcome": "No",
                "price": "0.56",
                "size": "100",
                "timestamp": now - 60,
            },
            {
                "side": "BUY",
                "outcome": "Yes",
                "price": "0.56",
                "size": "100",
                "timestamp": now - 60,
            },
            {"side": "BUY", "outcome": "No", "price": "0.99", "size": "100", "timestamp": now - 60},
            {
                "side": "BUY",
                "outcome": "No",
                "price": "0.55",
                "size": "10",
                "timestamp": now - 7 * 3600,
            },
        ]
        assert recent_buy_usdc(
            trades,
            outcome="NO",
            now_ts=now,
            window_seconds=6 * 3600,
            near_price=0.56,
            price_band=0.10,
        ) == pytest.approx(5.6)

    def test_empty_tape_is_zero(self) -> None:
        assert (
            recent_buy_usdc(
                [],
                outcome="NO",
                now_ts=1.0,
                window_seconds=3600,
                near_price=0.56,
                price_band=0.10,
            )
            == 0.0
        )
