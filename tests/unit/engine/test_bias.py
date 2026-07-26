"""Unit tests for bias correction engine."""

from __future__ import annotations

import os

os.environ["_WEATHER_BOT_SKIP_IMPORT_VALIDATION"] = "1"

import sqlite3
from datetime import UTC, date, datetime, timedelta

import pytest

from weather_forecast.db.connection import get_connection
from weather_forecast.engine.bias import (
    BiasFactor,
    _computed_at_from_row,
    apply_bias,
    compute_bias,
    compute_bias_for_ensemble,
    delete_bias_factor,
    load_bias_factor,
    load_bias_factors_for_city,
    recalculate_bias_for_city,
    store_bias_factor,
)
from weather_forecast.models.forecast import Forecast, StationData
from weather_forecast.models.market import TempMetric

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def conn() -> sqlite3.Connection:
    """Yield a fresh in-memory database connection."""
    connection = get_connection(":memory:")
    yield connection
    connection.close()


@pytest.fixture(autouse=True)
def patch_get_connection(monkeypatch: pytest.MonkeyPatch, conn: sqlite3.Connection) -> None:
    """Monkey-patch get_connection so all DB operations use *conn*."""
    monkeypatch.setattr(
        "weather_forecast.engine.bias.get_connection",
        lambda _db=None: conn,
    )


@pytest.fixture
def sample_station_data():
    """Return 35 days of station data for bias computation."""
    base = date(2026, 1, 1)
    dates = [base + timedelta(days=i) for i in range(35)]
    # Actual temps: 20.0 + small noise
    temps = [20.0 + (i % 5) * 0.1 for i in range(35)]
    return StationData(
        station_id="TEST123",
        station_name="Test Station",
        dates=dates,
        temperatures=temps,
        source_url="https://example.com/noaa",
    )


@pytest.fixture
def sample_forecast():
    """Return a forecast that is 1.5°C colder than station data."""
    dates = [(date(2026, 1, 1) + timedelta(days=i)).isoformat() for i in range(35)]
    # Forecast temps: 1.5°C below actual → bias should be +1.5
    temps = [18.5 + (i % 5) * 0.1 for i in range(35)]
    return Forecast(
        city="Test City",
        lat=51.5,
        lon=-0.1,
        model_name="ecmwf",
        temperatures=temps,
        dates=dates,
    )


@pytest.fixture
def short_station_data():
    """Return only 10 days of station data (below MIN_OVERLAP_DAYS)."""
    base = date(2026, 1, 1)
    dates = [base + timedelta(days=i) for i in range(10)]
    temps = [20.0 + i * 0.1 for i in range(10)]
    return StationData(
        station_id="TEST123",
        station_name="Test Station",
        dates=dates,
        temperatures=temps,
        source_url="https://example.com/noaa",
    )


@pytest.fixture
def short_forecast():
    """Return a 10-day forecast."""
    dates = [(date(2026, 1, 1) + timedelta(days=i)).isoformat() for i in range(10)]
    temps = [18.5 + i * 0.1 for i in range(10)]
    return Forecast(
        city="Test City",
        lat=51.5,
        lon=-0.1,
        model_name="ecmwf",
        temperatures=temps,
        dates=dates,
    )


# ---------------------------------------------------------------------------
# compute_bias
# ---------------------------------------------------------------------------


class TestComputeBias:
    """Tests for compute_bias."""

    def test_known_bias(self, sample_station_data, sample_forecast):
        """Bias matches hand-calculated value."""
        factor = compute_bias(sample_station_data, sample_forecast)

        # Actual - forecast = (20.0 + noise) - (18.5 + noise) = 1.5
        assert factor.bias == pytest.approx(1.5, abs=0.001)
        assert factor.sample_size == 35
        assert factor.city == "Test City"
        assert factor.model_name == "ecmwf"
        assert factor.std == pytest.approx(0.0, abs=0.001)

    def test_insufficient_data_fallback_to_zero(self, short_station_data, short_forecast):
        """When overlap < MIN_OVERLAP_DAYS, bias falls back to 0.0."""
        factor = compute_bias(short_station_data, short_forecast)

        assert factor.bias == 0.0
        assert factor.sample_size == 10
        assert factor.std == 1.0  # DEFAULT_FALLBACK_STD

    def test_no_overlap_raises(self, sample_station_data):
        """No overlapping dates raises ValueError."""
        forecast = Forecast(
            city="Test City",
            lat=51.5,
            lon=-0.1,
            model_name="ecmwf",
            temperatures=[20.0],
            dates=["2025-12-01"],  # No overlap with station data
        )

        with pytest.raises(ValueError, match="no overlapping dates"):
            compute_bias(sample_station_data, forecast)

    def test_empty_station_raises(self):
        """Empty station data raises ValueError."""
        station = StationData(
            station_id="TEST",
            station_name="Empty",
            dates=[],
            temperatures=[],
            source_url="https://example.com",
        )
        forecast = Forecast(
            city="Test City",
            lat=51.5,
            lon=-0.1,
            model_name="ecmwf",
            temperatures=[20.0],
            dates=["2026-01-01"],
        )

        with pytest.raises(ValueError, match="no dates"):
            compute_bias(station, forecast)

    def test_with_some_missing_station_data(self):
        """Missing station temperatures are skipped."""
        base = date(2026, 1, 1)
        dates = [base + timedelta(days=i) for i in range(35)]
        temps = [20.0] * 35
        temps[5] = None  # Missing day
        temps[10] = None  # Missing day
        station = StationData(
            station_id="TEST",
            station_name="Test",
            dates=dates,
            temperatures=temps,
            source_url="https://example.com",
        )

        forecast_dates = [(base + timedelta(days=i)).isoformat() for i in range(35)]
        forecast_temps = [18.5] * 35
        forecast = Forecast(
            city="Test City",
            lat=51.5,
            lon=-0.1,
            model_name="ecmwf",
            temperatures=forecast_temps,
            dates=forecast_dates,
        )

        factor = compute_bias(station, forecast)

        # 2 missing days, so 33 overlap days
        assert factor.sample_size == 33
        assert factor.bias == pytest.approx(1.5, abs=0.001)


# ---------------------------------------------------------------------------
# apply_bias
# ---------------------------------------------------------------------------


class TestApplyBias:
    """Tests for apply_bias."""

    def test_corrected_within_tolerance(self, sample_forecast):
        """Bias-corrected temperatures match expected within 0.1°C."""
        factor = BiasFactor(
            city="Test City",
            model_name="ecmwf",
            bias=1.5,
            sample_size=35,
            std=0.5,
            computed_at=datetime.now(UTC),
        )

        corrected = apply_bias(sample_forecast, factor)

        for original, new in zip(
            sample_forecast.temperatures, corrected.temperatures, strict=False
        ):
            assert new == pytest.approx(original + 1.5, abs=0.001)

    def test_city_mismatch_raises(self, sample_forecast):
        """Mismatched city raises ValueError."""
        factor = BiasFactor(
            city="Wrong City",
            model_name="ecmwf",
            bias=1.5,
            sample_size=35,
            std=0.5,
            computed_at=datetime.now(UTC),
        )

        with pytest.raises(ValueError, match="city mismatch"):
            apply_bias(sample_forecast, factor)

    def test_model_mismatch_raises(self, sample_forecast):
        """Mismatched model raises ValueError."""
        factor = BiasFactor(
            city="Test City",
            model_name="gfs",
            bias=1.5,
            sample_size=35,
            std=0.5,
            computed_at=datetime.now(UTC),
        )

        with pytest.raises(ValueError, match="model mismatch"):
            apply_bias(sample_forecast, factor)


# ---------------------------------------------------------------------------
# compute_bias_for_ensemble
# ---------------------------------------------------------------------------


class TestComputeBiasForEnsemble:
    """Tests for compute_bias_for_ensemble."""

    def test_multiple_models(self):
        """Computes bias for each model in the ensemble."""
        dates = [(date(2026, 1, 1) + timedelta(days=i)).isoformat() for i in range(35)]
        # Constant station temps so bias is deterministic
        station = StationData(
            station_id="TEST",
            station_name="Test",
            dates=[date(2026, 1, 1) + timedelta(days=i) for i in range(35)],
            temperatures=[20.0] * 35,
            source_url="https://example.com",
        )
        forecast1 = Forecast(
            city="Test City",
            lat=51.5,
            lon=-0.1,
            model_name="ecmwf",
            temperatures=[18.5] * 35,
            dates=dates,
        )
        forecast2 = Forecast(
            city="Test City",
            lat=51.5,
            lon=-0.1,
            model_name="gfs",
            temperatures=[19.0] * 35,
            dates=dates,
        )

        factors = compute_bias_for_ensemble(station, [forecast1, forecast2])

        assert len(factors) == 2
        ecmwf = next(f for f in factors if f.model_name == "ecmwf")
        gfs = next(f for f in factors if f.model_name == "gfs")
        assert ecmwf.bias == pytest.approx(1.5, abs=0.001)
        assert gfs.bias == pytest.approx(1.0, abs=0.001)

    def test_skips_models_with_no_overlap(self, sample_station_data):
        """Models with no overlapping data are skipped gracefully."""
        dates = [(date(2026, 1, 1) + timedelta(days=i)).isoformat() for i in range(35)]
        forecast_good = Forecast(
            city="Test City",
            lat=51.5,
            lon=-0.1,
            model_name="ecmwf",
            temperatures=[18.5] * 35,
            dates=dates,
        )
        forecast_bad = Forecast(
            city="Test City",
            lat=51.5,
            lon=-0.1,
            model_name="gfs",
            temperatures=[19.0],
            dates=["2025-12-01"],  # No overlap
        )

        factors = compute_bias_for_ensemble(sample_station_data, [forecast_good, forecast_bad])

        assert len(factors) == 1
        assert factors[0].model_name == "ecmwf"


# ---------------------------------------------------------------------------
# Database persistence
# ---------------------------------------------------------------------------


class TestComputedAtFromRow:
    """Postgres returns datetime; SQLite returns ISO strings."""

    def test_accepts_datetime(self) -> None:
        value = datetime(2026, 7, 25, 6, 44, 11, tzinfo=UTC)
        assert _computed_at_from_row(value) is value

    def test_naive_datetime_gets_utc(self) -> None:
        value = datetime(2026, 7, 25, 6, 44, 11)
        assert _computed_at_from_row(value) == datetime(2026, 7, 25, 6, 44, 11, tzinfo=UTC)

    def test_accepts_isoformat_string(self) -> None:
        value = "2026-07-25T06:44:11+00:00"
        assert _computed_at_from_row(value) == datetime(2026, 7, 25, 6, 44, 11, tzinfo=UTC)

    def test_rejects_other_types(self) -> None:
        with pytest.raises(TypeError, match="computed_at"):
            _computed_at_from_row(12345)


class TestBiasDatabase:
    """Tests for bias factor database operations."""

    def test_load_for_city_accepts_postgres_datetime(self, monkeypatch) -> None:
        """Regression: psycopg returns datetime for TIMESTAMP columns."""
        monkeypatch.setenv("_WEATHER_BOT_SKIP_IMPORT_VALIDATION", "1")
        computed = datetime(2026, 7, 25, 6, 44, 11, tzinfo=UTC)

        class _Cursor:
            def fetchall(self):
                return [
                    {
                        "city": "Tokyo",
                        "model_name": "best_match",
                        "metric": "low",
                        "bias": 1.15,
                        "sample_size": 61,
                        "std": 0.93,
                        "computed_at": computed,
                    }
                ]

        class _Conn:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        monkeypatch.setattr(
            "weather_forecast.engine.bias.get_connection",
            lambda _db=None: _Conn(),
        )
        monkeypatch.setattr(
            "weather_forecast.engine.bias._execute",
            lambda *_args, **_kwargs: _Cursor(),
        )

        loaded = load_bias_factors_for_city("Tokyo", metric=TempMetric.LOW)
        assert "best_match" in loaded
        assert loaded["best_match"].computed_at == computed
        assert loaded["best_match"].bias == pytest.approx(1.15)

    def test_store_and_load(self, conn, monkeypatch):
        """Stored bias factor can be loaded back correctly."""
        monkeypatch.setenv("_WEATHER_BOT_SKIP_IMPORT_VALIDATION", "1")

        factor = BiasFactor(
            city="London",
            model_name="ecmwf",
            bias=1.23,
            sample_size=40,
            std=0.45,
            computed_at=datetime(2026, 5, 24, 12, 0, 0, tzinfo=UTC),
        )

        store_bias_factor(factor)
        loaded = load_bias_factor("London", "ecmwf")

        assert loaded is not None
        assert loaded.bias == pytest.approx(1.23, abs=0.001)
        assert loaded.sample_size == 40
        assert loaded.std == pytest.approx(0.45, abs=0.001)
        assert loaded.city == "London"
        assert loaded.model_name == "ecmwf"

    def test_load_nonexistent_returns_none(self, conn, monkeypatch):
        """Loading a non-existent bias factor returns None."""
        monkeypatch.setenv("_WEATHER_BOT_SKIP_IMPORT_VALIDATION", "1")

        result = load_bias_factor("Unknown", "ecmwf")

        assert result is None

    def test_upsert_overwrites(self, conn, monkeypatch):
        """Storing a second bias factor for the same city/model overwrites."""
        monkeypatch.setenv("_WEATHER_BOT_SKIP_IMPORT_VALIDATION", "1")

        factor1 = BiasFactor(
            city="London",
            model_name="ecmwf",
            bias=1.0,
            sample_size=30,
            std=0.5,
            computed_at=datetime(2026, 5, 1, 12, 0, 0, tzinfo=UTC),
        )
        factor2 = BiasFactor(
            city="London",
            model_name="ecmwf",
            bias=1.5,
            sample_size=35,
            std=0.4,
            computed_at=datetime(2026, 5, 24, 12, 0, 0, tzinfo=UTC),
        )

        store_bias_factor(factor1)
        store_bias_factor(factor2)
        loaded = load_bias_factor("London", "ecmwf")

        assert loaded is not None
        assert loaded.bias == pytest.approx(1.5, abs=0.001)
        assert loaded.sample_size == 35

    def test_load_all_for_city(self, conn, monkeypatch):
        """load_bias_factors_for_city returns latest factor per model."""
        monkeypatch.setenv("_WEATHER_BOT_SKIP_IMPORT_VALIDATION", "1")

        store_bias_factor(
            BiasFactor(
                city="London",
                model_name="ecmwf",
                bias=1.0,
                sample_size=30,
                std=0.5,
                computed_at=datetime(2026, 5, 1, tzinfo=UTC),
            )
        )
        store_bias_factor(
            BiasFactor(
                city="London",
                model_name="gfs",
                bias=2.0,
                sample_size=30,
                std=0.5,
                computed_at=datetime(2026, 5, 1, tzinfo=UTC),
            )
        )
        store_bias_factor(
            BiasFactor(
                city="London",
                model_name="ecmwf",
                bias=1.2,
                sample_size=35,
                std=0.4,
                computed_at=datetime(2026, 5, 24, tzinfo=UTC),
            )
        )

        factors = load_bias_factors_for_city("London")

        assert len(factors) == 2
        assert factors["ecmwf"].bias == pytest.approx(1.2, abs=0.001)
        assert factors["gfs"].bias == pytest.approx(2.0, abs=0.001)

    def test_delete(self, conn, monkeypatch):
        """Deleting a bias factor removes it from the database."""
        monkeypatch.setenv("_WEATHER_BOT_SKIP_IMPORT_VALIDATION", "1")

        factor = BiasFactor(
            city="London",
            model_name="ecmwf",
            bias=1.0,
            sample_size=30,
            std=0.5,
            computed_at=datetime(2026, 5, 1, tzinfo=UTC),
        )
        store_bias_factor(factor)
        assert load_bias_factor("London", "ecmwf") is not None

        delete_bias_factor("London", "ecmwf")
        assert load_bias_factor("London", "ecmwf") is None

    def test_count_bias_factors(self, conn, monkeypatch):
        """count_bias_factors returns the number of stored rows."""
        from weather_forecast.engine.bias import count_bias_factors
        from weather_forecast.models.market import TempMetric

        monkeypatch.setenv("_WEATHER_BOT_SKIP_IMPORT_VALIDATION", "1")
        assert count_bias_factors() == 0
        store_bias_factor(
            BiasFactor(
                city="London",
                model_name="ecmwf",
                bias=1.0,
                sample_size=40,
                std=0.5,
                computed_at=datetime(2026, 5, 1, tzinfo=UTC),
                metric=TempMetric.HIGH,
            )
        )
        store_bias_factor(
            BiasFactor(
                city="London",
                model_name="ecmwf",
                bias=-0.5,
                sample_size=40,
                std=0.8,
                computed_at=datetime(2026, 5, 1, tzinfo=UTC),
                metric=TempMetric.LOW,
            )
        )
        assert count_bias_factors() == 2

    def test_high_and_low_bias_are_independent(self, conn, monkeypatch):
        """HIGH and LOW bias rows share city+model but do not overwrite each other."""
        from weather_forecast.models.market import TempMetric

        monkeypatch.setenv("_WEATHER_BOT_SKIP_IMPORT_VALIDATION", "1")

        store_bias_factor(
            BiasFactor(
                city="London",
                model_name="ecmwf",
                bias=1.0,
                sample_size=40,
                std=0.5,
                computed_at=datetime(2026, 5, 1, tzinfo=UTC),
                metric=TempMetric.HIGH,
            )
        )
        store_bias_factor(
            BiasFactor(
                city="London",
                model_name="ecmwf",
                bias=-0.5,
                sample_size=40,
                std=0.8,
                computed_at=datetime(2026, 5, 1, tzinfo=UTC),
                metric=TempMetric.LOW,
            )
        )

        high = load_bias_factor("London", "ecmwf", TempMetric.HIGH)
        low = load_bias_factor("London", "ecmwf", TempMetric.LOW)
        assert high is not None and high.bias == pytest.approx(1.0)
        assert low is not None and low.bias == pytest.approx(-0.5)
        assert load_bias_factors_for_city("London", TempMetric.HIGH)["ecmwf"].bias == pytest.approx(
            1.0
        )
        assert load_bias_factors_for_city("London", TempMetric.LOW)["ecmwf"].bias == pytest.approx(
            -0.5
        )

    def test_recalculate_bias_for_city(self, conn, monkeypatch):
        """recalculate_bias_for_city computes and stores all factors."""
        monkeypatch.setenv("_WEATHER_BOT_SKIP_IMPORT_VALIDATION", "1")

        base = date(2026, 1, 1)
        station = StationData(
            station_id="TEST",
            station_name="Test",
            dates=[base + timedelta(days=i) for i in range(35)],
            temperatures=[20.0] * 35,
            source_url="https://example.com",
        )
        dates = [(base + timedelta(days=i)).isoformat() for i in range(35)]
        forecasts = [
            Forecast(
                city="Test City",
                lat=51.5,
                lon=-0.1,
                model_name="ecmwf",
                temperatures=[18.5] * 35,
                dates=dates,
            ),
            Forecast(
                city="Test City",
                lat=51.5,
                lon=-0.1,
                model_name="gfs",
                temperatures=[19.5] * 35,
                dates=dates,
            ),
        ]

        factors = recalculate_bias_for_city("Test City", station, forecasts)

        assert len(factors) == 2
        assert load_bias_factor("Test City", "ecmwf") is not None
        assert load_bias_factor("Test City", "gfs") is not None
