"""Daily city discovery job.

Discovers tradable cities from Polymarket Gamma weather events,
extracts settlement stations, maps ICAO codes to NOAA ISD ids,
recomputes bias factors, and persists the active city universe to
the ``cities`` table.

Replaces the standalone :class:`BiasRecalculationJob` — bias
recalculation is the final step for each discovered city.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import TYPE_CHECKING

import httpx
from loguru import logger
from pydantic import BaseModel, Field

from weather_forecast.city_registry import CityRegistry
from weather_forecast.db.cities_crud import (
    CityRow,
    count_cities,
    list_active_cities,
    replace_active_set,
)
from weather_forecast.engine.bias import recalculate_bias_for_city
from weather_forecast.events import EventType, get_bus
from weather_forecast.fetcher.gamma import GammaClient
from weather_forecast.fetcher.noaa import NoaaClient
from weather_forecast.fetcher.open_meteo import OpenMeteoClient
from weather_forecast.fetcher.settlement import city_key_from_name
from weather_forecast.fetcher.station_registry import lookup_icao
from weather_forecast.jobs.job import Job, JobContext, JobResult, JobScheduleConfig
from weather_forecast.models.market import TempMetric
from weather_forecast.strategies.weather_strategy import _city_on_denylist

if TYPE_CHECKING:
    from weather_forecast.config import Settings


class SkipReason(StrEnum):
    """Why a city candidate was rejected during discovery."""

    SETTLEMENT_UNAVAILABLE = "settlement_unavailable"
    STATION_UNMAPPED = "station_unmapped"
    STATION_CONFLICT = "station_conflict"
    NO_CITY_NAME = "no_city_name"


class CityDiscoveryJobConfig(BaseModel):
    """Tuning configuration for the daily city discovery job."""

    max_cities: int = Field(default=20, gt=0, le=200)
    min_event_liquidity: float = Field(default=0.0, ge=0.0)
    historical_days: int = Field(default=60, gt=0, le=365)
    gamma_fetch_limit: int = Field(default=200, gt=0, le=500)
    city_denylist: list[str] = Field(default_factory=list)
    schedule: JobScheduleConfig = Field(
        default_factory=lambda: JobScheduleConfig(frequency_hours=1, delay_minutes=0)
    )


@dataclass
class _CityCandidate:
    display_name: str
    city_key: str
    liquidity: float = 0.0
    settlement_icao: str | None = None
    station_name: str | None = None
    resolution_source: str | None = None
    skip_reason: SkipReason | None = None
    sample_condition_id: str | None = None


@dataclass
class _DiscoveryState:
    candidates: dict[str, _CityCandidate] = field(default_factory=dict)
    alerted: set[tuple[str, str]] = field(default_factory=set)


class CityDiscoveryJob(Job):
    """Daily job that discovers cities and recomputes bias factors."""

    def __init__(
        self,
        registry: CityRegistry,
        gamma: GammaClient,
        open_meteo: OpenMeteoClient,
        noaa: NoaaClient,
        config: CityDiscoveryJobConfig | None = None,
    ) -> None:
        job_config = config or CityDiscoveryJobConfig()
        super().__init__(
            job_id="city_discovery",
            name="City Discovery",
            schedule=job_config.schedule.to_schedule(),
        )
        self._registry = registry
        self._gamma = gamma
        self._open_meteo = open_meteo
        self._noaa = noaa
        self._config = job_config
        self._bus = get_bus()

    async def execute(self, context: JobContext) -> JobResult:
        """Discover cities from Gamma, persist registry, recompute bias."""
        del context  # unused
        if count_cities() == 0:
            logger.info("Cities table empty — awaiting bootstrap discovery or scheduled run")

        state = _DiscoveryState()
        try:
            events = await self._gamma.fetch_weather_events_async(
                limit=self._config.gamma_fetch_limit,
                use_cache=False,
            )
        except Exception as exc:  # noqa: BLE001
            logger.error("City discovery: Gamma fetch failed: {}", exc)
            return JobResult(success=False, error=str(exc))

        for event in events:
            if event.liquidity < self._config.min_event_liquidity:
                continue
            city_name = event.city
            if city_name is None:
                for market in event.markets:
                    if market.city:
                        city_name = market.city
                        break
            if city_name is None:
                continue

            city_key = city_key_from_name(city_name)
            sample_id = event.markets[0].condition_id if event.markets else None
            candidate = state.candidates.setdefault(
                city_key,
                _CityCandidate(display_name=city_name, city_key=city_key),
            )
            candidate.liquidity += event.liquidity
            if sample_id and candidate.sample_condition_id is None:
                candidate.sample_condition_id = sample_id

            if event.settlement is None:
                if candidate.settlement_icao is None and candidate.skip_reason is None:
                    candidate.skip_reason = SkipReason.SETTLEMENT_UNAVAILABLE
                continue

            icao = event.settlement.icao
            if candidate.settlement_icao is None:
                candidate.settlement_icao = icao
                candidate.station_name = event.settlement.station_name
                candidate.resolution_source = event.settlement.resolution_source
                candidate.skip_reason = None
            elif candidate.settlement_icao != icao:
                candidate.skip_reason = SkipReason.STATION_CONFLICT
                self._emit_skip(state, city_key, SkipReason.STATION_CONFLICT, sample_id)

        city_rows: list[CityRow] = []
        bias_results: list[dict[str, object]] = []

        ranked = sorted(
            state.candidates.values(),
            key=lambda c: c.liquidity,
            reverse=True,
        )

        for candidate in ranked:
            if self._config.city_denylist and _city_on_denylist(
                candidate.city_key,
                candidate.display_name,
                set(self._config.city_denylist),
            ):
                logger.debug(
                    "City discovery skip: city_key={} reason=city_denylist",
                    candidate.city_key,
                )
                continue
            if candidate.skip_reason == SkipReason.SETTLEMENT_UNAVAILABLE:
                self._emit_skip(
                    state,
                    candidate.city_key,
                    SkipReason.SETTLEMENT_UNAVAILABLE,
                    candidate.sample_condition_id,
                )
                continue
            if candidate.skip_reason == SkipReason.STATION_CONFLICT:
                continue
            if candidate.settlement_icao is None:
                self._emit_skip(
                    state,
                    candidate.city_key,
                    SkipReason.SETTLEMENT_UNAVAILABLE,
                    candidate.sample_condition_id,
                )
                continue

            mapped = lookup_icao(candidate.settlement_icao)
            if mapped is None:
                candidate.skip_reason = SkipReason.STATION_UNMAPPED
                self._emit_skip(
                    state,
                    candidate.city_key,
                    SkipReason.STATION_UNMAPPED,
                    candidate.sample_condition_id,
                )
                continue

            station, lat, lon = mapped
            city_rows.append(
                CityRow(
                    city_key=candidate.city_key,
                    display_name=candidate.display_name,
                    lat=lat,
                    lon=lon,
                    station_icao=station.icao,
                    station_name=station.name,
                    station_id=station.id,
                    resolution_source=candidate.resolution_source or "",
                    liquidity_usd=candidate.liquidity,
                    active=True,
                )
            )

        city_rows = city_rows[: self._config.max_cities]

        if city_rows:
            replace_active_set(city_rows)
            self._registry.replace(list_active_cities())
            logger.info("City discovery: persisted {} active city(ies)", len(city_rows))
        else:
            logger.warning("City discovery: no eligible cities — registry unchanged")

        async with httpx.AsyncClient(timeout=30.0) as http_client:
            for row in city_rows:
                try:
                    start_date, end_date = await self._noaa.resolve_calibration_window(
                        station_id=row.station_id,
                        station_name=row.station_name,
                        historical_days=self._config.historical_days,
                    )
                    factors_total = 0
                    for metric in (TempMetric.HIGH, TempMetric.LOW):
                        station_data = await self._noaa.fetch_station_data_async(
                            station_id=row.station_id,
                            station_name=row.station_name,
                            start=start_date,
                            end=end_date,
                            metric=metric,
                        )
                        archive_ensemble = await self._open_meteo.fetch_historical_ensemble(
                            client=http_client,
                            city=row.display_name,
                            lat=row.lat,
                            lon=row.lon,
                            start_date=start_date,
                            end_date=end_date,
                            metric=metric,
                        )
                        forecasts = list(archive_ensemble.model_forecasts.values())
                        factors = recalculate_bias_for_city(
                            city=row.display_name,
                            station_data=station_data,
                            forecasts=forecasts,
                        )
                        factors_total += len(factors)
                    bias_results.append(
                        {
                            "city": row.display_name,
                            "success": True,
                            "factors_computed": factors_total,
                        }
                    )
                except Exception as exc:  # noqa: BLE001
                    logger.exception("Bias recalculation failed for {}", row.display_name)
                    bias_results.append(
                        {
                            "city": row.display_name,
                            "success": False,
                            "error": str(exc),
                        }
                    )

        any_bias_ok = any(r.get("success") for r in bias_results)
        return JobResult(
            success=bool(city_rows) or any_bias_ok,
            data={
                "cities_discovered": len(city_rows),
                "bias": bias_results,
            },
        )

    def _emit_skip(
        self,
        state: _DiscoveryState,
        city_key: str,
        reason: SkipReason,
        condition_id: str | None,
    ) -> None:
        dedup_key = (city_key, reason.value)
        if dedup_key in state.alerted:
            return
        state.alerted.add(dedup_key)
        logger.warning(
            "City discovery skip: city_key={} reason={} condition_id={}",
            city_key,
            reason.value,
            condition_id,
        )
        event_type = {
            SkipReason.SETTLEMENT_UNAVAILABLE: EventType.SETTLEMENT_UNAVAILABLE,
            SkipReason.STATION_UNMAPPED: EventType.STATION_UNMAPPED,
            SkipReason.STATION_CONFLICT: EventType.STATION_CONFLICT,
        }.get(reason)
        if event_type is not None:
            self._bus.emit(
                event_type,
                {
                    "city_key": city_key,
                    "reason": reason.value,
                    "condition_id": condition_id,
                },
            )


def build_city_discovery_job(
    registry: CityRegistry,
    settings: Settings,
) -> CityDiscoveryJob:
    """Construct a :class:`CityDiscoveryJob` from application settings.

    Shared by :func:`weather_forecast.jobs.scheduler.start_scheduler`.
    """
    gamma = GammaClient(min_liquidity=settings.trading.min_liquidity)
    open_meteo = OpenMeteoClient(settings.open_meteo)
    noaa = NoaaClient(settings.noaa)
    config = CityDiscoveryJobConfig(
        max_cities=settings.city_discovery.max_cities,
        min_event_liquidity=settings.city_discovery.min_event_liquidity,
        historical_days=settings.city_discovery.historical_days,
        gamma_fetch_limit=settings.city_discovery.gamma_fetch_limit,
        city_denylist=settings.weather_strategy.city_denylist,
        schedule=settings.city_discovery.schedule,
    )
    return CityDiscoveryJob(
        registry=registry,
        gamma=gamma,
        open_meteo=open_meteo,
        noaa=noaa,
        config=config,
    )


__all__ = [
    "CityDiscoveryJob",
    "CityDiscoveryJobConfig",
    "SkipReason",
    "build_city_discovery_job",
]
