"""Unit tests for the ICAO → NOAA station registry."""

from __future__ import annotations

from weather_forecast.fetcher.station_registry import known_icaos, lookup_icao


class TestLookupIcao:
    def test_london_city(self) -> None:
        mapped = lookup_icao("EGLC")
        assert mapped is not None
        station, lat, lon = mapped
        assert station.icao == "EGLC"
        assert station.id == "03776099999"
        assert lat == 51.5048

    def test_tokyo_haneda(self) -> None:
        mapped = lookup_icao("rjtt")
        assert mapped is not None
        station, _, _ = mapped
        assert station.icao == "RJTT"
        assert station.id == "47671099999"

    def test_warsaw_chopin(self) -> None:
        mapped = lookup_icao("EPWA")
        assert mapped is not None
        station, lat, lon = mapped
        assert station.icao == "EPWA"
        assert station.id == "12375099999"
        assert station.name == "Warsaw Chopin Airport"
        assert lat == 52.166
        assert lon == 20.967

    def test_milan_malpensa(self) -> None:
        mapped = lookup_icao("limc")
        assert mapped is not None
        station, _, _ = mapped
        assert station.icao == "LIMC"
        assert station.id == "16066099999"

    def test_mexico_city(self) -> None:
        mapped = lookup_icao("mmmx")
        assert mapped is not None
        station, lat, lon = mapped
        assert station.icao == "MMMX"
        assert station.id == "76679399999"
        assert lat == 19.436
        assert lon == -99.072

    def test_chicago_ohare(self) -> None:
        mapped = lookup_icao("KORD")
        assert mapped is not None
        station, lat, lon = mapped
        assert station.icao == "KORD"
        assert station.id == "72530094846"
        assert lat == 41.9742
        assert lon == -87.9073

    def test_los_angeles(self) -> None:
        mapped = lookup_icao("klax")
        assert mapped is not None
        station, _, _ = mapped
        assert station.icao == "KLAX"
        assert station.id == "72295023174"

    def test_unknown_returns_none(self) -> None:
        assert lookup_icao("ZZZZ") is None

    def test_known_icaos_nonempty(self) -> None:
        assert "EGLC" in known_icaos()
        assert "RJTT" in known_icaos()
        assert "EPWA" in known_icaos()
        assert "LIMC" in known_icaos()
        assert "KATL" in known_icaos()
        assert "MMMX" in known_icaos()
        assert "KORD" in known_icaos()
        assert "KLAX" in known_icaos()
        assert "KSFO" in known_icaos()