"""Unit tests for cities CRUD."""

from __future__ import annotations

from pathlib import Path

import pytest

from weather_forecast.config import get_settings
from weather_forecast.db.cities_crud import (
    CityRow,
    count_cities,
    list_active_cities,
    replace_active_set,
)


@pytest.fixture
def memory_db(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    db_file = tmp_path / "test.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_file}")
    get_settings.cache_clear()


def test_replace_active_set(memory_db: None) -> None:
    rows = [
        CityRow(
            city_key="london",
            display_name="London",
            lat=51.5048,
            lon=0.0495,
            station_icao="EGLC",
            station_name="London City Airport",
            station_id="03776099999",
            resolution_source="https://example.com/EGLC",
            liquidity_usd=1000.0,
            active=True,
        )
    ]
    replace_active_set(rows)
    assert count_cities() == 1
    active = list_active_cities()
    assert active["london"].station.icao == "EGLC"

    replace_active_set([])
    assert count_cities() == 0
