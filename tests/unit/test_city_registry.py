"""Unit tests for the city registry module."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

os.environ["_WEATHER_BOT_SKIP_IMPORT_VALIDATION"] = "1"

from weather_forecast.city_registry import (
    CityRecord,
    CityRegistry,
    CityRegistryConfig,
    StationRecord,
    get_city_registry,
    load_city_registry,
    reset_city_registry,
)


# ---------------------------------------------------------------------------
# StationRecord
# ---------------------------------------------------------------------------


class TestStationRecord:
    def test_valid_station(self) -> None:
        s = StationRecord(icao="EGLL", name="London Heathrow", id="037720099999")
        assert s.icao == "EGLL"
        assert s.id == "037720099999"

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
            lat=51.5074,
            lon=-0.1278,
            station=StationRecord(icao="EGLL", name="London Heathrow", id="037720099999"),
            active=True,
        )
        assert city.name == "London"
        assert city.lat == 51.5074
        assert city.lon == -0.1278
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
        with pytest.raises(ValidationError):
            CityRecord(
                name="Bad",
                lat=-91.0,
                lon=0.0,
                station=StationRecord(icao="X", name="X", id="1"),
                active=True,
            )

    def test_longitude_bounds(self) -> None:
        with pytest.raises(ValidationError):
            CityRecord(
                name="Bad",
                lat=0.0,
                lon=181.0,
                station=StationRecord(icao="X", name="X", id="1"),
                active=True,
            )
        with pytest.raises(ValidationError):
            CityRecord(
                name="Bad",
                lat=0.0,
                lon=-181.0,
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

    def test_get_returns_record_or_none(self) -> None:
        reg = CityRegistry({"a": _record("a")})
        assert reg.get("a") is not None
        assert reg.get("missing") is None

    def test_lookup_by_name_case_insensitive(self) -> None:
        reg = CityRegistry({"london": _record("London")})
        resolved = reg.lookup_by_name("london")
        assert resolved is not None
        key, record = resolved
        assert key == "london"
        assert record.name == "London"
        assert reg.lookup_by_name("LONDON") == resolved
        assert reg.lookup_by_name("Paris") is None

    def test_contains_and_len_and_iter(self) -> None:
        reg = CityRegistry({"a": _record("a"), "b": _record("b")})
        assert "a" in reg
        assert "missing" not in reg
        assert len(reg) == 2
        assert set(iter(reg)) == {"a", "b"}

    def test_construction_copies_input(self) -> None:
        src = {"a": _record("a")}
        reg = CityRegistry(src)
        src["b"] = _record("b")
        assert "b" not in reg


# ---------------------------------------------------------------------------
# CityRegistryConfig
# ---------------------------------------------------------------------------


class TestCityRegistryConfig:
    def test_default_yaml_path(self) -> None:
        cfg = CityRegistryConfig()
        assert cfg.yaml_path.name == "cities.yaml"

    def test_env_override(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        target = tmp_path / "custom.yaml"
        target.write_text("cities: {}")
        monkeypatch.setenv("CITY_REGISTRY__YAML_PATH", str(target))
        cfg = CityRegistryConfig()
        assert cfg.yaml_path == target


# ---------------------------------------------------------------------------
# load_city_registry
# ---------------------------------------------------------------------------


class TestLoadCityRegistry:
    def test_load_from_yaml_file(self, tmp_path: Path) -> None:
        cities_file = tmp_path / "cities.yaml"
        cities_file.write_text(
            yaml.safe_dump(
                {
                    "cities": {
                        "test_city": {
                            "name": "Test City",
                            "lat": 40.0,
                            "lon": -74.0,
                            "station": {
                                "icao": "KTEST",
                                "name": "Test Station",
                                "id": "12345678901",
                            },
                            "active": True,
                        }
                    }
                }
            )
        )
        reg = load_city_registry(CityRegistryConfig(yaml_path=cities_file))
        assert "test_city" in reg
        assert reg.get("test_city").name == "Test City"
        assert reg.get("test_city").station.icao == "KTEST"

    def test_invalid_city_data(self, tmp_path: Path) -> None:
        cities_file = tmp_path / "cities.yaml"
        cities_file.write_text(
            yaml.safe_dump(
                {
                    "cities": {
                        "bad_city": {
                            "name": "Bad",
                            "lat": 999.0,
                            "lon": 0.0,
                            "station": {"icao": "X", "name": "X", "id": "1"},
                            "active": True,
                        }
                    }
                }
            )
        )
        with pytest.raises(ValidationError):
            load_city_registry(CityRegistryConfig(yaml_path=cities_file))

    def test_file_not_found(self) -> None:
        with pytest.raises(FileNotFoundError):
            load_city_registry(CityRegistryConfig(yaml_path=Path("/nonexistent/cities.yaml")))


# ---------------------------------------------------------------------------
# get_city_registry singleton
# ---------------------------------------------------------------------------


class TestGetCityRegistry:
    def test_returns_same_instance(self) -> None:
        reset_city_registry()
        r1 = get_city_registry()
        r2 = get_city_registry()
        assert r1 is r2

    def test_reset_reloads(self) -> None:
        reset_city_registry()
        r1 = get_city_registry()
        reset_city_registry()
        r2 = get_city_registry()
        # Different instance after reset (yaml file unchanged, but cache cleared)
        assert r1 is not r2

    def test_real_cities_load(self) -> None:
        reset_city_registry()
        reg = get_city_registry()
        assert "london" in reg
        assert "new_york" in reg
        assert "tokyo" in reg
        london = reg.get("london")
        assert london is not None
        assert london.name == "London"
        assert london.lat == 51.5074
        assert london.station.icao == "EGLL"
        assert london.active is True
