"""Integration tests for bias correction engine.

Tests the full bias computation pipeline: from raw station data and model
forecasts through to database persistence and retrieval.
"""

from __future__ import annotations

import os

os.environ["_WEATHER_BOT_SKIP_IMPORT_VALIDATION"] = "1"

import sqlite3
from datetime import UTC, date, datetime, timedelta

import pytest

from weather_forecast.db.connection import get_connection
from weather_forecast.engine.bias import (
    BiasFactor,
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


@pytest.fixture
def db_conn() -> sqlite3.Connection:
    """Provide a shared in-memory database for integration tests."""
    connection = get_connection(":memory:")
    yield connection
    connection.close()


@pytest.fixture(autouse=True)
def patch_bias_get_connection(
    monkeypatch: pytest.MonkeyPatch, db_conn: sqlite3.Connection
) -> None:
    """Redirect all bias module DB calls to the shared connection."""
    monkeypatch.setattr(
        "weather_forecast.engine.bias.get_connection",
        lambda _db=None: db_conn,
    )


# ---------------------------------------------------------------------------
# End-to-end bias pipeline
# ---------------------------------------------------------------------------


@pytest.mark.integration
def test_full_bias_pipeline(db_conn: sqlite3.Connection) -> None:
    """Compute bias, store it, load it, and apply it in a single flow."""
    # Build 35 days of station data with a known pattern
    base = date(2026, 1, 1)
    station_dates = [base + timedelta(days=i) for i in range(35)]
    station_temps = [20.0 + (i % 3) * 0.1 for i in range(35)]
    station = StationData(
        station_id="INTEGRATION-TEST",
        station_name="Integration Test Station",
        dates=station_dates,
        temperatures=station_temps,
        source_url="https://example.com/noaa",
    )

    # Build a forecast that is consistently 1.5°C below actual
    forecast_dates = [(base + timedelta(days=i)).isoformat() for i in range(35)]
    forecast_temps = [18.5 + (i % 3) * 0.1 for i in range(35)]
    forecast = Forecast(
        city="Integration City",
        lat=51.5,
        lon=-0.1,
        model_name="ecmwf",
        temperatures=forecast_temps,
        dates=forecast_dates,
    )

    # Step 1: Compute bias
    factor = compute_bias(station, forecast)
    assert factor.bias == pytest.approx(1.5, abs=0.01)
    assert factor.sample_size == 35
    assert factor.city == "Integration City"
    assert factor.model_name == "ecmwf"

    # Step 2: Store in DB
    store_bias_factor(factor)

    # Step 3: Load back and verify
    loaded = load_bias_factor("Integration City", "ecmwf")
    assert loaded is not None
    assert loaded.bias == pytest.approx(1.5, abs=0.001)
    assert loaded.sample_size == 35

    # Step 4: Apply bias to a fresh forecast
    new_forecast = Forecast(
        city="Integration City",
        lat=51.5,
        lon=-0.1,
        model_name="ecmwf",
        temperatures=[22.0, 23.0, 24.0],
        dates=["2026-06-01", "2026-06-02", "2026-06-03"],
    )
    corrected = apply_bias(new_forecast, loaded)
    assert corrected.temperatures == pytest.approx([23.5, 24.5, 25.5], abs=0.001)

    # Verify DB row exists directly
    row = db_conn.execute(
        "SELECT bias, sample_size, std FROM bias_factors "
        "WHERE city = ? AND model_name = ?",
        ("Integration City", "ecmwf"),
    ).fetchone()
    assert row is not None
    assert row["bias"] == pytest.approx(1.5, abs=0.001)


@pytest.mark.integration
def test_bias_ensemble_pipeline(db_conn: sqlite3.Connection) -> None:
    """Compute and store bias for multiple models, then load all for a city."""
    base = date(2026, 2, 1)
    station = StationData(
        station_id="ENSEMBLE-TEST",
        station_name="Ensemble Test",
        dates=[base + timedelta(days=i) for i in range(35)],
        temperatures=[21.0] * 35,
        source_url="https://example.com",
    )

    forecast_dates = [(base + timedelta(days=i)).isoformat() for i in range(35)]
    forecasts = [
        Forecast(
            city="Ensemble City",
            lat=40.7,
            lon=-74.0,
            model_name="ecmwf",
            temperatures=[19.5] * 35,
            dates=forecast_dates,
        ),
        Forecast(
            city="Ensemble City",
            lat=40.7,
            lon=-74.0,
            model_name="gfs",
            temperatures=[20.0] * 35,
            dates=forecast_dates,
        ),
    ]

    factors = compute_bias_for_ensemble(station, forecasts)
    assert len(factors) == 2

    # Store both
    for f in factors:
        store_bias_factor(f)

    # Load all for the city
    loaded = load_bias_factors_for_city("Ensemble City")
    assert len(loaded) == 2
    assert "ecmwf" in loaded
    assert "gfs" in loaded
    assert loaded["ecmwf"].bias == pytest.approx(1.5, abs=0.001)
    assert loaded["gfs"].bias == pytest.approx(1.0, abs=0.001)


@pytest.mark.integration
def test_bias_upsert_behavior(db_conn: sqlite3.Connection) -> None:
    """Storing the same city/model pair twice should overwrite the first."""
    now = datetime.now(UTC)

    factor1 = BiasFactor(
        city="Upsert City",
        model_name="ecmwf",
        bias=0.5,
        sample_size=30,
        std=0.3,
        computed_at=now - timedelta(days=1),
    )
    factor2 = BiasFactor(
        city="Upsert City",
        model_name="ecmwf",
        bias=1.2,
        sample_size=35,
        std=0.4,
        computed_at=now,
    )

    store_bias_factor(factor1)
    store_bias_factor(factor2)

    loaded = load_bias_factor("Upsert City", "ecmwf")
    assert loaded is not None
    assert loaded.bias == pytest.approx(1.2, abs=0.001)
    assert loaded.sample_size == 35

    # Only one row in the table
    count = db_conn.execute(
        "SELECT COUNT(*) FROM bias_factors WHERE city = ? AND model_name = ?",
        ("Upsert City", "ecmwf"),
    ).fetchone()[0]
    assert count == 1


@pytest.mark.integration
def test_recalculate_bias_for_city_integration(db_conn: sqlite3.Connection) -> None:
    """recalculate_bias_for_city handles the full compute-store cycle."""
    base = date(2026, 3, 1)
    station = StationData(
        station_id="RECALC-TEST",
        station_name="Recalc Test",
        dates=[base + timedelta(days=i) for i in range(35)],
        temperatures=[25.0] * 35,
        source_url="https://example.com",
    )
    dates = [(base + timedelta(days=i)).isoformat() for i in range(35)]
    forecasts = [
        Forecast(
            city="Recalc City",
            lat=35.0,
            lon=139.0,
            model_name="ecmwf",
            temperatures=[23.0] * 35,
            dates=dates,
        ),
    ]

    factors = recalculate_bias_for_city("Recalc City", station, forecasts)

    assert len(factors) == 1
    assert factors[0].bias == pytest.approx(2.0, abs=0.001)

    # Verify DB has the stored factor
    loaded = load_bias_factor("Recalc City", "ecmwf")
    assert loaded is not None
    assert loaded.bias == pytest.approx(2.0, abs=0.001)


@pytest.mark.integration
def test_delete_bias_factor_integration(db_conn: sqlite3.Connection) -> None:
    """delete_bias_factor removes the row from the database."""
    factor = BiasFactor(
        city="Delete City",
        model_name="gfs",
        bias=0.8,
        sample_size=40,
        std=0.5,
        computed_at=datetime.now(UTC),
    )
    store_bias_factor(factor)
    assert load_bias_factor("Delete City", "gfs") is not None

    delete_bias_factor("Delete City", "gfs")
    assert load_bias_factor("Delete City", "gfs") is None

    count = db_conn.execute(
        "SELECT COUNT(*) FROM bias_factors WHERE city = ? AND model_name = ?",
        ("Delete City", "gfs"),
    ).fetchone()[0]
    assert count == 0


@pytest.mark.integration
def test_insufficient_data_zero_bias_integration(db_conn: sqlite3.Connection) -> None:
    """When overlap < MIN_OVERLAP_DAYS, bias is zero and a warning is logged."""
    base = date(2026, 4, 1)
    station = StationData(
        station_id="SHORT-TEST",
        station_name="Short Test",
        dates=[base + timedelta(days=i) for i in range(10)],
        temperatures=[20.0] * 10,
        source_url="https://example.com",
    )
    forecast = Forecast(
        city="Short City",
        lat=0.0,
        lon=0.0,
        model_name="ecmwf",
        temperatures=[18.5] * 10,
        dates=[(base + timedelta(days=i)).isoformat() for i in range(10)],
    )

    factor = compute_bias(station, forecast)

    assert factor.bias == 0.0
    assert factor.sample_size == 10
    assert factor.std == 1.0  # DEFAULT_FALLBACK_STD

    store_bias_factor(factor)
    loaded = load_bias_factor("Short City", "ecmwf")
    assert loaded is not None
    assert loaded.bias == 0.0
