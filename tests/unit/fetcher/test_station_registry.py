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

    def test_unknown_returns_none(self) -> None:
        assert lookup_icao("ZZZZ") is None

    def test_known_icaos_nonempty(self) -> None:
        assert "EGLC" in known_icaos()
        assert "RJTT" in known_icaos()
