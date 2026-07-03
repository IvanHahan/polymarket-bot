from __future__ import annotations

import asyncio
import json
import time
from datetime import UTC, datetime
from typing import Any

import httpx

from weather_forecast.models.market import Market, MarketList, parse_question

GAMMA_API_BASE = "https://gamma-api.polymarket.com"
WEATHER_MARKETS_ENDPOINT = "/events"
DEFAULT_LIMIT = 100
REQUEST_DELAY_SECONDS = 0.5  # Polite delay between requests
CACHE_TTL_SECONDS = 6 * 60 * 60  # 6 hours


class GammaAPIError(Exception):
    """Raised when the Gamma API returns an unexpected response."""

    def __init__(self, message: str, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


class GammaClient:
    """Client for the Polymarket Gamma API.

    Fetches active weather markets, parses question text for city and temperature
    metadata, and caches results to avoid redundant API calls.

    Attributes:
        base_url: Gamma API base URL.
        min_liquidity: Minimum liquidity threshold for filtering markets.
        request_delay: Seconds to wait between consecutive requests.
        cache_ttl: Seconds to cache market metadata.
    """

    def __init__(
        self,
        base_url: str = GAMMA_API_BASE,
        min_liquidity: float = 500.0,
        request_delay: float = REQUEST_DELAY_SECONDS,
        cache_ttl: float = CACHE_TTL_SECONDS,
    ) -> None:
        """Initialize the Gamma API client.

        Args:
            base_url: Gamma API base URL.
            min_liquidity: Minimum liquidity in USD for a market to be included.
            request_delay: Delay between requests in seconds.
            cache_ttl: Cache time-to-live in seconds.
        """
        self.base_url = base_url.rstrip("/")
        self.min_liquidity = min_liquidity
        self.request_delay = request_delay
        self.cache_ttl = cache_ttl
        self._cache: MarketList | None = None
        self._cache_timestamp: float = 0.0
        self._last_request_time: float = 0.0
        self._known_cities: set[str] | None = None

    def _enforce_rate_limit(self) -> None:
        """Ensure a polite delay between consecutive API requests."""
        elapsed = time.monotonic() - self._last_request_time
        if elapsed < self.request_delay:
            time.sleep(self.request_delay - elapsed)
        self._last_request_time = time.monotonic()

    def _is_cache_valid(self) -> bool:
        """Check if the cached market list is still fresh."""
        if self._cache is None:
            return False
        return (time.monotonic() - self._cache_timestamp) < self.cache_ttl

    def _build_params(self, limit: int) -> dict[str, str | int | bool]:
        """Build query parameters for the weather markets endpoint.

        Args:
            limit: Maximum number of markets to fetch.

        Returns:
            Dictionary of query parameters.
        """
        return {
            "tag_slug": "weather",
            "active": True,
            "closed": False,
            "limit": limit,
        }

    def _parse_market(self, raw: dict[str, Any]) -> Market | None:
        """Parse a single raw market dict into a Market model.

        Extracts city and temperature bucket from the question text using
        heuristic parsing. Skips markets that cannot be parsed meaningfully.

        Args:
            raw: Raw market JSON from the Gamma API.

        Returns:
            A Market instance, or None if parsing fails.
        """
        question = raw.get("question", "")
        if not question:
            return None

        parsed = parse_question(question, self._known_cities)

        def _as_list(value: Any) -> list[Any]:
            """Coerce a JSON-encoded string or native list into a list."""
            if isinstance(value, list):
                return value
            if isinstance(value, str):
                try:
                    parsed = json.loads(value)
                except (ValueError, TypeError):
                    return []
                return parsed if isinstance(parsed, list) else []
            return []

        outcomes = _as_list(raw.get("outcomes", []))
        prices = _as_list(raw.get("outcomePrices", []))
        token_id_list = _as_list(raw.get("clobTokenIds"))

        token_ids: dict[str, str] = {}
        for outcome, token_id in zip(outcomes, token_id_list):
            if isinstance(outcome, str) and isinstance(token_id, str):
                token_ids[outcome] = token_id

        outcome_prices: dict[str, float] = {}
        for outcome, price in zip(outcomes, prices):
            if isinstance(outcome, str):
                try:
                    outcome_prices[outcome] = float(price)
                except (ValueError, TypeError):
                    continue

        # Parse liquidity
        liquidity = 0.0
        liq_raw = raw.get("liquidity", 0)
        try:
            liquidity = float(liq_raw)
        except (ValueError, TypeError):
            liquidity = 0.0

        condition_id = str(raw.get("conditionId", raw.get("condition_id", "")))
        if not condition_id or not question:
            return None

        # Parse expiration date
        exp_raw = raw.get("expirationDate", raw.get("endDate"))
        if not exp_raw:
            return None

        try:
            expiration_date = datetime.fromisoformat(str(exp_raw).replace("Z", "+00:00"))
            if expiration_date.tzinfo is None:
                expiration_date = expiration_date.replace(tzinfo=UTC)
        except (ValueError, TypeError):
            return None

        return Market(
            condition_id=condition_id,
            question=question,
            city=parsed.city,
            bucket_temp=parsed.bucket_temp,
            token_ids=token_ids,
            outcome_prices=outcome_prices,
            liquidity=liquidity,
            expiration_date=expiration_date,
        )

    def _markets_from_response(self, raw_json: Any) -> list[Market]:
        """Unfold the Gamma ``/events`` response into a flat list of markets.

        The Gamma ``/markets`` endpoint ignores ``tag_slug`` and returns
        generic active markets. The ``/events`` endpoint returns weather events
        (e.g. "Highest temperature in London on July 3?"), each containing a
        ``markets`` list of bucket sub-markets ("Will it be 22°C?", etc.).
        This helper walks those events and parses the sub-markets.
        """
        if not isinstance(raw_json, list):
            msg = f"Expected list of events, got {type(raw_json).__name__}"
            raise GammaAPIError(msg)

        markets: list[Market] = []
        for event in raw_json:
            if not isinstance(event, dict):
                continue
            for raw_market in event.get("markets") or []:
                if not isinstance(raw_market, dict):
                    continue
                market = self._parse_market(raw_market)
                if market is not None:
                    markets.append(market)
        return markets

    def fetch_weather_markets(
        self,
        limit: int = DEFAULT_LIMIT,
        use_cache: bool = True,
    ) -> MarketList:
        """Fetch active weather markets from the Gamma API.

        Makes a synchronous HTTP GET request to the Gamma ``/events`` endpoint
        (``/markets`` ignores ``tag_slug`` and returns generic active markets),
        parses the event sub-markets into Market objects, and filters by liquidity.

        Args:
            limit: Maximum number of markets to fetch.
            use_cache: If True, return cached results when available.

        Returns:
            A MarketList of parsed and filtered markets.

        Raises:
            GammaAPIError: If the API returns a non-2xx status or invalid JSON.
        """
        if use_cache and self._is_cache_valid() and self._cache is not None:
            return self._cache

        self._enforce_rate_limit()

        url = f"{self.base_url}{WEATHER_MARKETS_ENDPOINT}"
        params = self._build_params(limit)

        try:
            response = httpx.get(url, params=params, timeout=30.0)
        except httpx.HTTPError as exc:
            msg = f"HTTP error fetching weather markets: {exc}"
            raise GammaAPIError(msg) from exc

        if response.status_code != 200:
            msg = f"Gamma API returned {response.status_code}: {response.text[:200]}"
            raise GammaAPIError(msg, status_code=response.status_code)

        try:
            raw_markets = response.json()
        except Exception as exc:
            msg = f"Failed to decode Gamma API response as JSON: {exc}"
            raise GammaAPIError(msg) from exc

        if not isinstance(raw_markets, list):
            msg = f"Expected list of markets, got {type(raw_markets).__name__}"
            raise GammaAPIError(msg)

        markets = self._markets_from_response(raw_markets)

        market_list = MarketList(markets=markets)
        filtered = market_list.filter_by_liquidity(self.min_liquidity)

        # Update cache
        self._cache = filtered
        self._cache_timestamp = time.monotonic()

        return filtered

    async def fetch_weather_markets_async(
        self,
        limit: int = DEFAULT_LIMIT,
        use_cache: bool = True,
    ) -> MarketList:
        """Async variant of fetch_weather_markets.

        Fetches from the Gamma ``/events`` endpoint and returns parsed,
        liquidity-filtered event sub-markets.
        """
        if use_cache and self._is_cache_valid() and self._cache is not None:
            return self._cache

        elapsed = time.monotonic() - self._last_request_time
        if elapsed < self.request_delay:
            await asyncio.sleep(self.request_delay - elapsed)
        self._last_request_time = time.monotonic()

        url = f"{self.base_url}{WEATHER_MARKETS_ENDPOINT}"
        params = self._build_params(limit)

        async with httpx.AsyncClient() as client:
            try:
                response = await client.get(url, params=params, timeout=30.0)
            except httpx.HTTPError as exc:
                msg = f"HTTP error fetching weather markets: {exc}"
                raise GammaAPIError(msg) from exc

            if response.status_code != 200:
                msg = f"Gamma API returned {response.status_code}: {response.text[:200]}"
                raise GammaAPIError(msg, status_code=response.status_code)

            try:
                raw_markets = response.json()
            except Exception as exc:
                msg = f"Failed to decode Gamma API response as JSON: {exc}"
                raise GammaAPIError(msg) from exc

            if not isinstance(raw_markets, list):
                msg = f"Expected list of markets, got {type(raw_markets).__name__}"
                raise GammaAPIError(msg)

            markets = self._markets_from_response(raw_markets)

            market_list = MarketList(markets=markets)
            filtered = market_list.filter_by_liquidity(self.min_liquidity)

            self._cache = filtered
            self._cache_timestamp = time.monotonic()

            return filtered

    def clear_cache(self) -> None:
        """Invalidate the market metadata cache."""
        self._cache = None
        self._cache_timestamp = 0.0

    def set_known_cities(self, cities: set[str]) -> None:
        """Set the set of known city names for question parsing.

        City names should be provided in lowercase for case-insensitive matching.

        Args:
            cities: Set of lowercase city names.
        """
        self._known_cities = cities
