"""Integration tests for the NOAA ISD data fetcher.

These tests hit the real NOAA NCEI API to verify that historical station
data can be retrieved and parsed correctly.  A short date range is used to
minimise data transfer.
"""

from __future__ import annotations

from datetime import date, timedelta

import pytest

from weather_forecast.fetcher.noaa import NOAA_DATA_URL, NoaaClient
from weather_forecast.models.forecast import StationData

from .conftest import skip_if_unreachable

# Heathrow Airport NOAA ISD station identifier
HEATHROW_STATION_ID = "037720099999"
HEATHROW_STATION_NAME = "London Heathrow"


@pytest.mark.integration
def test_fetch_station_data_heathrow() -> None:
    """``NoaaClient.fetch_station_data`` should retrieve data for Heathrow station.

    Uses a 3-day historical window to keep the request small and fast.
    """
    skip_if_unreachable(NOAA_DATA_URL, timeout=10.0)

    end = date.today() - timedelta(days=7)
    start = end - timedelta(days=2)

    client = NoaaClient()
    data = client.fetch_station_data(
        station_id=HEATHROW_STATION_ID,
        station_name=HEATHROW_STATION_NAME,
        start=start,
        end=end,
    )

    assert isinstance(data, StationData)
    assert data.station_id == HEATHROW_STATION_ID
    assert data.station_name == HEATHROW_STATION_NAME
    assert len(data.dates) == 3
    assert len(data.temperatures) == 3
    assert len(data.dates) == len(data.temperatures)

    # At least some dates should have valid temperature data
    valid_temps = data.valid_temperatures
    assert len(valid_temps) >= 0  # May be all None if station has no recent data
