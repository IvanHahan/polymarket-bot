"""Unit tests for the city registry module."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from pydantic import ValidationError

os.environ["_WEATHER_BOT_SKIP_IMPORT_VALIDATION"] = "1"

from weather_forecast.city_registry import (
    CityRecord,
    CityRegistry,
    StationRecord,
    get_city_registry,
    load_city_registry,
    load_city_registry_from_db,
    reset_city_registry,
)
from weather_forecast.config import get_settings
from weather_forecast.db.cities_crud import CityRow, replace_active_set


# ---------------------------------------------------------------------------
# StationRecord
# ---------------------------------------------------------------------------


class TestStationRecord:
    def test_valid_station(self) -> None:
        s = StationRecord(icao="EGLC", name="London City Airport", id="03776099999")
        assert s.icao == "EGLC"
        assert s.id == "03776099999"

    def test_empty_icao_rejected(self) -> None:
        with pytest.raises(ValidationError):
            StationRecord(icao="", name="X", id="1")


# ---------------------------------------------------------------------------
# CityRecord
# ---------------------------------------------------------------------------


class TestCityRecord:
    """Tests for CityRecord validation."""

    def test_valid_city(self) -> None:
        city = CityRecord(
            name="London",
            lat=51.5048,
            lon=0.0495,
            station=StationRecord(icao="EGLC", name="London City Airport", id="03776099999"),
            active=True,
        )
        assert city.name == "London"
        assert city.lat == 51.5048
        assert city.active is True

    def test_latitude_bounds(self) -> None:
        with pytest.raises(ValidationError):
            CityRecord(
                name="Bad",
                lat=91.0,
                lon=0.0,
                station=StationRecord(icao="X", name="X", id="1"),
                active=True,
            )


# ---------------------------------------------------------------------------
# CityRegistry
# ---------------------------------------------------------------------------


def _record(key: str, *, active: bool = True, name: str | None = None) -> CityRecord:
    return CityRecord(
        name=name or key.title(),
        lat=0.0,
        lon=0.0,
        station=StationRecord(icao=f"K{key[:3].upper()}", name=f"Station {key}", id=key),
        active=active,
    )


class TestCityRegistry:
    def test_all_returns_every_record(self) -> None:
        reg = CityRegistry({"a": _record("a"), "b": _record("b", active=False)})
        assert set(reg.all().keys()) == {"a", "b"}

    def test_active_filters_inactive(self) -> None:
        reg = CityRegistry({"a": _record("a"), "b": _record("b", active=False)})
        assert set(reg.active().keys()) == {"a"}

    def test_lookup_by_name_case_insensitive(self) -> None:
        reg = CityRegistry({"london": _record("London")})
        resolved = reg.lookup_by_name("london")
        assert resolved is not None
        key, record = resolved
        assert key == "london"
        assert record.name == "London"

    def test_lookup_by_name_accent_insensitive(self) -> None:
        reg = CityRegistry({"sao_paulo": _record("Sao Paulo")})
        resolved = reg.lookup_by_name("São Paulo")
        assert resolved is not None
        key, record = resolved
        assert key == "sao_paulo"
        assert record.name == "Sao Paulo"

    def test_lookup_by_name_nyc_aliases(self) -> None:
        reg = CityRegistry({"nyc": _record("nyc", name="Nyc")})
        for label in ("New York", "NYC", "nyc", "Nyc"):
            resolved = reg.lookup_by_name(label)
            assert resolved is not None, label
            assert resolved[0] == "nyc"

    def test_lookup_by_name_new_york_key(self) -> None:
        reg = CityRegistry({"new_york": _record("new_york", name="New York")})
        resolved = reg.lookup_by_name("NYC")
        assert resolved is not None
        assert resolved[0] == "new_york"


# ---------------------------------------------------------------------------
# load_city_registry / DB
# ---------------------------------------------------------------------------


@pytest.fixture
def memory_db(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    db_file = tmp_path / "test.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_file}")
    get_settings.cache_clear()
    reset_city_registry()


class TestLoadCityRegistry:
    def test_load_from_explicit_records(self) -> None:
        reg = load_city_registry({"london": _record("london")})
        assert "london" in reg

    def test_load_from_db(self, memory_db: None) -> None:
        replace_active_set(
            [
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
        )
        reg = load_city_registry_from_db()
        assert reg.get("london") is not None
        assert reg.get("london").station.icao == "EGLC"


# ---------------------------------------------------------------------------
# get_city_registry singleton
# ---------------------------------------------------------------------------


class TestGetCityRegistry:
    def test_returns_same_instance(self, memory_db: None) -> None:
        replace_active_set(
            [
                CityRow(
                    city_key="london",
                    display_name="London",
                    lat=51.5048,
                    lon=0.0495,
                    station_icao="EGLC",
                    station_name="London City Airport",
                    station_id="03776099999",
                    resolution_source="https://example.com/EGLC",
                    liquidity_usd=0.0,
                    active=True,
                )
            ]
        )
        r1 = get_city_registry()
        r2 = get_city_registry()
        assert r1 is r2

    def test_reset_reloads(self, memory_db: None) -> None:
        replace_active_set(
            [
                CityRow(
                    city_key="london",
                    display_name="London",
                    lat=51.5048,
                    lon=0.0495,
                    station_icao="EGLC",
                    station_name="London City Airport",
                    station_id="03776099999",
                    resolution_source="https://example.com/EGLC",
                    liquidity_usd=0.0,
                    active=True,
                )
            ]
        )
        r1 = get_city_registry()
        reset_city_registry()
        r2 = get_city_registry()
        assert r1 is not r2
