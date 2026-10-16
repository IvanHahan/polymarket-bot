"""Unit tests for the ICAO → NOAA station registry."""

from __future__ import annotations

import pytest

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

    def test_denver_buckley(self) -> None:
        """Regression: wrong WBAN 93067 returned zero NOAA rows; ISD uses 23036."""
        mapped = lookup_icao("KBKF")
        assert mapped is not None
        station, lat, lon = mapped
        assert station.icao == "KBKF"
        assert station.id == "72469523036"
        assert lat == 39.717
        assert lon == -104.750

    def test_austin_bergstrom(self) -> None:
        """Regression: 13958 is Mueller (KATT); Bergstrom Intl is WBAN 13904."""
        mapped = lookup_icao("KAUS")
        assert mapped is not None
        station, lat, lon = mapped
        assert station.icao == "KAUS"
        assert station.id == "72254013904"
        assert lat == 30.183
        assert lon == -97.680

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
        assert "KBKF" in known_icaos()
        assert "KAUS" in known_icaos()
        assert "VHHH" in known_icaos()
        assert "LLBG" in known_icaos()
        assert "ZBAA" in known_icaos()

    def test_hong_kong_vhhh(self) -> None:
        mapped = lookup_icao("VHHH")
        assert mapped is not None
        station, lat, lon = mapped
        assert station.icao == "VHHH"
        assert station.id == "45007099999"
        assert lat == 22.3089
        assert lon == 113.9144

    def test_miami_and_taipei_songshan(self) -> None:
        miami = lookup_icao("KMIA")
        assert miami is not None
        assert miami[0].id == "72202012839"
        taipei = lookup_icao("RCSS")
        assert taipei is not None
        assert taipei[0].icao == "RCSS"
        assert "ZGGG" in known_icaos()
        assert "NZWN" in known_icaos()

    @pytest.mark.parametrize(
        ("icao", "station_id"),
        [
            ("ZSQD", "54857099999"),
            ("RKPK", "47153099999"),
            ("OPKC", "41780099999"),
            ("UUWW", "27518599999"),
            ("NZWN", "93436000488"),
            ("RCSS", "46696099999"),
        ],
    )
    def test_oct_2026_expansion_seeds(self, icao: str, station_id: str) -> None:
        mapped = lookup_icao(icao)
        assert mapped is not None
        assert mapped[0].id == station_id
