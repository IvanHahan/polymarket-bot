"""CRUD operations for the ``cities`` discovery table (sync)."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, Field

from weather_forecast.city_registry import CityRecord, StationRecord
from weather_forecast.db.connection import get_connection
from weather_forecast.db.queries import _execute

if TYPE_CHECKING:
    import psycopg


class CityRow(BaseModel):
    """Persisted city record from the ``cities`` table."""

    city_key: str = Field(min_length=1)
    display_name: str = Field(min_length=1)
    lat: float
    lon: float
    station_icao: str = Field(min_length=1)
    station_name: str = Field(min_length=1)
    station_id: str = Field(min_length=1)
    resolution_source: str = Field(min_length=1)
    liquidity_usd: float = Field(ge=0.0, default=0.0)
    active: bool = True


def _row_to_city_record(row: dict[str, Any]) -> CityRecord:
    return CityRecord(
        name=row["display_name"],
        lat=float(row["lat"]),
        lon=float(row["lon"]),
        station=StationRecord(
            icao=row["station_icao"],
            name=row["station_name"],
            id=row["station_id"],
        ),
        active=bool(row["active"]),
    )


def count_cities(
    conn: sqlite3.Connection | psycopg.Connection[Any] | None = None,
) -> int:
    """Return the number of rows in ``cities``."""
    own_conn = conn is None
    if own_conn:
        conn = get_connection()
    assert conn is not None
    try:
        cursor = _execute(conn, "SELECT COUNT(*) AS n FROM cities")
        row = cursor.fetchone()
        if row is None:
            return 0
        return int(row["n"] if isinstance(row, dict) else row[0])
    finally:
        if own_conn:
            conn.close()


def list_active_cities(
    conn: sqlite3.Connection | psycopg.Connection[Any] | None = None,
) -> dict[str, CityRecord]:
    """Return active cities keyed by ``city_key``."""
    own_conn = conn is None
    if own_conn:
        conn = get_connection()
    assert conn is not None
    try:
        cursor = _execute(
            conn,
            """
            SELECT city_key, display_name, lat, lon,
                   station_icao, station_name, station_id,
                   resolution_source, liquidity_usd, active
            FROM cities
            WHERE active = 1
            ORDER BY liquidity_usd DESC, city_key ASC
            """,
        )
        rows = cursor.fetchall()
        result: dict[str, CityRecord] = {}
        for raw in rows:
            row = dict(raw) if not isinstance(raw, dict) else raw
            result[row["city_key"]] = _row_to_city_record(row)
        return result
    finally:
        if own_conn:
            conn.close()


def replace_active_set(
    cities: list[CityRow],
    conn: sqlite3.Connection | psycopg.Connection[Any] | None = None,
) -> None:
    """Replace the entire ``cities`` table with *cities*."""
    own_conn = conn is None
    if own_conn:
        conn = get_connection()
    assert conn is not None
    now = datetime.now(tz=UTC).replace(tzinfo=None).isoformat(sep=" ", timespec="seconds")
    try:
        _execute(conn, "DELETE FROM cities")
        for city in cities:
            _execute(
                conn,
                """
                INSERT INTO cities (
                    city_key, display_name, lat, lon,
                    station_icao, station_name, station_id,
                    resolution_source, liquidity_usd, discovered_at, active
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    city.city_key,
                    city.display_name,
                    city.lat,
                    city.lon,
                    city.station_icao,
                    city.station_name,
                    city.station_id,
                    city.resolution_source,
                    city.liquidity_usd,
                    now,
                    1 if city.active else 0,
                ),
            )
        conn.commit()
    finally:
        if own_conn:
            conn.close()


def upsert_city(
    city: CityRow,
    conn: sqlite3.Connection | psycopg.Connection[Any] | None = None,
) -> None:
    """Insert or replace a single city row."""
    own_conn = conn is None
    if own_conn:
        conn = get_connection()
    assert conn is not None
    now = datetime.now(tz=UTC).replace(tzinfo=None).isoformat(sep=" ", timespec="seconds")
    try:
        _execute(
            conn,
            """
            INSERT INTO cities (
                city_key, display_name, lat, lon,
                station_icao, station_name, station_id,
                resolution_source, liquidity_usd, discovered_at, active
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(city_key) DO UPDATE SET
                display_name = excluded.display_name,
                lat = excluded.lat,
                lon = excluded.lon,
                station_icao = excluded.station_icao,
                station_name = excluded.station_name,
                station_id = excluded.station_id,
                resolution_source = excluded.resolution_source,
                liquidity_usd = excluded.liquidity_usd,
                discovered_at = excluded.discovered_at,
                active = excluded.active
            """,
            (
                city.city_key,
                city.display_name,
                city.lat,
                city.lon,
                city.station_icao,
                city.station_name,
                city.station_id,
                city.resolution_source,
                city.liquidity_usd,
                now,
                1 if city.active else 0,
            ),
        )
        conn.commit()
    finally:
        if own_conn:
            conn.close()


__all__ = [
    "CityRow",
    "count_cities",
    "list_active_cities",
    "replace_active_set",
    "upsert_city",
]
