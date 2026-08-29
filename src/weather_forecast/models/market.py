from __future__ import annotations

import re
from datetime import UTC, datetime
from enum import StrEnum
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, Field, field_validator

if TYPE_CHECKING:
    from collections.abc import Iterator


class BucketKind(StrEnum):
    """How the market question maps onto the continuous temperature axis.

    Aligned with the 1°C half-open bins used for exact markets ``[T, T+1)``:

    * ``EXACT`` — probability mass in ``[T, T+1)``.
    * ``AT_MOST`` — ``(-∞, T+1)`` (``T°C or below`` / ``at most T``).
    * ``AT_LEAST`` — ``[T, ∞)`` (``T°C or above`` / ``at least T``).
    * ``BELOW`` — ``(-∞, T)`` (bare ``below T`` / ``under T``).
    * ``ABOVE`` — ``[T+1, ∞)`` (bare ``above T`` / ``over T``).
    """

    EXACT = "exact"
    AT_MOST = "at_most"
    AT_LEAST = "at_least"
    BELOW = "below"
    ABOVE = "above"


class TempMetric(StrEnum):
    """Whether the market settles on daily high or daily low temperature.

    Polymarket weather events are either ``highest temperature`` or
    ``lowest temperature`` questions. Forecasts, NOAA bias, and edge
    detection must use the matching extreme — scoring a low market with
    daily-max forecasts produces systematically wrong sides.
    """

    HIGH = "high"
    LOW = "low"


class Market(BaseModel):
    """Represents a Polymarket weather prediction market.

    Attributes:
        condition_id: Unique market identifier from Polymarket.
        question: Full market question text (e.g. "Highest temperature in London
            on June 5 -- will it be 18°C?").
        city: City name extracted from the question text.
        bucket_temp: Temperature bucket value extracted from the question.
        bucket_kind: How ``bucket_temp`` maps onto the continuous axis
            (exact 1°C bin vs open-ended tails).
        metric: Daily high vs low — which extreme the market settles on.
        token_ids: Mapping of outcome name ("Yes", "No") to token ID string.
        outcome_prices: Mapping of outcome name to current price (0.01-0.99).
        liquidity: Total market liquidity in USD.
        expiration_date: When the market resolves (UTC).
    """

    condition_id: str = Field(min_length=1)
    question: str = Field(min_length=1)
    city: str | None = None
    bucket_temp: float | None = None
    bucket_kind: BucketKind = BucketKind.EXACT
    metric: TempMetric = TempMetric.HIGH
    token_ids: dict[str, str] = Field(default_factory=dict)
    outcome_prices: dict[str, float] = Field(default_factory=dict)
    liquidity: float = Field(ge=0.0)
    expiration_date: datetime

    @field_validator("expiration_date", mode="before")
    @classmethod
    def _parse_expiration(cls, value: Any) -> datetime:  # noqa: ANN401
        """Parse ISO datetime strings into timezone-aware datetime objects."""
        if isinstance(value, datetime):
            if value.tzinfo is None:
                return value.replace(tzinfo=UTC)
            return value
        if isinstance(value, str):
            # Handle common ISO formats with or without Z suffix
            cleaned = value.replace("Z", "+00:00")
            dt = datetime.fromisoformat(cleaned)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=UTC)
            return dt
        msg = f"Expected datetime or string, got {type(value).__name__}"
        raise TypeError(msg)

    @field_validator("outcome_prices", mode="before")
    @classmethod
    def _parse_outcome_prices(cls, value: Any) -> Any:  # noqa: ANN401
        """Coerce string prices to floats."""
        if not isinstance(value, dict):
            # Not a dict — hand the original value back unchanged so
            # pydantic's own type validation (not this validator) is
            # what rejects it; this "before" hook only needs to coerce
            # the shape it actually recognises.
            return value
        result: dict[str, float] = {}
        for k, v in value.items():
            if isinstance(v, str) or isinstance(v, (int, float)):
                result[k] = float(v)
        return result

    model_config = {"frozen": True}


class MarketList(BaseModel):
    """A collection of markets with helper methods for filtering and access.

    Attributes:
        markets: List of Market objects.
    """

    markets: list[Market] = Field(default_factory=list)

    def filter_by_liquidity(self, min_liquidity: float) -> MarketList:
        """Return a new MarketList containing only markets with liquidity
        greater than or equal to the threshold.

        Args:
            min_liquidity: Minimum liquidity threshold in USD.

        Returns:
            A new MarketList with filtered markets.
        """
        filtered = [m for m in self.markets if m.liquidity >= min_liquidity]
        return MarketList(markets=filtered)

    def filter_by_city(self, city: str) -> MarketList:
        """Return markets matching the given city name (case-insensitive).

        Args:
            city: City name to match.

        Returns:
            A new MarketList with matching markets.
        """
        city_lower = city.lower()
        filtered = [m for m in self.markets if m.city is not None and m.city.lower() == city_lower]
        return MarketList(markets=filtered)

    def filter_by_bucket_temp(self, temp: float) -> MarketList:
        """Return markets with the specified bucket temperature.

        Args:
            temp: Temperature bucket value to match.

        Returns:
            A new MarketList with matching markets.
        """
        filtered = [m for m in self.markets if m.bucket_temp is not None and m.bucket_temp == temp]
        return MarketList(markets=filtered)

    def __len__(self) -> int:
        """Return the number of markets in the list."""
        return len(self.markets)

    def __iter__(self) -> Iterator[Market]:  # type: ignore[override]
        """Iterate over markets.

        Deliberately overrides pydantic's ``BaseModel.__iter__`` (which
        yields ``(field_name, value)`` pairs) so ``for m in market_list``
        yields :class:`Market` objects, matching how callers actually use
        this collection type; hence the ``type: ignore[override]``.
        """
        return iter(self.markets)

    def __getitem__(self, index: int) -> Market:
        """Get a market by index."""
        return self.markets[index]


class ParsedQuestion(BaseModel):
    """Result of parsing a market question text.

    Attributes:
        city: Extracted city name, or None if not found.
        bucket_temp: Extracted temperature value, or None if not found.
        bucket_kind: How the temperature maps onto the continuous axis.
        metric: Daily high vs low extreme referenced by the question.
    """

    city: str | None = None
    bucket_temp: float | None = None
    bucket_kind: BucketKind = BucketKind.EXACT
    metric: TempMetric = TempMetric.HIGH


# Known city names from configuration. These are used for heuristic extraction
# from market question text. The keys are normalized lowercase names.
_KNOWN_CITIES: set[str] = {
    "london",
    "new york",
    "nyc",
    "tokyo",
    "paris",
    "berlin",
    "sydney",
    "singapore",
    "dubai",
    "mumbai",
    "los angeles",
    "chicago",
    "miami",
    "toronto",
    "hong kong",
    "shanghai",
    "beijing",
    "moscow",
    "istanbul",
    "cairo",
    "johannesburg",
    "mexico city",
    "sao paulo",
    "buenos aires",
    "seattle",
    "atlanta",
    "dallas",
    "denver",
    "houston",
    "austin",
    "san francisco",
    "rome",
    "madrid",
    "amsterdam",
    "vienna",
    "prague",
    "warsaw",
    "stockholm",
    "oslo",
    "helsinki",
    "copenhagen",
    "dublin",
    "lisbon",
    "athens",
    "budapest",
    "bucharest",
    "zagreb",
    "sofia",
    "belgrade",
    "bratislava",
    "ljubljana",
    "tallinn",
    "riga",
    "vilnius",
    "kiev",
    "minsk",
    "chisinau",
    "tirana",
    "podgorica",
    "sarajevo",
    "skopje",
    "pristina",
    "valletta",
    "nicosia",
    "luxembourg",
    "monaco",
    "andorra la vella",
    "san marino",
    "vaduz",
    "bern",
    "geneva",
    "zurich",
    "milan",
    "venice",
    "florence",
    "naples",
    "turin",
    "bologna",
    "genoa",
    "palermo",
    "catania",
    "bari",
    "verona",
    "trieste",
    "taranto",
    "brescia",
    "parma",
    "padua",
    "modena",
    "reggio emilia",
    "ravenna",
    "rimini",
    "ferrara",
    "forli",
    "pesaro",
    "ancona",
    "perugia",
    "terni",
    "foligno",
    "citta di castello",
    "spoleto",
    "gubbio",
    "assisi",
    "norcia",
    "cascia",
    "orvieto",
    "amelia",
    "narni",
    "san gemini",
    "todi",
    "marsciano",
    "corciano",
    "magione",
    "passignano sul trasimeno",
    "tuoro sul trasimeno",
    "castiglione del lago",
    "citta della pieve",
    "san casciano dei bagni",
    "chianciano terme",
    "montepulciano",
    "pienza",
    "montalcino",
    "san quirico d'orcia",
    "castelnuovo berardenga",
    "gaiole in chianti",
    "radda in chianti",
    "castellina in chianti",
    "poggibonsi",
    "colle di val d'elsa",
    "san gimignano",
    "volterra",
    "casole d'elsa",
    "radicondoli",
    "chiusdino",
    "sovicille",
    "monteriggioni",
    "siena",
}

# Temperature extraction patterns
_TEMP_PATTERNS: list[re.Pattern[str]] = [
    # ---- Celsius patterns (tried first) ----
    # Polymarket city-temperature markets (real Gamma API format as of 2026-07):
    # "Will the highest temperature in London be 22°C [or below/above]?"
    re.compile(r"\bbe\s+(-?\d+(?:\.\d+)?)\s*°\s*[Cc]\b", re.IGNORECASE),
    # "...be 22 degrees [or below]?"
    re.compile(r"\bbe\s+(-?\d+(?:\.\d+)?)\s+degrees?\b", re.IGNORECASE),
    # generic "22°C" (degree sign, with or without a preceding verb)
    re.compile(r"(-?\d+(?:\.\d+)?)\s*°\s*[Cc]\b", re.IGNORECASE),
    # "will it be 18°C?" or "will it be 18 degrees?"
    re.compile(r"will\s+it\s+be\s+(-?\d+(?:\.\d+)?)\s*(?:°[Cc]|degrees?|°)?", re.IGNORECASE),
    # "reach 18°C" or "reach 18 degrees"
    re.compile(r"reach\s+(-?\d+(?:\.\d+)?)\s*(?:°[Cc]|degrees?|°)?", re.IGNORECASE),
    # "above 18°C" or "below 18°C"
    re.compile(
        r"(?:above|below|over|under)\s+(-?\d+(?:\.\d+)?)\s*(?:°[Cc]|degrees?|°)?", re.IGNORECASE
    ),
    # "at least 18°C" or "at most 18°C"
    re.compile(
        r"(?:at\s+least|at\s+most)\s+(-?\d+(?:\.\d+)?)\s*(?:°[Cc]|degrees?|°)?", re.IGNORECASE
    ),
    # "18°C or higher" or "18°C or lower"
    re.compile(r"(-?\d+(?:\.\d+)?)\s*(?:°[Cc]|degrees?|°)?\s+or\s+(?:higher|lower)", re.IGNORECASE),
    # "temperature of 18°C" or "temp of 18"
    re.compile(r"(?:temperature|temp)\s+(?:of|is)\s+(-?\d+(?:\.\d+)?)", re.IGNORECASE),
    # "18 degrees Celsius" or "18 degrees centigrade"
    re.compile(r"(-?\d+(?:\.\d+)?)\s+degrees?\s+(?:celsius|centigrade)", re.IGNORECASE),
    # "18 C" or "18c" (standalone)
    re.compile(r"\b(-?\d+(?:\.\d+)?)\s*[Cc]\b", re.IGNORECASE),
]

# Fahrenheit patterns — tried only after Celsius patterns fail.
# Extracted values are converted to Celsius (°C = (°F - 32) × 5/9).
_FAHRENHEIT_RANGE = re.compile(r"between\s+\d+\s*-\s*\d+\s*°?\s*f", re.IGNORECASE)


def is_fahrenheit_range_market(question: str) -> bool:
    """Return ``True`` for US-style ``between X-Y°F`` range bucket questions."""
    return bool(_FAHRENHEIT_RANGE.search(question))


_FAHRENHEIT_PATTERNS: list[re.Pattern[str]] = [
    re.compile(r"\bbe\s+(-?\d+(?:\.\d+)?)\s*°\s*[Ff]\b", re.IGNORECASE),
    re.compile(r"\bbe\s+(-?\d+(?:\.\d+)?)\s+degrees?\s+fahrenheit\b", re.IGNORECASE),
    re.compile(r"(-?\d+(?:\.\d+)?)\s*°\s*[Ff]\b", re.IGNORECASE),
    re.compile(r"will\s+it\s+be\s+(-?\d+(?:\.\d+)?)\s*°\s*[Ff]", re.IGNORECASE),
    re.compile(r"reach\s+(-?\d+(?:\.\d+)?)\s*°\s*[Ff]", re.IGNORECASE),
    re.compile(r"(?:above|below|over|under)\s+(-?\d+(?:\.\d+)?)\s*°\s*[Ff]", re.IGNORECASE),
    re.compile(r"(?:at\s+least|at\s+most)\s+(-?\d+(?:\.\d+)?)\s*°\s*[Ff]", re.IGNORECASE),
    re.compile(r"(-?\d+(?:\.\d+)?)\s*°\s*[Ff]\s+or\s+(?:higher|lower)", re.IGNORECASE),
    re.compile(r"(?:temperature|temp)\s+(?:of|is)\s+(-?\d+(?:\.\d+)?)\s*°\s*[Ff]", re.IGNORECASE),
    re.compile(r"(-?\d+(?:\.\d+)?)\s+degrees?\s+fahrenheit", re.IGNORECASE),
    re.compile(r"\b(-?\d+(?:\.\d+)?)\s*[Ff]\b", re.IGNORECASE),
]


def _infer_bucket_kind(question: str) -> BucketKind:
    """Infer open-ended vs exact bucket semantics from question phrasing.

    Checks inclusive phrases (``or below``, ``at most``, …) before bare
    ``below`` / ``above`` so ``22°C or below`` is not classified as
    ``BELOW``.
    """
    q = question.lower()

    if re.search(r"\bor\s+(?:below|lower)\b", q) or re.search(r"\bat\s+most\b", q):
        return BucketKind.AT_MOST
    if re.search(r"\bor\s+(?:above|higher)\b", q) or re.search(r"\bat\s+least\b", q):
        return BucketKind.AT_LEAST
    if re.search(r"\b(?:below|under)\s+", q):
        return BucketKind.BELOW
    if re.search(r"\b(?:above|over)\s+", q):
        return BucketKind.ABOVE
    return BucketKind.EXACT


def _infer_temp_metric(question: str) -> TempMetric:
    """Infer daily high vs low from question phrasing.

    ``lowest`` wins over ``highest`` when both appear (should not happen
    in Polymarket titles). Legacy questions without either word default
    to :attr:`TempMetric.HIGH`.
    """
    q = question.lower()
    if re.search(r"\blowest\b", q):
        return TempMetric.LOW
    if re.search(r"\bhighest\b", q):
        return TempMetric.HIGH
    return TempMetric.HIGH


def parse_question(question: str, known_cities: set[str] | None = None) -> ParsedQuestion:
    """Extract city name and temperature bucket from a market question.

    Uses heuristic pattern matching to identify known city names and temperature
    values within the question text. Handles various phrasing conventions used
    in Polymarket weather markets.

    Args:
        question: The market question text.
        known_cities: Optional set of lowercase city names to search for.
            Defaults to the built-in list of common cities.

    Returns:
        ParsedQuestion with extracted city, bucket_temp, bucket_kind
        (``EXACT`` when no open-ended phrasing is detected), and metric.
    """
    cities = known_cities if known_cities is not None else _KNOWN_CITIES
    question_lower = question.lower()

    # Extract city: look for known city names (prefer longer matches)
    city: str | None = None
    matched_city = ""
    for city_name in cities:
        if city_name in question_lower:
            if len(city_name) > len(matched_city):
                matched_city = city_name
                city = city_name.title()

    # Special cases that title() mangles (NYC → Nyc) or that need spaces.
    if city and city.lower() in {"new york", "nyc"}:
        city = "New York"
    if city and city.lower() == "hong kong":
        city = "Hong Kong"
    if city and city.lower() == "los angeles":
        city = "Los Angeles"
    if city and city.lower() == "mexico city":
        city = "Mexico City"
    if city and city.lower() == "sao paulo":
        city = "Sao Paulo"
    if city and city.lower() == "buenos aires":
        city = "Buenos Aires"
    if city and city.lower() == "san francisco":
        city = "San Francisco"

    # Extract temperature: try Celsius patterns first, then Fahrenheit (converted)
    bucket_temp: float | None = None
    for pattern in _TEMP_PATTERNS:
        match = pattern.search(question)
        if match:
            try:
                bucket_temp = float(match.group(1))
                break
            except (ValueError, IndexError):
                continue

    if bucket_temp is None:
        for pattern in _FAHRENHEIT_PATTERNS:
            match = pattern.search(question)
            if match:
                try:
                    f_val = float(match.group(1))
                    bucket_temp = (f_val - 32.0) * 5.0 / 9.0
                    break
                except (ValueError, IndexError):
                    continue

    bucket_kind = _infer_bucket_kind(question) if bucket_temp is not None else BucketKind.EXACT
    metric = _infer_temp_metric(question)
    return ParsedQuestion(
        city=city,
        bucket_temp=bucket_temp,
        bucket_kind=bucket_kind,
        metric=metric,
    )
