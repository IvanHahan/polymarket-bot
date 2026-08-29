"""Unit tests for settlement metadata parsing."""

from __future__ import annotations

import json
from pathlib import Path

from weather_forecast.fetcher.settlement import (
    city_key_from_name,
    extract_settlement,
    parse_city_from_title,
    parse_resolution_source,
    parse_station_name,
)

_FIXTURES = Path(__file__).resolve().parents[2] / "fixtures" / "gamma"


class TestParseResolutionSource:
    def test_extracts_icao_from_wunderground_url(self) -> None:
        url = "https://www.wunderground.com/history/daily/gb/london/EGLC"
        assert parse_resolution_source(url) == "EGLC"

    def test_extracts_icao_from_weather_gov_site_query(self) -> None:
        url = "https://www.weather.gov/wrh/timeseries?site=eglc"
        assert parse_resolution_source(url) == "EGLC"

    def test_extracts_icao_from_weather_gov_uppercase(self) -> None:
        url = "https://www.weather.gov/wrh/timeseries?site=LFPB"
        assert parse_resolution_source(url) == "LFPB"

    def test_returns_none_for_empty(self) -> None:
        assert parse_resolution_source("") is None

    def test_returns_none_for_malformed(self) -> None:
        assert parse_resolution_source("https://example.com/no-code") is None


class TestParseStationName:
    def test_extracts_station_from_description(self) -> None:
        desc = (
            "This market will resolve to the temperature range that contains "
            "the highest temperature recorded at the London City Airport Station "
            "in degrees Celsius on 9 Jul '26."
        )
        assert parse_station_name(desc) == "London City Airport"

    def test_extracts_station_with_noaa_phrase(self) -> None:
        desc = (
            "highest temperature recorded by NOAA at the London City Airport "
            "Station in degrees Celsius on 26 Aug '26."
        )
        assert parse_station_name(desc) == "London City Airport"

    def test_returns_none_when_missing(self) -> None:
        assert parse_station_name("no station here") is None


class TestParseCityFromTitle:
    def test_highest_temperature_title(self) -> None:
        assert (
            parse_city_from_title("Highest temperature in London on July 9?")
            == "London"
        )

    def test_new_york_title(self) -> None:
        assert (
            parse_city_from_title("Highest temperature in New York on July 9?")
            == "New York"
        )

    def test_nyc_title_normalised(self) -> None:
        assert (
            parse_city_from_title("Highest temperature in NYC on July 9?") == "New York"
        )


class TestExtractSettlement:
    def test_london_fixture(self) -> None:
        raw = json.loads((_FIXTURES / "london_high_temp.json").read_text())
        info = extract_settlement(raw)
        assert info is not None
        assert info.icao == "EGLC"
        assert info.station_name == "London City Airport"
        assert "EGLC" in info.resolution_source

    def test_weather_gov_resolution_source(self) -> None:
        raw = {
            "description": (
                "This market will resolve to the temperature range that contains "
                "the highest temperature recorded by NOAA at the London City "
                "Airport Station in degrees Celsius on 26 Aug '26.\n\n"
                "available here: https://www.weather.gov/wrh/timeseries?site=eglc"
            ),
            "resolutionSource": "https://www.weather.gov/wrh/timeseries?site=eglc",
        }
        info = extract_settlement(raw)
        assert info is not None
        assert info.icao == "EGLC"
        assert info.station_name == "London City Airport"

    def test_missing_resolution_source(self) -> None:
        assert extract_settlement({"description": "at the X Station in degrees"}) is None

    def test_market_level_fallback(self) -> None:
        raw = {
            "description": "",
            "markets": [
                {
                    "description": (
                        "recorded at the Tokyo Haneda Airport Station in degrees Celsius"
                    ),
                    "resolutionSource": (
                        "https://www.wunderground.com/history/daily/jp/tokyo/RJTT"
                    ),
                }
            ],
        }
        info = extract_settlement(raw)
        assert info is not None
        assert info.icao == "RJTT"


class TestCityKeyFromName:
    def test_simple(self) -> None:
        assert city_key_from_name("London") == "london"

    def test_spaces(self) -> None:
        assert city_key_from_name("New York") == "new_york"

    def test_nyc_alias(self) -> None:
        assert city_key_from_name("NYC") == "new_york"
        assert city_key_from_name("Nyc") == "new_york"

    def test_accents_folded(self) -> None:
        assert city_key_from_name("São Paulo") == "sao_paulo"
        assert city_key_from_name("Sao Paulo") == "sao_paulo"
