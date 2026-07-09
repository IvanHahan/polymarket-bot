"""Polymarket weather event models from the Gamma API."""

from __future__ import annotations

from collections.abc import Iterator

from pydantic import BaseModel, Field

from weather_forecast.models.market import Market
from weather_forecast.models.settlement import SettlementInfo


class WeatherEvent(BaseModel):
    """A Polymarket weather event with optional settlement metadata.

    Attributes:
        title: Event title (e.g. daily high/low temperature question).
        slug: URL slug from Gamma.
        city: Parsed city display name, if extractable from the title.
        settlement: Settlement station metadata, if extractable from rules.
        liquidity: Aggregate liquidity across all bucket sub-markets (USD).
        markets: Parsed bucket sub-markets belonging to this event.
    """

    title: str = Field(min_length=1)
    slug: str = ""
    city: str | None = None
    settlement: SettlementInfo | None = None
    liquidity: float = Field(ge=0.0, default=0.0)
    markets: list[Market] = Field(default_factory=list)

    model_config = {"frozen": True}


class WeatherEventList(BaseModel):
    """Collection of :class:`WeatherEvent` objects."""

    events: list[WeatherEvent] = Field(default_factory=list)

    def __len__(self) -> int:
        return len(self.events)

    def __iter__(self) -> Iterator[WeatherEvent]:  # type: ignore[override]
        return iter(self.events)


__all__ = ["WeatherEvent", "WeatherEventList"]
