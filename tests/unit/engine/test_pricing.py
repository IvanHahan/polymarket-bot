"""Unit tests for book-derived mark pricing helpers."""

from __future__ import annotations

import pytest

from weather_forecast.engine.pricing import (
    best_ask_from_book_side_levels,
    is_plausible_mark_for_entry,
    mark_from_book_side_levels,
    mark_from_top_of_book,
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
