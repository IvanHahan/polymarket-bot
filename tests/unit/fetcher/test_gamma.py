from __future__ import annotations

import time
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest
import respx

from weather_forecast.fetcher.gamma import (
    CACHE_TTL_SECONDS,
    DEFAULT_LIMIT,
    GAMMA_API_BASE,
    GammaAPIError,
    GammaClient,
    _GAMMA_PAGE_SIZE,
)
from weather_forecast.models.market import Market, MarketList, parse_question
from weather_forecast.models.resolution import MarketResolution

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def sample_market_json() -> dict[str, Any]:
    """Return a single valid weather market from the Gamma API.

    This matches the shape of a Polymarket event sub-market as of 2026-07:
    the question is in the real "Will the highest temperature in X be Y°C?"
    format, and ``clobTokenIds`` is a JSON-encoded string of CLOB token IDs.
    """
    return {
        "conditionId": "cond-001",
        "question": "Will the highest temperature in London be 18°C on June 5?",
        "outcomes": ["Yes", "No"],
        "outcomePrices": ["0.18", "0.82"],
        "clobTokenIds": '["token-yes-001", "token-no-001"]',
        "liquidity": 12500.50,
        "endDate": "2025-06-05T23:59:59Z",
        "active": True,
        "closed": False,
    }


@pytest.fixture
def sample_market_list_json(sample_market_json: dict[str, Any]) -> list[dict[str, Any]]:
    """Return a list of weather markets."""
    m2 = {
        **sample_market_json,
        "conditionId": "cond-002",
        "question": "Highest temperature in New York on June 6 — will it be 22 degrees?",
        "liquidity": 800.0,
        "expirationDate": "2025-06-06T23:59:59Z",
    }
    m3 = {
        **sample_market_json,
        "conditionId": "cond-003",
        "question": "Highest temperature in Tokyo on June 7 — will it reach 25°C?",
        "liquidity": 200.0,
        "expirationDate": "2025-06-07T23:59:59Z",
    }
    return [sample_market_json, m2, m3]


@pytest.fixture
def gamma_client() -> GammaClient:
    """Return a GammaClient with default settings."""
    return GammaClient(min_liquidity=500.0)


# ---------------------------------------------------------------------------
# Question parsing tests
# ---------------------------------------------------------------------------


class TestParseQuestion:
    """Tests for heuristic question text parsing."""

    def test_extract_city_london(self) -> None:
        """City 'London' is extracted from a standard question."""
        q = "Highest temperature in London on June 5 — will it be 18°C?"
        result = parse_question(q)
        assert result.city == "London"

    def test_extract_city_new_york(self) -> None:
        """City 'New York' is extracted correctly with space preserved."""
        q = "Highest temperature in New York on June 6 — will it be 22°C?"
        result = parse_question(q)
        assert result.city == "New York"

    def test_extract_polymarket_temperature_format(self) -> None:
        """Parse the real Polymarket city-temperature bucket format."""
        from weather_forecast.models.market import BucketKind

        q = "Will the highest temperature in London be 22°C or below?"
        result = parse_question(q)
        assert result.city == "London"
        assert result.bucket_temp == 22.0
        assert result.bucket_kind == BucketKind.AT_MOST

    def test_extract_polymarket_exact_temperature(self) -> None:
        """Parse the exact-value form (e.g. 'Will ... be 23°C?')."""
        from weather_forecast.models.market import BucketKind

        q = "Will the highest temperature in London be 23°C on July 3?"
        result = parse_question(q)
        assert result.city == "London"
        assert result.bucket_temp == 23.0
        assert result.bucket_kind == BucketKind.EXACT

    def test_extract_or_above_kind(self) -> None:
        """'or above' maps to AT_LEAST."""
        from weather_forecast.models.market import BucketKind

        q = "Will the highest temperature in London be 22°C or above?"
        result = parse_question(q)
        assert result.bucket_kind == BucketKind.AT_LEAST
        assert result.bucket_temp == 22.0

    def test_lowest_temperature_metric(self) -> None:
        """'lowest temperature' questions map to TempMetric.LOW."""
        from weather_forecast.models.market import TempMetric

        q = "Will the lowest temperature in London be 22°C or higher on July 22?"
        result = parse_question(q)
        assert result.city == "London"
        assert result.bucket_temp == 22.0
        assert result.metric is TempMetric.LOW

    def test_highest_temperature_metric(self) -> None:
        """'highest temperature' questions map to TempMetric.HIGH."""
        from weather_forecast.models.market import TempMetric

        q = "Will the highest temperature in Seoul be 30°C or higher on July 23?"
        result = parse_question(q)
        assert result.metric is TempMetric.HIGH

    def test_extract_or_higher_kind(self) -> None:
        """'or higher' maps to AT_LEAST."""
        from weather_forecast.models.market import BucketKind

        q = "Will New York hit 30°C or higher?"
        result = parse_question(q)
        assert result.bucket_kind == BucketKind.AT_LEAST

    def test_extract_at_least_kind(self) -> None:
        """'at least' maps to AT_LEAST."""
        from weather_forecast.models.market import BucketKind

        q = "Will London see at least 20°C?"
        result = parse_question(q)
        assert result.bucket_kind == BucketKind.AT_LEAST

    def test_extract_bare_above_kind(self) -> None:
        """Bare 'above' (without 'or') maps to ABOVE."""
        from weather_forecast.models.market import BucketKind

        q = "Will the temperature in London stay above 15°C?"
        result = parse_question(q)
        assert result.bucket_kind == BucketKind.ABOVE
        assert result.bucket_temp == 15.0

    def test_extract_bare_below_kind(self) -> None:
        """Bare 'below' maps to BELOW."""
        from weather_forecast.models.market import BucketKind

        q = "Will the temperature in Paris fall below 10 degrees?"
        result = parse_question(q)
        assert result.bucket_kind == BucketKind.BELOW
        assert result.bucket_temp == 10.0

    def test_extract_city_tokyo(self) -> None:
        """City 'Tokyo' is extracted from a question."""
        q = "Highest temperature in Tokyo on June 7 — will it be 25°C?"
        result = parse_question(q)
        assert result.city == "Tokyo"

    def test_extract_bucket_temp_standard(self) -> None:
        """Temperature with degree symbol is extracted."""
        q = "Highest temperature in London on June 5 — will it be 18°C?"
        result = parse_question(q)
        assert result.bucket_temp == 18.0

    def test_extract_bucket_temp_degrees_word(self) -> None:
        """Temperature with 'degrees' word is extracted."""
        q = "Highest temperature in New York on June 6 — will it be 22 degrees?"
        result = parse_question(q)
        assert result.bucket_temp == 22.0

    def test_extract_bucket_temp_reach(self) -> None:
        """Temperature after 'reach' keyword is extracted."""
        q = "Highest temperature in Tokyo on June 7 — will it reach 25°C?"
        result = parse_question(q)
        assert result.bucket_temp == 25.0

    def test_extract_bucket_temp_above(self) -> None:
        """Temperature after 'above' keyword is extracted."""
        q = "Will the temperature in London stay above 15°C?"
        result = parse_question(q)
        assert result.bucket_temp == 15.0

    def test_extract_bucket_temp_below(self) -> None:
        """Temperature after 'below' keyword is extracted."""
        q = "Will the temperature in Paris fall below 10 degrees?"
        result = parse_question(q)
        assert result.bucket_temp == 10.0

    def test_extract_bucket_temp_at_least(self) -> None:
        """Temperature after 'at least' keyword is extracted."""
        q = "Will London see at least 20°C?"
        result = parse_question(q)
        assert result.bucket_temp == 20.0

    def test_extract_bucket_temp_or_higher(self) -> None:
        """Temperature before 'or higher' is extracted."""
        q = "Will New York hit 30°C or higher?"
        result = parse_question(q)
        assert result.bucket_temp == 30.0

    def test_extract_bucket_temp_negative(self) -> None:
        """Negative temperature values are extracted."""
        q = "Will it be -5°C in Moscow?"
        result = parse_question(q)
        assert result.bucket_temp == -5.0

    def test_extract_bucket_temp_decimal(self) -> None:
        """Decimal temperature values are extracted."""
        q = "Will it be 18.5°C in London?"
        result = parse_question(q)
        assert result.bucket_temp == 18.5

    def test_unknown_city_returns_none(self) -> None:
        """Unknown city name returns None for city."""
        q = "Highest temperature in Unknownville on June 5 — will it be 18°C?"
        result = parse_question(q)
        assert result.city is None
        assert result.bucket_temp == 18.0

    def test_no_temp_returns_none(self) -> None:
        """Question without temperature returns None for bucket_temp."""
        q = "Will it rain in London today?"
        result = parse_question(q)
        assert result.city == "London"
        assert result.bucket_temp is None

    def test_seattle_known_city(self) -> None:
        q = "Will the highest temperature in Seattle be between 64-65°F on August 28?"
        result = parse_question(q)
        assert result.city == "Seattle"

    def test_nyc_abbreviation(self) -> None:
        q = "Will the highest temperature in NYC be 80°F on August 28?"
        result = parse_question(q)
        assert result.city == "New York"
        """Custom city set overrides the default list."""
        q = "Temperature in CustomCity — will it be 20°C?"
        result = parse_question(q, known_cities={"customcity"})
        assert result.city == "Customcity"

    def test_city_case_insensitive(self) -> None:
        """City matching is case-insensitive."""
        q = "Highest temperature in LONDON on June 5 — will it be 18°C?"
        result = parse_question(q)
        assert result.city == "London"


class TestIsFahrenheitRangeMarket:
    def test_detects_between_fahrenheit(self) -> None:
        from weather_forecast.models.market import is_fahrenheit_range_market

        q = "Will the highest temperature in Dallas be between 104-105°F on August 20?"
        assert is_fahrenheit_range_market(q) is True

    def test_exact_celsius_not_range(self) -> None:
        from weather_forecast.models.market import is_fahrenheit_range_market

        q = "Will the highest temperature in London be 22°C on August 20?"
        assert is_fahrenheit_range_market(q) is False


# ---------------------------------------------------------------------------
# Market model tests
# ---------------------------------------------------------------------------


class TestMarketList:
    """Tests for MarketList collection helpers."""

    @pytest.fixture
    def three_markets(self) -> MarketList:
        """Return a MarketList with three markets of varying liquidity."""
        base_time = datetime(2025, 6, 5, 23, 59, 59, tzinfo=UTC)
        return MarketList(
            markets=[
                Market(
                    condition_id="c1",
                    question="Q1",
                    city="London",
                    bucket_temp=18.0,
                    token_ids={"Yes": "t1", "No": "t2"},
                    outcome_prices={"Yes": 0.18, "No": 0.82},
                    liquidity=12500.0,
                    expiration_date=base_time,
                ),
                Market(
                    condition_id="c2",
                    question="Q2",
                    city="New York",
                    bucket_temp=22.0,
                    token_ids={"Yes": "t3", "No": "t4"},
                    outcome_prices={"Yes": 0.25, "No": 0.75},
                    liquidity=800.0,
                    expiration_date=base_time,
                ),
                Market(
                    condition_id="c3",
                    question="Q3",
                    city="Tokyo",
                    bucket_temp=25.0,
                    token_ids={"Yes": "t5", "No": "t6"},
                    outcome_prices={"Yes": 0.30, "No": 0.70},
                    liquidity=200.0,
                    expiration_date=base_time,
                ),
            ]
        )

    def test_filter_by_liquidity(self, three_markets: MarketList) -> None:
        """Only markets with liquidity >= threshold are kept."""
        filtered = three_markets.filter_by_liquidity(500.0)
        assert len(filtered) == 2
        assert all(m.liquidity >= 500.0 for m in filtered)

    def test_filter_by_liquidity_high_threshold(self, three_markets: MarketList) -> None:
        """High threshold excludes more markets."""
        filtered = three_markets.filter_by_liquidity(1000.0)
        assert len(filtered) == 1
        assert filtered[0].condition_id == "c1"

    def test_filter_by_liquidity_zero(self, three_markets: MarketList) -> None:
        """Threshold of zero keeps all markets."""
        filtered = three_markets.filter_by_liquidity(0.0)
        assert len(filtered) == 3

    def test_filter_by_city(self, three_markets: MarketList) -> None:
        """City filter is case-insensitive."""
        filtered = three_markets.filter_by_city("london")
        assert len(filtered) == 1
        assert filtered[0].city == "London"

    def test_filter_by_city_no_match(self, three_markets: MarketList) -> None:
        """City filter returns empty list when no match."""
        filtered = three_markets.filter_by_city("Paris")
        assert len(filtered) == 0

    def test_filter_by_bucket_temp(self, three_markets: MarketList) -> None:
        """Bucket temperature filter matches exact value."""
        filtered = three_markets.filter_by_bucket_temp(22.0)
        assert len(filtered) == 1
        assert filtered[0].bucket_temp == 22.0

    def test_len(self, three_markets: MarketList) -> None:
        """len() returns the number of markets."""
        assert len(three_markets) == 3

    def test_iteration(self, three_markets: MarketList) -> None:
        """MarketList is iterable."""
        ids = [m.condition_id for m in three_markets]
        assert ids == ["c1", "c2", "c3"]

    def test_indexing(self, three_markets: MarketList) -> None:
        """MarketList supports index access."""
        assert three_markets[0].condition_id == "c1"
        assert three_markets[2].condition_id == "c3"


# ---------------------------------------------------------------------------
# GammaClient tests
# ---------------------------------------------------------------------------


class TestGammaClientParsing:
    """Tests for GammaClient market parsing."""

    def test_parse_market_success(self, gamma_client: GammaClient) -> None:
        """A well-formed market dict is parsed into a Market."""
        raw: dict[str, Any] = {
            "conditionId": "cond-001",
            "question": "Highest temperature in London on June 5 — will it be 18°C?",
            "outcomes": ["Yes", "No"],
            "outcomePrices": ["0.18", "0.82"],
            "clobTokenIds": '["tok-yes-001", "tok-no-001"]',
            "liquidity": 12500.50,
            "expirationDate": "2025-06-05T23:59:59Z",
        }
        market = gamma_client._parse_market(raw)
        assert market is not None
        assert market.condition_id == "cond-001"
        assert market.city == "London"
        assert market.bucket_temp == 18.0
        assert market.liquidity == 12500.50
        assert market.outcome_prices == {"Yes": 0.18, "No": 0.82}
        assert market.token_ids == {"Yes": "tok-yes-001", "No": "tok-no-001"}

    def test_parse_market_missing_clob_token_ids(self, gamma_client: GammaClient) -> None:
        """Without clobTokenIds, token_ids is empty but market is still parsed."""
        raw: dict[str, Any] = {
            "conditionId": "cond-001",
            "question": "Highest temperature in London on June 5 — will it be 18°C?",
            "outcomes": ["Yes", "No"],
            "outcomePrices": ["0.18", "0.82"],
            "liquidity": 12500.50,
            "expirationDate": "2025-06-05T23:59:59Z",
        }
        market = gamma_client._parse_market(raw)
        assert market is not None
        assert market.token_ids == {}

    def test_parse_market_missing_question(self, gamma_client: GammaClient) -> None:
        """Market without question text is skipped."""
        raw: dict[str, Any] = {
            "conditionId": "cond-002",
            "outcomes": ["Yes", "No"],
            "liquidity": 1000.0,
            "expirationDate": "2025-06-05T23:59:59Z",
        }
        assert gamma_client._parse_market(raw) is None

    def test_parse_market_missing_expiration(self, gamma_client: GammaClient) -> None:
        """Market without expiration date is skipped."""
        raw: dict[str, Any] = {
            "conditionId": "cond-003",
            "question": "Will it be hot in London?",
            "outcomes": ["Yes", "No"],
            "liquidity": 1000.0,
        }
        assert gamma_client._parse_market(raw) is None

    def test_parse_market_alternative_condition_id_key(self, gamma_client: GammaClient) -> None:
        """Supports 'condition_id' as well as 'conditionId'."""
        raw: dict[str, Any] = {
            "condition_id": "cond-004",
            "question": "Highest temperature in Tokyo — will it be 25°C?",
            "outcomes": ["Yes", "No"],
            "outcomePrices": ["0.30", "0.70"],
            "liquidity": 5000.0,
            "expirationDate": "2025-06-07T23:59:59Z",
        }
        market = gamma_client._parse_market(raw)
        assert market is not None
        assert market.condition_id == "cond-004"

    def test_parse_market_alternative_end_date(self, gamma_client: GammaClient) -> None:
        """Supports 'endDate' as fallback for expiration date."""
        raw: dict[str, Any] = {
            "conditionId": "cond-005",
            "question": "London temp — will it be 15°C?",
            "outcomes": ["Yes", "No"],
            "liquidity": 3000.0,
            "endDate": "2025-06-08T23:59:59Z",
        }
        market = gamma_client._parse_market(raw)
        assert market is not None
        assert market.expiration_date.year == 2025

    def test_parse_market_numeric_liquidity(self, gamma_client: GammaClient) -> None:
        """Numeric liquidity values are handled."""
        raw: dict[str, Any] = {
            "conditionId": "cond-006",
            "question": "London — 18°C?",
            "outcomes": ["Yes", "No"],
            "liquidity": 1000,
            "expirationDate": "2025-06-05T23:59:59Z",
        }
        market = gamma_client._parse_market(raw)
        assert market is not None
        assert market.liquidity == 1000.0

    def test_parse_market_empty_condition_id(self, gamma_client: GammaClient) -> None:
        """Market without a condition ID is skipped rather than raising."""
        raw: dict[str, Any] = {
            "conditionId": "",
            "question": "Highest temperature in London — will it be 18°C?",
            "outcomes": ["Yes", "No"],
            "liquidity": 1000.0,
            "expirationDate": "2025-06-05T23:59:59Z",
        }
        assert gamma_client._parse_market(raw) is None

    def test_parse_market_bad_liquidity(self, gamma_client: GammaClient) -> None:
        """Invalid liquidity falls back to 0.0."""
        raw: dict[str, Any] = {
            "conditionId": "cond-007",
            "question": "London — 18°C?",
            "outcomes": ["Yes", "No"],
            "liquidity": "not-a-number",
            "expirationDate": "2025-06-05T23:59:59Z",
        }
        market = gamma_client._parse_market(raw)
        assert market is not None
        assert market.liquidity == 0.0

    def test_parse_market_non_list_outcomes(self, gamma_client: GammaClient) -> None:
        """Non-list outcomes are handled gracefully."""
        raw: dict[str, Any] = {
            "conditionId": "cond-008",
            "question": "London — 18°C?",
            "outcomes": "Yes",
            "outcomePrices": "0.18",
            "liquidity": 1000.0,
            "expirationDate": "2025-06-05T23:59:59Z",
        }
        market = gamma_client._parse_market(raw)
        assert market is not None
        assert market.token_ids == {}


class TestGammaClientFetch:
    """Tests for GammaClient.fetch_weather_markets with mocked API."""

    @respx.mock
    def test_fetch_success(
        self, gamma_client: GammaClient, sample_market_list_json: list[dict[str, Any]]
    ) -> None:
        """Successful API call returns parsed MarketList."""
        route = respx.get(f"{GAMMA_API_BASE}/events").mock(
            return_value=httpx.Response(200, json=[{"markets": sample_market_list_json}])
        )

        result = gamma_client.fetch_weather_markets()

        assert route.called
        request = route.calls.last.request
        assert request.url.params["tag_slug"] == "weather"
        assert request.url.params["active"] == "true"
        assert request.url.params["closed"] == "false"
        assert request.url.params["limit"] == str(_GAMMA_PAGE_SIZE)
        assert request.url.params["offset"] == "0"

        assert isinstance(result, MarketList)
        assert len(result) == 2  # m3 has liquidity 200 < 500
        assert result[0].condition_id == "cond-001"
        assert result[0].city == "London"
        assert result[0].bucket_temp == 18.0
        assert result[0].token_ids == {
            "Yes": "token-yes-001",
            "No": "token-no-001",
        }
        assert result[1].condition_id == "cond-002"
        assert result[1].city == "New York"

    @respx.mock
    def test_fetch_with_custom_limit(
        self, gamma_client: GammaClient, sample_market_json: dict[str, Any]
    ) -> None:
        """Custom limit is passed as query parameter."""
        route = respx.get(f"{GAMMA_API_BASE}/events").mock(
            return_value=httpx.Response(200, json=[{"markets": [sample_market_json]}])
        )

        gamma_client.fetch_weather_markets(limit=50)

        assert route.called
        assert route.calls.last.request.url.params["limit"] == "50"

    @respx.mock
    def test_fetch_paginates_past_gamma_page_cap(
        self, gamma_client: GammaClient, sample_market_json: dict[str, Any]
    ) -> None:
        """Gamma returns at most ~100 rows; client walks offset until limit."""
        page1 = [{"markets": [{**sample_market_json, "conditionId": f"c-{i}"}]} for i in range(100)]
        page2 = [{"markets": [{**sample_market_json, "conditionId": "c-100"}]}]

        def _respond(request: httpx.Request) -> httpx.Response:
            offset = int(request.url.params.get("offset", "0"))
            if offset == 0:
                return httpx.Response(200, json=page1)
            if offset == 100:
                return httpx.Response(200, json=page2)
            return httpx.Response(200, json=[])

        route = respx.get(f"{GAMMA_API_BASE}/events").mock(side_effect=_respond)
        result = gamma_client.fetch_weather_markets(limit=150, use_cache=False)
        assert route.call_count == 2
        assert route.calls[0].request.url.params["offset"] == "0"
        assert route.calls[1].request.url.params["offset"] == "100"
        # Liquidity filter keeps London markets (>=500).
        assert len(result) == 101

    @respx.mock
    def test_fetch_api_error(self, gamma_client: GammaClient) -> None:
        """Non-2xx response raises GammaAPIError."""
        respx.get(f"{GAMMA_API_BASE}/events").mock(
            return_value=httpx.Response(500, text="Internal Server Error")
        )

        with pytest.raises(GammaAPIError) as exc_info:
            gamma_client.fetch_weather_markets()

        assert exc_info.value.status_code == 500
        assert "Internal Server Error" in str(exc_info.value)

    @respx.mock
    def test_fetch_invalid_json(self, gamma_client: GammaClient) -> None:
        """Invalid JSON response raises GammaAPIError."""
        respx.get(f"{GAMMA_API_BASE}/events").mock(
            return_value=httpx.Response(200, text="not json")
        )

        with pytest.raises(GammaAPIError) as exc_info:
            gamma_client.fetch_weather_markets()

        assert "JSON" in str(exc_info.value)

    @respx.mock
    def test_fetch_non_list_response(self, gamma_client: GammaClient) -> None:
        """Non-list JSON response raises GammaAPIError."""
        respx.get(f"{GAMMA_API_BASE}/events").mock(
            return_value=httpx.Response(200, json={"error": "bad request"})
        )

        with pytest.raises(GammaAPIError) as exc_info:
            gamma_client.fetch_weather_markets()

        assert "Expected list" in str(exc_info.value)

    @respx.mock
    def test_fetch_network_error(self, gamma_client: GammaClient) -> None:
        """Network-level errors raise GammaAPIError."""
        respx.get(f"{GAMMA_API_BASE}/events").mock(
            side_effect=httpx.ConnectError("Connection refused")
        )

        with pytest.raises(GammaAPIError) as exc_info:
            gamma_client.fetch_weather_markets()

        assert "Connection refused" in str(exc_info.value)

    @respx.mock
    def test_fetch_skips_non_dict_items(self, gamma_client: GammaClient) -> None:
        """Non-dict items in the response list are skipped."""
        respx.get(f"{GAMMA_API_BASE}/events").mock(
            return_value=httpx.Response(
                200,
                json=[
                    {
                        "markets": [
                            "not-a-dict",
                            {
                                "conditionId": "c1",
                                "question": "London 18C?",
                                "liquidity": 1000,
                                "expirationDate": "2025-06-05T23:59:59Z",
                            },
                        ]
                    }
                ],
            )
        )

        result = gamma_client.fetch_weather_markets()
        assert len(result) == 1
        assert result[0].condition_id == "c1"


class TestGammaClientCache:
    """Tests for caching behavior."""

    @respx.mock
    def test_cache_hit_avoids_request(
        self, gamma_client: GammaClient, sample_market_json: dict[str, Any]
    ) -> None:
        """Second call with cache enabled does not hit the API."""
        route = respx.get(f"{GAMMA_API_BASE}/events").mock(
            return_value=httpx.Response(200, json=[{"markets": [sample_market_json]}])
        )

        result1 = gamma_client.fetch_weather_markets()
        assert route.call_count == 1

        result2 = gamma_client.fetch_weather_markets()
        assert route.call_count == 1  # No second request
        assert len(result1) == len(result2)

    @respx.mock
    def test_cache_bypass_with_use_cache_false(
        self, gamma_client: GammaClient, sample_market_json: dict[str, Any]
    ) -> None:
        """use_cache=False forces a fresh API call."""
        route = respx.get(f"{GAMMA_API_BASE}/events").mock(
            return_value=httpx.Response(200, json=[{"markets": [sample_market_json]}])
        )

        gamma_client.fetch_weather_markets()
        gamma_client.fetch_weather_markets(use_cache=False)

        assert route.call_count == 2

    @respx.mock
    def test_cache_expires_after_ttl(
        self, gamma_client: GammaClient, sample_market_json: dict[str, Any]
    ) -> None:
        """Cache expires after TTL and triggers a new request."""
        route = respx.get(f"{GAMMA_API_BASE}/events").mock(
            return_value=httpx.Response(200, json=[{"markets": [sample_market_json]}])
        )

        # Set a very short TTL for testing
        gamma_client.cache_ttl = 0.1

        gamma_client.fetch_weather_markets()
        time.sleep(0.15)
        gamma_client.fetch_weather_markets()

        assert route.call_count == 2

    def test_clear_cache(self, gamma_client: GammaClient) -> None:
        """clear_cache invalidates the cache."""
        gamma_client._cache = MarketList(markets=[])
        gamma_client._cache_timestamp = time.monotonic()

        gamma_client.clear_cache()

        assert gamma_client._cache is None
        assert gamma_client._cache_timestamp == 0.0

    def test_is_cache_valid_when_empty(self, gamma_client: GammaClient) -> None:
        """Empty cache is not valid."""
        assert not gamma_client._is_cache_valid()


class TestGammaClientAsync:
    """Tests for async fetch variant."""

    @respx.mock
    async def test_fetch_async_success(
        self, gamma_client: GammaClient, sample_market_list_json: list[dict[str, Any]]
    ) -> None:
        """Async fetch returns parsed MarketList."""
        route = respx.get(f"{GAMMA_API_BASE}/events").mock(
            return_value=httpx.Response(200, json=[{"markets": sample_market_list_json}])
        )

        result = await gamma_client.fetch_weather_markets_async()

        assert route.called
        assert len(result) == 2
        assert result[0].city == "London"

    @respx.mock
    async def test_fetch_async_api_error(self, gamma_client: GammaClient) -> None:
        """Async fetch raises GammaAPIError on bad status."""
        respx.get(f"{GAMMA_API_BASE}/events").mock(
            return_value=httpx.Response(429, text="Rate limited")
        )

        with pytest.raises(GammaAPIError) as exc_info:
            await gamma_client.fetch_weather_markets_async()

        assert exc_info.value.status_code == 429


class TestGammaClientConfig:
    """Tests for client configuration."""

    def test_default_settings(self) -> None:
        """Default constructor values are applied."""
        client = GammaClient()
        assert client.base_url == GAMMA_API_BASE
        assert client.min_liquidity == 500.0
        assert client.request_delay == 0.5
        assert client.cache_ttl == CACHE_TTL_SECONDS

    def test_custom_settings(self) -> None:
        """Custom constructor values override defaults."""
        client = GammaClient(
            base_url="https://custom.example.com",
            min_liquidity=1000.0,
            request_delay=1.0,
            cache_ttl=3600.0,
        )
        assert client.base_url == "https://custom.example.com"
        assert client.min_liquidity == 1000.0
        assert client.request_delay == 1.0
        assert client.cache_ttl == 3600.0

    def test_set_known_cities(self) -> None:
        """Custom city set is merged with the built-in catalogue."""
        client = GammaClient()
        client.set_known_cities({"mycity", "yourcity"})
        assert client._known_cities is not None
        assert "mycity" in client._known_cities
        assert "yourcity" in client._known_cities
        assert "london" in client._known_cities
        assert "chicago" in client._known_cities

    def test_base_url_trailing_slash_stripped(self) -> None:
        """Trailing slash on base_url is stripped."""
        client = GammaClient(base_url="https://gamma-api.polymarket.com/")
        assert client.base_url == "https://gamma-api.polymarket.com"


class TestGammaClientRateLimit:
    """Tests for rate limiting behavior."""

    @respx.mock
    def test_request_delay_respected(
        self, gamma_client: GammaClient, sample_market_json: dict[str, Any]
    ) -> None:
        """Consecutive requests are spaced by request_delay."""
        gamma_client.request_delay = 0.2
        respx.get(f"{GAMMA_API_BASE}/events").mock(
            return_value=httpx.Response(200, json=[{"markets": [sample_market_json]}])
        )

        gamma_client.fetch_weather_markets(use_cache=False)
        t0 = time.monotonic()
        gamma_client.fetch_weather_markets(use_cache=False)
        elapsed = time.monotonic() - t0

        assert elapsed >= 0.15  # Allow small timing tolerance


class TestMarketsInheritEventCity:
    """Bucket questions often omit the city; inherit it from the event title."""

    def test_bare_bucket_question_gets_event_city(self, gamma_client: GammaClient) -> None:
        raw = [
            {
                "title": "Highest temperature in Helsinki on August 30?",
                "markets": [
                    {
                        "conditionId": "cond-hel",
                        "question": "Will it be 18°C?",
                        "outcomes": ["Yes", "No"],
                        "outcomePrices": ["0.20", "0.80"],
                        "clobTokenIds": '["yes", "no"]',
                        "liquidity": 1000.0,
                        "endDate": "2026-08-30T23:59:59Z",
                    }
                ],
            }
        ]
        markets = gamma_client._markets_from_response(raw)
        assert len(markets) == 1
        assert markets[0].city == "Helsinki"
        assert markets[0].bucket_temp == 18.0

    def test_question_city_not_overwritten(self, gamma_client: GammaClient) -> None:
        raw = [
            {
                "title": "Highest temperature in Helsinki on August 30?",
                "markets": [
                    {
                        "conditionId": "cond-lon",
                        "question": "Will the highest temperature in London be 18°C on August 30?",
                        "outcomes": ["Yes", "No"],
                        "outcomePrices": ["0.20", "0.80"],
                        "clobTokenIds": '["yes", "no"]',
                        "liquidity": 1000.0,
                        "endDate": "2026-08-30T23:59:59Z",
                    }
                ],
            }
        ]
        markets = gamma_client._markets_from_response(raw)
        assert markets[0].city == "London"


# ---------------------------------------------------------------------------
# T-061: GammaClient.get_market (single-market resolution lookup)
# ---------------------------------------------------------------------------


class TestGetMarket:
    """``get_market`` fetches a single market by condition_id and returns
    a :class:`MarketResolution`. Used by the position resolver to detect
    Polymarket market resolution.

    The Gamma ``/markets`` endpoint takes ``condition_ids=`` as a
    query parameter (the path form ``/markets/{id}`` returns HTTP
    422 for hex ``condition_id`` values, treating them as integers).
    Successful responses are lists of one-or-more market objects
    (or empty when the condition is not in the index).

    Settled markets require a second query with ``closed=true``
    because Gamma defaults to ``closed=false`` and hides them from
    the bare ``condition_ids`` lookup.
    """

    @staticmethod
    def _mock_list(market: dict[str, Any] | list[dict[str, Any]]) -> Any:
        """Wrap one or more market dicts in a Gamma-shaped list response."""
        if isinstance(market, list):
            body = market
        else:
            body = [market]
        return httpx.Response(200, json=body)

    @respx.mock
    def test_yes_wins_with_price_one(self) -> None:
        """``closed=True`` + YES price ~1.0 → ``winning_outcome="YES"``."""
        respx.get(f"{GAMMA_API_BASE}/markets", params={"condition_ids": "c-YES"}).mock(
            return_value=self._mock_list(
                {
                    "id": "c-YES",
                    "condition_id": "c-YES",
                    "closed": True,
                    "outcomes": '["Yes", "No"]',
                    "outcomePrices": '["1.00", "0.00"]',
                    "endDate": "2026-07-07T12:00:00Z",
                }
            )
        )
        client = GammaClient()
        result = client.get_market("c-YES")
        assert result is not None
        assert result.condition_id == "c-YES"
        assert result.closed is True
        assert result.winning_outcome == "YES"
        assert result.invalid is False
        assert result.not_found is False
        assert result.resolved_at is not None
        assert result.resolved_at.tzinfo is not None

    @respx.mock
    def test_no_wins_with_price_one(self) -> None:
        respx.get(f"{GAMMA_API_BASE}/markets", params={"condition_ids": "c-NO"}).mock(
            return_value=self._mock_list(
                {
                    "condition_id": "c-NO",
                    "closed": True,
                    "outcomes": '["Yes", "No"]',
                    "outcomePrices": '["0.00", "1.00"]',
                }
            )
        )
        client = GammaClient()
        result = client.get_market("c-NO")
        assert result is not None
        assert result.closed is True
        assert result.winning_outcome == "NO"
        assert result.invalid is False
        assert result.not_found is False

    @respx.mock
    def test_camelcase_condition_id_is_recognized(self) -> None:
        """Regression: Gamma's real field name is ``conditionId`` (camelCase),
        not ``condition_id``. A response shaped like the actual API (as used
        by ``_parse_market`` / ``fetch_weather_markets``) must be matched and
        must NOT be reported as ``not_found`` — a bug where the resolution
        parser only checked ``condition_id``/``id`` caused every real Gamma
        response to be treated as "market removed" (T-061 false positive).
        """
        respx.get(f"{GAMMA_API_BASE}/markets", params={"condition_ids": "0x157ee9"}).mock(
            return_value=self._mock_list(
                {
                    "conditionId": "0x157ee9",
                    "closed": True,
                    "outcomes": '["Yes", "No"]',
                    "outcomePrices": '["1.00", "0.00"]',
                    "endDate": "2026-07-07T12:00:00Z",
                }
            )
        )
        client = GammaClient()
        result = client.get_market("0x157ee9")
        assert result is not None
        assert result.not_found is False
        assert result.condition_id == "0x157ee9"
        assert result.closed is True
        assert result.winning_outcome == "YES"

    @respx.mock
    def test_market_not_yet_closed(self) -> None:
        """``closed=False`` → ``winning_outcome=None`` (not decided yet)."""
        respx.get(f"{GAMMA_API_BASE}/markets", params={"condition_ids": "c-active"}).mock(
            return_value=self._mock_list(
                {
                    "condition_id": "c-active",
                    "closed": False,
                    "outcomes": '["Yes", "No"]',
                    "outcomePrices": '["0.45", "0.55"]',
                }
            )
        )
        client = GammaClient()
        result = client.get_market("c-active")
        assert result is not None
        assert result.closed is False
        assert result.winning_outcome is None
        assert result.invalid is False
        assert result.not_found is False

    @respx.mock
    def test_closed_with_no_winner_is_invalid(self) -> None:
        """``closed=True`` but no side at >=0.99 → ``invalid=True``.

        Models the UMA-disputed / oracle-refused case. The resolver
        emits POSITION_RESOLUTION_UNKNOWN and leaves the position open.
        """
        respx.get(f"{GAMMA_API_BASE}/markets", params={"condition_ids": "c-disputed"}).mock(
            return_value=self._mock_list(
                {
                    "condition_id": "c-disputed",
                    "closed": True,
                    "outcomes": '["Yes", "No"]',
                    "outcomePrices": '["0.50", "0.50"]',
                }
            )
        )
        client = GammaClient()
        result = client.get_market("c-disputed")
        assert result is not None
        assert result.closed is True
        assert result.winning_outcome is None
        assert result.invalid is True
        assert result.not_found is False

    @respx.mock
    def test_outcomes_as_list_not_string(self) -> None:
        """Some Gamma responses use a JSON list instead of an encoded string."""
        respx.get(f"{GAMMA_API_BASE}/markets", params={"condition_ids": "c-list"}).mock(
            return_value=self._mock_list(
                {
                    "condition_id": "c-list",
                    "closed": True,
                    "outcomes": ["Yes", "No"],
                    "outcomePrices": ["1.0", "0.0"],
                }
            )
        )
        client = GammaClient()
        result = client.get_market("c-list")
        assert result is not None
        assert result.winning_outcome == "YES"

    @respx.mock
    def test_response_with_mismatched_condition_id_returns_not_found(self) -> None:
        """Defensive: if the response list does not contain a market
        with the requested ``condition_id``, return a not-found
        resolution (the empty-list and "wrong market" cases are
        equivalent from the resolver's perspective: the condition
        is not in Gamma's index)."""
        respx.get(f"{GAMMA_API_BASE}/markets", params={"condition_ids": "c-request"}).mock(
            return_value=self._mock_list(
                {
                    "condition_id": "c-DIFFERENT",
                    "closed": True,
                    "outcomes": '["Yes", "No"]',
                    "outcomePrices": '["1.00", "0.00"]',
                }
            )
        )
        # Active query misses → closed=true fallback also empty.
        respx.get(
            f"{GAMMA_API_BASE}/markets",
            params={"condition_ids": "c-request", "closed": "true"},
        ).mock(return_value=httpx.Response(200, json=[]))
        client = GammaClient()
        result = client.get_market("c-request")
        assert result is not None
        assert result.not_found is True
        assert result.closed is False

    @respx.mock
    def test_empty_list_returns_not_found(self) -> None:
        """An empty list on both the active and closed queries means
        the condition is not in Gamma's index. Return a not-found
        resolution so the resolver can debounce and emit
        POSITION_RESOLUTION_UNKNOWN after a few consecutive
        not-found polls."""
        respx.get(f"{GAMMA_API_BASE}/markets", params={"condition_ids": "c-gone"}).mock(
            return_value=httpx.Response(200, json=[])
        )
        respx.get(
            f"{GAMMA_API_BASE}/markets",
            params={"condition_ids": "c-gone", "closed": "true"},
        ).mock(return_value=httpx.Response(200, json=[]))
        client = GammaClient()
        result = client.get_market("c-gone")
        assert result is not None
        assert result.condition_id == "c-gone"
        assert result.not_found is True
        assert result.closed is False
        assert result.winning_outcome is None

    @respx.mock
    def test_closed_market_found_via_closed_true_fallback(self) -> None:
        """Regression: Gamma defaults ``closed=false``, so a settled
        market is invisible to a bare ``condition_ids`` query. The
        client must retry with ``closed=true`` or every resolved
        market is misclassified as ``not_found`` and never redeemed.
        """
        # Register the more-specific closed=true route first so respx
        # does not let the bare condition_ids route swallow it.
        respx.get(
            f"{GAMMA_API_BASE}/markets",
            params={"condition_ids": "0xee70d0", "closed": "true"},
        ).mock(
            return_value=self._mock_list(
                {
                    "conditionId": "0xee70d0",
                    "closed": True,
                    "outcomes": '["Yes", "No"]',
                    "outcomePrices": '["0.00", "1.00"]',
                    "endDate": "2026-07-10T12:00:00Z",
                }
            )
        )
        respx.get(f"{GAMMA_API_BASE}/markets", params={"condition_ids": "0xee70d0"}).mock(
            return_value=httpx.Response(200, json=[])
        )
        client = GammaClient()
        result = client.get_market("0xee70d0")
        assert result is not None
        assert result.not_found is False
        assert result.closed is True
        assert result.winning_outcome == "NO"
        assert result.invalid is False

    @respx.mock
    def test_http_404_returns_none(self) -> None:
        respx.get(f"{GAMMA_API_BASE}/markets", params={"condition_ids": "c-missing"}).mock(
            return_value=httpx.Response(404, text="not found")
        )
        client = GammaClient()
        result = client.get_market("c-missing")
        assert result is None

    @respx.mock
    def test_http_500_returns_none(self) -> None:
        respx.get(f"{GAMMA_API_BASE}/markets", params={"condition_ids": "c-error"}).mock(
            return_value=httpx.Response(500, text="oops")
        )
        client = GammaClient()
        result = client.get_market("c-error")
        assert result is None

    @respx.mock
    def test_invalid_json_returns_none(self) -> None:
        respx.get(f"{GAMMA_API_BASE}/markets", params={"condition_ids": "c-bad"}).mock(
            return_value=httpx.Response(200, text="not json {")
        )
        client = GammaClient()
        result = client.get_market("c-bad")
        assert result is None

    @respx.mock
    def test_non_list_non_dict_json_returns_none(self) -> None:
        """Response that is neither a list nor a dict (e.g. a number) is
        treated as a transient parse failure → None."""
        respx.get(f"{GAMMA_API_BASE}/markets", params={"condition_ids": "c-list2"}).mock(
            return_value=httpx.Response(200, json=42)
        )
        client = GammaClient()
        result = client.get_market("c-list2")
        assert result is None

    @respx.mock
    def test_resolved_at_naive_enddate_coerced_to_utc(self) -> None:
        respx.get(f"{GAMMA_API_BASE}/markets", params={"condition_ids": "c-naive"}).mock(
            return_value=self._mock_list(
                {
                    "condition_id": "c-naive",
                    "closed": True,
                    "outcomes": '["Yes", "No"]',
                    "outcomePrices": '["1.0", "0.0"]',
                    "endDate": "2026-07-07T12:00:00",  # naive
                }
            )
        )
        client = GammaClient()
        result = client.get_market("c-naive")
        assert result is not None
        assert result.resolved_at is not None
        assert result.resolved_at.tzinfo is not None

    @respx.mock
    def test_resolved_at_unparseable_enddate_returns_none_field(self) -> None:
        respx.get(f"{GAMMA_API_BASE}/markets", params={"condition_ids": "c-baddate"}).mock(
            return_value=self._mock_list(
                {
                    "condition_id": "c-baddate",
                    "closed": True,
                    "outcomes": '["Yes", "No"]',
                    "outcomePrices": '["1.0", "0.0"]',
                    "endDate": "not a date",
                }
            )
        )
        client = GammaClient()
        result = client.get_market("c-baddate")
        assert result is not None
        assert result.resolved_at is None

    @respx.mock
    def test_outcome_label_normalised_case_insensitive(self) -> None:
        """``"yes"`` and ``"YES"`` both map to ``"YES"``."""
        respx.get(f"{GAMMA_API_BASE}/markets", params={"condition_ids": "c-lower"}).mock(
            return_value=self._mock_list(
                {
                    "condition_id": "c-lower",
                    "closed": True,
                    "outcomes": '["yes", "no"]',
                    "outcomePrices": '["1.0", "0.0"]',
                }
            )
        )
        client = GammaClient()
        result = client.get_market("c-lower")
        assert result is not None
        assert result.winning_outcome == "YES"

    @respx.mock
    def test_malformed_outcomes_or_prices_treated_as_invalid(self) -> None:
        """JSON-encoded ``outcomes`` / ``outcomePrices`` that fail to parse
        leave ``winning_outcome=None`` and the closed market is invalid.
        """
        respx.get(f"{GAMMA_API_BASE}/markets", params={"condition_ids": "c-badenc"}).mock(
            return_value=self._mock_list(
                {
                    "condition_id": "c-badenc",
                    "closed": True,
                    "outcomes": "not json",
                    "outcomePrices": "also not json",
                }
            )
        )
        client = GammaClient()
        result = client.get_market("c-badenc")
        assert result is not None
        assert result.closed is True
        assert result.winning_outcome is None
        assert result.invalid is True


class TestParseMarketResolutionStatic:
    """``_parse_market_resolution`` is the pure parser; tested without HTTP."""

    def test_missing_condition_id_returns_none(self) -> None:
        result = GammaClient._parse_market_resolution(
            {"closed": True, "outcomes": '["Yes", "No"]', "outcomePrices": '["1", "0"]'},
            "c-expected",
        )
        assert result is None

    def test_closed_with_no_outcomes_is_invalid(self) -> None:
        result = GammaClient._parse_market_resolution(
            {"condition_id": "c1", "closed": True, "outcomes": "[]", "outcomePrices": "[]"},
            "c1",
        )
        assert result is not None
        assert result.closed is True
        assert result.winning_outcome is None
        assert result.invalid is True

    def test_returns_market_resolution_instance(self) -> None:
        result = GammaClient._parse_market_resolution(
            {
                "condition_id": "c1",
                "closed": True,
                "outcomes": '["Yes", "No"]',
                "outcomePrices": '["1.0", "0.0"]',
            },
            "c1",
        )
        assert isinstance(result, MarketResolution)
        assert result.condition_id == "c1"
        assert result.winning_outcome == "YES"
