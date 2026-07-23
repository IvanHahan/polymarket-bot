"""Forecast and station data models."""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Any

from pydantic import BaseModel, Field, HttpUrl, field_validator

from weather_forecast.models.market import TempMetric


class Forecast(BaseModel):
    """A single-model weather forecast for a city.

    Attributes:
        city: Human-readable city name.
        lat: Latitude of the forecast location.
        lon: Longitude of the forecast location.
        model_name: Name of the weather model (e.g. "best_match", "ecmwf", "gfs").
        temperatures: Daily temperatures (°C) for :attr:`metric` (high or low).
        dates: List of ISO date strings (YYYY-MM-DD) corresponding to temperatures.
        metric: Whether ``temperatures`` are daily highs or daily lows.
        timestamp: UTC datetime when the forecast was fetched.
    """

    city: str = Field(min_length=1)
    lat: float = Field(ge=-90.0, le=90.0)
    lon: float = Field(ge=-180.0, le=180.0)
    model_name: str = Field(min_length=1)
    temperatures: list[float]
    dates: list[str]
    metric: TempMetric = TempMetric.HIGH
    timestamp: datetime = Field(default_factory=lambda: datetime.now(UTC))

    @field_validator("temperatures")
    @classmethod
    def _temperatures_not_empty(cls, v: list[float]) -> list[float]:
        if not v:
            raise ValueError("temperatures must not be empty")
        return v

    @field_validator("dates")
    @classmethod
    def _dates_match_temperatures(cls, v: list[str], info: Any) -> list[str]:
        temperatures = info.data.get("temperatures")
        if temperatures is not None and len(v) != len(temperatures):
            raise ValueError("dates and temperatures must have the same length")
        if not v:
            raise ValueError("dates must not be empty")
        return v

    def to_dict(self) -> dict[str, Any]:
        """Serialize the forecast to a plain dictionary."""
        return self.model_dump(mode="json")

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Forecast:
        """Deserialize a forecast from a plain dictionary."""
        return cls.model_validate(data)


class EnsembleForecast(BaseModel):
    """An ensemble of forecasts from multiple weather models for a single city.

    Attributes:
        city: Human-readable city name.
        lat: Latitude of the forecast location.
        lon: Longitude of the forecast location.
        model_forecasts: Mapping from model name to its Forecast.
        metric: Extreme shared by all member forecasts.
    """

    city: str = Field(min_length=1)
    lat: float = Field(ge=-90.0, le=90.0)
    lon: float = Field(ge=-180.0, le=180.0)
    model_forecasts: dict[str, Forecast]
    metric: TempMetric = TempMetric.HIGH

    @field_validator("model_forecasts")
    @classmethod
    def _at_least_one_model(cls, v: dict[str, Forecast]) -> dict[str, Forecast]:
        if not v:
            raise ValueError("model_forecasts must contain at least one model")
        return v

    def model_temperatures_for_date(self, date: str) -> dict[str, float]:
        """Return a mapping of model_name -> temperature for a given date.

        Args:
            date: ISO date string (YYYY-MM-DD).

        Returns:
            Dictionary of model names to temperatures for that date.

        Raises:
            ValueError: If the date is not found in any model forecast.
        """
        result: dict[str, float] = {}
        for model_name, forecast in self.model_forecasts.items():
            try:
                idx = forecast.dates.index(date)
                result[model_name] = forecast.temperatures[idx]
            except ValueError:
                continue
        if not result:
            raise ValueError(f"date {date!r} not found in any model forecast")
        return result

    def all_model_names(self) -> list[str]:
        """Return a sorted list of model names in the ensemble."""
        return sorted(self.model_forecasts.keys())


class StationData(BaseModel):
    """Historical weather station data from NOAA ISD.

    Attributes:
        station_id: NOAA ISD station identifier (e.g., "037720099999").
        station_name: Human-readable station name (e.g., "London Heathrow").
        dates: List of calendar dates for which data was retrieved.
        temperatures: Daily temperatures (°C) for :attr:`metric`, aligned with
            ``dates``. A ``None`` entry indicates missing data for that date.
        metric: Whether ``temperatures`` are daily highs or daily lows.
        source_url: The NOAA API endpoint used to fetch the raw data.
    """

    station_id: str = Field(..., min_length=1, description="NOAA ISD station identifier")
    station_name: str = Field(..., min_length=1, description="Human-readable station name")
    dates: list[date] = Field(..., description="Calendar dates with available data")
    temperatures: list[float | None] = Field(
        ...,
        description="Daily temperatures (°C) for metric; None if data missing",
    )
    metric: TempMetric = TempMetric.HIGH
    source_url: HttpUrl = Field(..., description="NOAA API endpoint used for the fetch")

    model_config = {"frozen": True}

    @field_validator("temperatures")
    @classmethod
    def _temperatures_match_dates(cls, v: list[float | None], info: Any) -> list[float | None]:
        dates = info.data.get("dates")
        if dates is not None and len(v) != len(dates):
            raise ValueError("temperatures and dates must have the same length")
        return v

    @property
    def valid_temperatures(self) -> list[float]:
        """Return only non-missing temperatures."""
        return [t for t in self.temperatures if t is not None]

    @property
    def coverage_ratio(self) -> float:
        """Fraction of dates that have non-missing temperature data."""
        if not self.dates:
            return 0.0
        valid_count = sum(1 for t in self.temperatures if t is not None)
        return valid_count / len(self.dates)
