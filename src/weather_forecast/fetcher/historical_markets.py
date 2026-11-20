"""Read-only clients for historical weather-market replay."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from typing import TYPE_CHECKING, Annotated

from pydantic import BaseModel, Field, Json, TypeAdapter

from weather_forecast.fetcher.gamma import GAMMA_API_BASE

if TYPE_CHECKING:
    from collections.abc import Iterator
    from zoneinfo import ZoneInfo

    import httpx

_TRADES_URL = "https://data-api.polymarket.com/v2/trades"
_ARCHIVE_URL = "https://single-runs-api.open-meteo.com/v1/forecast"
Price = Annotated[float, Field(ge=0, le=1)]


class HistoricalMarket(BaseModel):
    """Gamma fields needed to select and settle a binary contract."""

    condition_id: str = Field(alias="conditionId")
    question: str
    description: str | None = None
    end_date: datetime = Field(alias="endDate")
    accepting_orders_at: datetime | None = Field(alias="acceptingOrdersTimestamp", default=None)
    closed: bool = False
    resolution_status: str | None = Field(alias="umaResolutionStatus", default=None)
    outcomes: list[str] | Json[list[str]]
    outcome_prices: list[float] | Json[list[float]] = Field(alias="outcomePrices")
    token_ids: list[str] | Json[list[str]] = Field(alias="clobTokenIds")

    def tokens_and_winner(self) -> tuple[dict[str, str], str] | None:
        """Return token IDs and the verified winner, if one exists."""
        if (
            not self.closed
            or self.resolution_status != "resolved"
            or len(self.outcomes) != 2
            or set(self.outcomes) != {"Yes", "No"}
            or len(self.token_ids) != 2
            or sorted(self.outcome_prices) != [0.0, 1.0]
        ):
            return None
        return (
            dict(zip(self.outcomes, self.token_ids, strict=True)),
            self.outcomes[self.outcome_prices.index(1.0)],
        )


class HistoricalEvent(BaseModel):
    """Gamma event and its component contracts."""

    slug: str
    resolution_source: str | None = Field(alias="resolutionSource", default=None)
    markets: list[HistoricalMarket]


class TradePrint(BaseModel):
    """Public trade fields used by replay."""

    token_id: str
    price: Price
    timestamp: int
    size: float = Field(default=0.0, ge=0)
    side: str = ""
    outcome: str = ""


class TradePagination(BaseModel):
    """Continuation for the public trade feed."""

    next_cursor: str | None = None


class TradePage(BaseModel):
    """A page of public executions, newest first."""

    data: list[TradePrint]
    pagination: TradePagination


class HourlyTemperature(BaseModel):
    """Hourly temperatures from an archived model run."""

    time: list[datetime]
    temperature_2m: list[float | None]


class ArchivedRun(BaseModel):
    """Open-Meteo single-run response."""

    hourly: HourlyTemperature


def get_event(client: httpx.Client, slug: str) -> HistoricalEvent | None:
    """Look up a weather event by its Gamma slug."""
    response = client.get(f"{GAMMA_API_BASE}/events", params={"slug": slug})
    response.raise_for_status()
    events = TypeAdapter(list[HistoricalEvent]).validate_json(response.content)
    return next((event for event in events if event.slug == slug), None)


def iter_trade_history(
    client: httpx.Client,
    condition_id: str,
    decision: datetime,
    max_age: timedelta,
) -> Iterator[TradePrint]:
    """Yield recent pre-decision prints in descending timestamp order."""
    cutoff = (decision - max_age).timestamp()
    cursor: str | None = None
    while True:
        params = {"condition_id": condition_id, "limit": "200"}
        if cursor:
            params["cursor"] = cursor
        response = client.get(_TRADES_URL, params=params)
        response.raise_for_status()
        page = TradePage.model_validate_json(response.content)
        for trade in page.data:
            if trade.timestamp < cutoff:
                return
            if trade.timestamp <= decision.timestamp():
                yield trade
        next_cursor = page.pagination.next_cursor
        if not next_cursor:
            return
        if next_cursor == cursor:
            raise ValueError("Public trade feed returned a repeated cursor")
        cursor = next_cursor


def get_recent_trades(
    client: httpx.Client,
    condition_id: str,
    decision: datetime,
    max_age: timedelta,
) -> dict[str, TradePrint]:
    """Find each token's latest usable trade at or before the decision."""
    latest: dict[str, TradePrint] = {}
    for trade in iter_trade_history(client, condition_id, decision, max_age):
        latest.setdefault(trade.token_id, trade)
        if len(latest) == 2:
            break
    return latest


def get_archived_temperatures(
    client: httpx.Client,
    *,
    lat: float,
    lon: float,
    model: str,
    run: datetime,
    target: date,
    timezone: ZoneInfo,
) -> list[float]:
    """Fetch an individual UTC run and keep a complete local calendar day."""
    response = client.get(
        _ARCHIVE_URL,
        params={
            "latitude": lat,
            "longitude": lon,
            "hourly": "temperature_2m",
            "models": model,
            "run": run.astimezone(UTC).strftime("%Y-%m-%dT%H:%M"),
            "forecast_days": 4,
        },
    )
    if response.status_code == 404:
        return []
    if response.status_code == 400 and "requested model run is not available" in response.text:
        return []
    response.raise_for_status()
    hourly = ArchivedRun.model_validate_json(response.content).hourly
    values = {
        (instant.replace(tzinfo=UTC) if instant.tzinfo is None else instant.astimezone(UTC)): value
        for instant, value in zip(hourly.time, hourly.temperature_2m, strict=True)
        if value is not None
    }
    origin = datetime.combine(target, datetime.min.time(), timezone).astimezone(UTC)
    end = datetime.combine(target + timedelta(days=1), datetime.min.time(), timezone).astimezone(
        UTC
    )
    instant = origin.replace(minute=0, second=0, microsecond=0)
    if instant < origin:
        instant += timedelta(hours=1)
    expected = []
    while instant < end:
        expected.append(instant)
        instant += timedelta(hours=1)
    return [values[instant] for instant in expected] if all(t in values for t in expected) else []
