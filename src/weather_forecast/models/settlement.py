"""Settlement metadata extracted from Polymarket Gamma event rules."""

from __future__ import annotations

from pydantic import BaseModel, Field


class SettlementInfo(BaseModel):
    """Verified settlement station for a Polymarket weather event.

    Attributes:
        icao: ICAO airport code parsed from the Wunderground URL.
        station_name: Human-readable station name from the event description.
        resolution_source: Full Wunderground URL used for market resolution.
    """

    icao: str = Field(min_length=4, max_length=4)
    station_name: str = Field(min_length=1)
    resolution_source: str = Field(min_length=1)

    model_config = {"frozen": True}


__all__ = ["SettlementInfo"]
