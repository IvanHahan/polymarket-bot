from __future__ import annotations

import asyncio
import json
import time
from datetime import UTC, datetime
from typing import Any

import httpx
from loguru import logger

from weather_forecast.fetcher.settlement import extract_settlement, parse_city_from_title
from weather_forecast.models.market import Market, MarketList, parse_question
from weather_forecast.models.resolution import MarketDirection, MarketResolution
from weather_forecast.models.weather_event import WeatherEvent, WeatherEventList

GAMMA_API_BASE = "https://gamma-api.polymarket.com"
WEATHER_MARKETS_ENDPOINT = "/events"
# Discovery and strategy must see past the few ultra-liquid HK/NY events.
DEFAULT_LIMIT = 200
# Gamma ``/events`` silently caps a single response at ~100 rows; deeper
# books (NYC/Chicago temperature) live past the first page.
_GAMMA_PAGE_SIZE = 100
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
        self._events_cache: WeatherEventList | None = None
        self._events_cache_timestamp: float = 0.0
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

    def _build_params(
        self,
        limit: int,
        *,
        offset: int = 0,
    ) -> dict[str, str | int | bool]:
        """Build query parameters for the weather markets endpoint.

        Args:
            limit: Maximum number of markets to fetch in this page.
            offset: Pagination offset (Gamma caps pages near 100 rows).

        Returns:
            Dictionary of query parameters.
        """
        return {
            "tag_slug": "weather",
            "active": True,
            "closed": False,
            "limit": limit,
            "offset": offset,
        }

    def _fetch_raw_event_pages(self, limit: int) -> list[Any]:
        """GET ``/events`` pages until ``limit`` raw events are collected.

        Gamma ignores ``limit`` values above ~100 and returns only the
        first page unless ``offset`` is advanced. Without pagination,
        liquid US temperature books (NYC, Chicago, Seattle) never reach
        city discovery.
        """
        collected: list[Any] = []
        offset = 0
        while len(collected) < limit:
            page_limit = min(_GAMMA_PAGE_SIZE, limit - len(collected))
            self._enforce_rate_limit()
            url = f"{self.base_url}{WEATHER_MARKETS_ENDPOINT}"
            params = self._build_params(page_limit, offset=offset)
            try:
                response = httpx.get(url, params=params, timeout=30.0)
            except httpx.HTTPError as exc:
                msg = f"HTTP error fetching weather events: {exc}"
                raise GammaAPIError(msg) from exc
            if response.status_code != 200:
                msg = f"Gamma API returned {response.status_code}: {response.text[:200]}"
                raise GammaAPIError(msg, status_code=response.status_code)
            try:
                batch = response.json()
            except Exception as exc:
                msg = f"Failed to decode Gamma API response as JSON: {exc}"
                raise GammaAPIError(msg) from exc
            if not isinstance(batch, list):
                msg = f"Expected list of events, got {type(batch).__name__}"
                raise GammaAPIError(msg)
            if not batch:
                break
            collected.extend(batch)
            if len(batch) < page_limit:
                break
            offset += len(batch)
        return collected[:limit]

    async def _fetch_raw_event_pages_async(self, limit: int) -> list[Any]:
        """Async variant of :meth:`_fetch_raw_event_pages`."""
        collected: list[Any] = []
        offset = 0
        async with httpx.AsyncClient() as client:
            while len(collected) < limit:
                page_limit = min(_GAMMA_PAGE_SIZE, limit - len(collected))
                elapsed = time.monotonic() - self._last_request_time
                if elapsed < self.request_delay:
                    await asyncio.sleep(self.request_delay - elapsed)
                self._last_request_time = time.monotonic()
                url = f"{self.base_url}{WEATHER_MARKETS_ENDPOINT}"
                params = self._build_params(page_limit, offset=offset)
                try:
                    response = await client.get(url, params=params, timeout=30.0)
                except httpx.HTTPError as exc:
                    msg = f"HTTP error fetching weather events: {exc}"
                    raise GammaAPIError(msg) from exc
                if response.status_code != 200:
                    msg = (
                        f"Gamma API returned {response.status_code}: "
                        f"{response.text[:200]}"
                    )
                    raise GammaAPIError(msg, status_code=response.status_code)
                try:
                    batch = response.json()
                except Exception as exc:
                    msg = f"Failed to decode Gamma API response as JSON: {exc}"
                    raise GammaAPIError(msg) from exc
                if not isinstance(batch, list):
                    msg = f"Expected list of events, got {type(batch).__name__}"
                    raise GammaAPIError(msg)
                if not batch:
                    break
                collected.extend(batch)
                if len(batch) < page_limit:
                    break
                offset += len(batch)
        return collected[:limit]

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
            bucket_kind=parsed.bucket_kind,
            metric=parsed.metric,
            token_ids=token_ids,
            outcome_prices=outcome_prices,
            liquidity=liquidity,
            expiration_date=expiration_date,
        )

    def _parse_event(self, raw: dict[str, Any]) -> WeatherEvent | None:
        """Parse a single Gamma weather event with settlement metadata."""
        title = str(raw.get("title") or "")
        if not title:
            return None

        settlement = extract_settlement(raw)
        city = parse_city_from_title(title)
        slug = str(raw.get("slug") or "")

        markets: list[Market] = []
        total_liquidity = 0.0
        for raw_market in raw.get("markets") or []:
            if not isinstance(raw_market, dict):
                continue
            market = self._parse_market(raw_market)
            if market is not None:
                market = self._with_event_city(market, city)
                markets.append(market)
                total_liquidity += market.liquidity

        if not markets:
            return None

        return WeatherEvent(
            title=title,
            slug=slug,
            city=city,
            settlement=settlement,
            liquidity=total_liquidity,
            markets=markets,
        )

    def _events_from_response(self, raw_json: Any) -> list[WeatherEvent]:
        """Parse the Gamma ``/events`` response into :class:`WeatherEvent` objects."""
        if not isinstance(raw_json, list):
            msg = f"Expected list of events, got {type(raw_json).__name__}"
            raise GammaAPIError(msg)

        events: list[WeatherEvent] = []
        for raw in raw_json:
            if not isinstance(raw, dict):
                continue
            event = self._parse_event(raw)
            if event is not None:
                events.append(event)
        return events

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
            event_city = parse_city_from_title(str(event.get("title") or ""))
            for raw_market in event.get("markets") or []:
                if not isinstance(raw_market, dict):
                    continue
                market = self._parse_market(raw_market)
                if market is not None:
                    markets.append(self._with_event_city(market, event_city))
        return markets

    @staticmethod
    def _with_event_city(market: Market, event_city: str | None) -> Market:
        """Fill ``market.city`` from the parent event title when the question omits it.

        Many Polymarket bucket questions are ``Will it be 22°C?`` with the
        city only on the event title. Without this, those markets never
        match the discovery registry.
        """
        if market.city or not event_city:
            return market
        return market.model_copy(update={"city": event_city})

    def _is_events_cache_valid(self) -> bool:
        """Check if the cached event list is still fresh."""
        if self._events_cache is None:
            return False
        return (time.monotonic() - self._events_cache_timestamp) < self.cache_ttl

    def fetch_weather_events(
        self,
        limit: int = DEFAULT_LIMIT,
        use_cache: bool = True,
    ) -> WeatherEventList:
        """Fetch active weather events with settlement metadata from Gamma.

        Args:
            limit: Maximum number of events to fetch.
            use_cache: If ``True``, return cached results when available.

        Returns:
            Parsed weather events including optional settlement info.

        Raises:
            GammaAPIError: If the API returns an unexpected response.
        """
        if use_cache and self._is_events_cache_valid() and self._events_cache is not None:
            return self._events_cache

        raw_json = self._fetch_raw_event_pages(limit)
        events = self._events_from_response(raw_json)
        event_list = WeatherEventList(events=events)
        self._events_cache = event_list
        self._events_cache_timestamp = time.monotonic()
        return event_list

    async def fetch_weather_events_async(
        self,
        limit: int = DEFAULT_LIMIT,
        use_cache: bool = True,
    ) -> WeatherEventList:
        """Async variant of :meth:`fetch_weather_events`."""
        if use_cache and self._is_events_cache_valid() and self._events_cache is not None:
            return self._events_cache

        raw_json = await self._fetch_raw_event_pages_async(limit)
        events = self._events_from_response(raw_json)
        event_list = WeatherEventList(events=events)
        self._events_cache = event_list
        self._events_cache_timestamp = time.monotonic()
        return event_list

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

        raw_markets = self._fetch_raw_event_pages(limit)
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

        raw_markets = await self._fetch_raw_event_pages_async(limit)
        markets = self._markets_from_response(raw_markets)

        market_list = MarketList(markets=markets)
        filtered = market_list.filter_by_liquidity(self.min_liquidity)

        self._cache = filtered
        self._cache_timestamp = time.monotonic()

        return filtered

    def clear_cache(self) -> None:
        """Invalidate the market and event metadata caches."""
        self._cache = None
        self._cache_timestamp = 0.0
        self._events_cache = None
        self._events_cache_timestamp = 0.0

    def set_known_cities(self, cities: set[str]) -> None:
        """Set known city names for question parsing.

        Merges *cities* with the built-in catalogue so registry-only
        names (e.g. ``seattle``) work without dropping defaults like
        ``chicago``. ``nyc`` / ``new york`` are always paired.

        Args:
            cities: Set of lowercase city names.
        """
        from weather_forecast.models.market import _KNOWN_CITIES

        merged = {c.lower() for c in cities} | set(_KNOWN_CITIES)
        if merged & {"nyc", "new york"}:
            merged.update({"nyc", "new york"})
        self._known_cities = merged

    # ---------------------------------------------------------------------------
    # Single-market resolution lookup (T-061: PositionResolverService)
    # ---------------------------------------------------------------------------

    def get_market(self, condition_id: str) -> MarketResolution | None:
        """Fetch a single market's current resolution state by condition_id.

        Used by the position resolver to determine whether a market
        has settled and, if so, which side won. Hits the Gamma
        ``/markets`` endpoint with a ``condition_ids=`` query
        parameter and returns a
        :class:`~weather_forecast.models.resolution.MarketResolution`
        describing the market's state.

        The path-based form ``/markets/{id}`` returns HTTP 422 with
        body ``{"type":"validation error","error":"invalid integer"}``
        — the segment is treated as a numeric id, not a hex string.
        The query form is the one documented to work for hex
        ``condition_id`` lookups.

        Important — closed markets are excluded by default
        ----------------------------------------------------
        Gamma's ``/markets`` list defaults to ``closed=false``, so a
        settled market is invisible to a bare ``condition_ids=`` query
        and comes back as an empty list. Without a follow-up query with
        ``closed=true``, every resolved market would be misclassified
        as ``not_found`` and the resolver would never redeem. This
        method therefore:

        1. Queries with the default (open/active markets).
        2. If that returns an empty list, retries with ``closed=true``.
        3. Only if both are empty does it return ``not_found=True``.

        Args:
            condition_id: Polymarket market condition id (the same
                ``condition_id`` carried on every position leg for
                the market).

        Returns:
            A :class:`MarketResolution` on success, or ``None`` if
            the API returned a non-2xx response, raised an HTTP
            error, or returned a body that failed to parse. The
            caller treats ``None`` as a soft (transient) failure:
            the next poll tick retries.

            When both the active and closed queries respond 200 with
            an empty list (the market is not in Gamma's index —
            removed, archived, or never existed), the returned
            :class:`MarketResolution` has ``not_found=True`` and
            ``closed=False``. The resolver debounces consecutive
            not-found polls and emits
            :attr:`EventType.POSITION_RESOLUTION_UNKNOWN` once a
            condition is confirmed absent.

        The :class:`MarketResolution` is constructed as follows:
            - ``closed``: from the ``closed`` field (boolean).
            - ``winning_outcome``: ``"YES"`` if the YES token's
              current price is ``>= 0.99``, ``"NO"`` if the NO
              token's price is ``>= 0.99``, else ``None`` (the
              market is not yet decided or the price is mid-tick).
            - ``invalid``: True if ``closed=True`` but no winning
              outcome could be determined (e.g., the UMA oracle
              status indicates a dispute or the price data is
              ambiguous). The resolver emits
              :attr:`EventType.POSITION_RESOLUTION_UNKNOWN` and
              leaves the position ``open``.
            - ``not_found``: True when neither the active nor the
              closed query returned the requested ``condition_id``.
            - ``resolved_at``: from the ``endDate`` field if it is
              parseable as ISO 8601; else ``None`` (we don't
              depend on it for decision logic).
        """
        # Active / open markets first (Gamma default closed=false).
        result = self._get_market_once(condition_id, closed=None)
        if result is None:
            return None  # soft HTTP/parse failure — caller retries
        if not result.not_found:
            return result

        # Settled markets are excluded by Gamma's default closed=false
        # filter. Retry with closed=true so resolution can proceed.
        closed_result = self._get_market_once(condition_id, closed=True)
        if closed_result is None:
            return None
        return closed_result

    def _get_market_once(
        self,
        condition_id: str,
        *,
        closed: bool | None,
    ) -> MarketResolution | None:
        """Single Gamma ``/markets`` lookup for ``condition_id``.

        Args:
            condition_id: Hex condition id to look up.
            closed: When ``True``, include only closed markets.
                When ``None``, omit the param (Gamma defaults to
                open/active markets only).

        Returns:
            A parsed :class:`MarketResolution`, ``not_found=True``
            on an empty matching list, or ``None`` on transport /
            parse failure.
        """
        url = f"{self.base_url}/markets"
        params: dict[str, str] = {"condition_ids": condition_id}
        if closed is not None:
            params["closed"] = "true" if closed else "false"
        try:
            self._enforce_rate_limit()
            response = httpx.get(url, params=params, timeout=30.0)
        except httpx.HTTPError as exc:
            logger.warning("Gamma get_market: HTTP error for {}: {}", condition_id, exc)
            return None

        if response.status_code != 200:
            logger.warning("Gamma get_market: status {} for {}", response.status_code, condition_id)
            return None

        try:
            raw = response.json()
        except Exception as exc:
            logger.warning("Gamma get_market: JSON decode error for {}: {}", condition_id, exc)
            return None

        # The query form returns a list (zero or more markets). An
        # empty list means this query's filter found nothing — the
        # caller may retry with a different ``closed`` value.
        if isinstance(raw, list):
            if not raw:
                return MarketResolution(
                    condition_id=condition_id,
                    closed=False,
                    not_found=True,
                )
            for item in raw:
                if isinstance(item, dict):
                    parsed = self._parse_market_resolution(item, condition_id)
                    if parsed is not None:
                        return parsed
            # List contained entries but none matched our condition_id
            return MarketResolution(
                condition_id=condition_id,
                closed=False,
                not_found=True,
            )

        # Defensive: a single object response would also be acceptable,
        # but the documented shape is a list.
        if isinstance(raw, dict):
            return self._parse_market_resolution(raw, condition_id)

        logger.warning(
            "Gamma get_market: unexpected response type {} for {}",
            type(raw).__name__,
            condition_id,
        )
        return None

    @staticmethod
    def _parse_market_resolution(
        raw: dict[str, Any],
        condition_id: str,
    ) -> MarketResolution | None:
        """Parse a single Gamma ``/markets/{id}`` response body.

        The Gamma API encodes ``outcomes`` and ``outcomePrices`` as
        JSON-encoded strings (e.g. ``'["Yes", "No"]'``).

        Gamma's real field name is ``conditionId`` (camelCase);
        ``condition_id`` is kept only as a defensive fallback, mirroring
        :meth:`_parse_market`'s lookup for the same key.

        Returns ``None`` if the response does not include a
        parseable ``condition_id`` matching the request.
        """
        raw_condition_id = str(raw.get("conditionId", raw.get("condition_id", "")))
        if raw_condition_id != condition_id:
            return None

        closed = bool(raw.get("closed", False))

        # Decode outcomes + prices (Gamma returns these as JSON strings).
        outcomes: list[str] = []
        outcome_prices: list[float] = []
        try:
            raw_outcomes = raw.get("outcomes")
            if isinstance(raw_outcomes, str):
                outcomes = json.loads(raw_outcomes)
            elif isinstance(raw_outcomes, list):
                outcomes = [str(o) for o in raw_outcomes]

            raw_prices = raw.get("outcomePrices")
            if isinstance(raw_prices, str):
                outcome_prices = [float(p) for p in json.loads(raw_prices)]
            elif isinstance(raw_prices, list):
                outcome_prices = [float(p) for p in raw_prices]
        except (json.JSONDecodeError, ValueError, TypeError):
            outcomes = []
            outcome_prices = []

        # Determine the winning outcome: the side with price ~1.0.
        # For binary markets, outcomes are ["Yes", "No"] and prices
        # are [p_yes, p_no]. YES won if p_yes >= 0.99; NO won if
        # p_no >= 0.99. Anything else (mid-price, empty, ambiguous)
        # leaves winning_outcome=None.
        winning_outcome: MarketDirection | None = None
        if outcomes and outcome_prices and len(outcomes) == len(outcome_prices):
            for label, price in zip(outcomes, outcome_prices, strict=True):
                normalized = label.strip().upper()
                if price >= 0.99:
                    if normalized in ("YES", "Y"):
                        winning_outcome = "YES"
                    elif normalized in ("NO", "N"):
                        winning_outcome = "NO"
                    break  # only one side can win

        # An "invalid" market is one that's closed but has no
        # determinable winner — typically a UMA dispute or a market
        # the oracle refused to resolve.
        invalid = closed and winning_outcome is None

        # Optional: parse resolved_at from endDate. We don't depend
        # on it for any decision; it's only set on the event payload
        # if a future caller wants it.
        resolved_at: datetime | None = None
        end_date_raw = raw.get("endDate")
        if isinstance(end_date_raw, str):
            cleaned = end_date_raw.replace("Z", "+00:00")
            try:
                resolved_at = datetime.fromisoformat(cleaned)
                if resolved_at.tzinfo is None:
                    resolved_at = resolved_at.replace(tzinfo=UTC)
            except ValueError:
                resolved_at = None

        return MarketResolution(
            condition_id=condition_id,
            closed=closed,
            winning_outcome=winning_outcome,
            invalid=invalid,
            resolved_at=resolved_at,
        )
