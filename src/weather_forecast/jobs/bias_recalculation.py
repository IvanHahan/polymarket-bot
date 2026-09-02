"""Daily bias-recalculation job.

Fetches the last ``historical_days`` of NOAA station data and
Open-Meteo archive forecasts for every active city, recomputes bias
factors per model, and persists them to the ``bias_factors`` table.

Per-city isolation: one city failure does not affect others.

The job is config-agnostic: it takes a :class:`BiasRecalculationJobConfig`
in its constructor. The caller (``jobs.scheduler``) is responsible for
resolving the config — that module owns the deferred imports of
:mod:`weather_forecast.config` so this file does not drag the config
aggregator into the import graph of operator_bot or strategies.

City data is owned by :mod:`weather_forecast.city_registry` and is
injected into the job via ``__init__`` rather than looked up here. The
job module never touches the file system on its own.
"""

from __future__ import annotations

import httpx
from loguru import logger
from pydantic import BaseModel, Field

from weather_forecast.city_registry import CityRegistry
from weather_forecast.engine.bias import recalculate_bias_for_city
from weather_forecast.fetcher.noaa import NoaaClient
from weather_forecast.fetcher.open_meteo import OpenMeteoClient
from weather_forecast.jobs.job import Job, JobContext, JobResult, JobScheduleConfig
from weather_forecast.models.market import TempMetric


class BiasRecalculationJobConfig(BaseModel):
    """Tuning configuration for the daily bias-recalculation job.

    The city catalogue is **not** a tuning param: it is injected via
    :class:`CityRegistry` in :class:`BiasRecalculationJob.__init__`.
    This config holds only the job-specific knobs.

    Attributes:
        historical_days: Number of days of historical data to fetch
            for bias computation. 60 days provides a 30-day overlap
            buffer after accounting for archive data latency and
            station data gaps. The default matches the value the job
            used before the config split (see ADR-013).
        schedule: UTC cron parameters for the bias job.
    """

    historical_days: int = Field(default=60, gt=0, le=365)
    schedule: JobScheduleConfig = Field(
        default_factory=lambda: JobScheduleConfig(frequency_hours=24, delay_minutes=0, start_hour=3)
    )


class BiasRecalculationJob(Job):
    """Daily job that recomputes bias factors for every active city.

    Runs at 03:00 UTC by default, after the daily forecast pipeline
    has completed and NOAA station data is available.

    The job receives a :class:`CityRegistry` and a
    :class:`BiasRecalculationJobConfig` in its constructor — it does
    not look up cities or settings itself, so it can be imported
    during package bootstrap without circular imports.
    """

    def __init__(
        self,
        registry: CityRegistry,
        open_meteo: OpenMeteoClient,
        noaa: NoaaClient,
        config: BiasRecalculationJobConfig | None = None,
    ) -> None:
        """Initialize the bias recalculation job.

        Args:
            registry: City catalogue. The job iterates
                ``registry.active()`` to find cities to process.
            open_meteo: Open-Meteo client for archive (historical)
                forecasts.
            noaa: NOAA client for station observations.
            config: Job tuning configuration. Defaults to
                :class:`BiasRecalculationJobConfig` with the 60-day
                historical window.
        """
        job_config = config or BiasRecalculationJobConfig()
        super().__init__(
            job_id="bias_recalculation",
            name="Bias Recalculation",
            schedule=job_config.schedule.to_schedule(),
        )
        self._registry = registry
        self._open_meteo = open_meteo
        self._noaa = noaa
        self._config = job_config

    async def execute(self, context: JobContext) -> JobResult:
        """Run bias recalculation for all active cities.

        For each city:
          1. Fetch NOAA station observations for the last
             ``config.historical_days`` days.
          2. Fetch Open-Meteo archive forecasts for the same period.
          3. Recompute and store bias factors per model.

        Args:
            context: Job execution context.

        Returns:
            JobResult with per-city detail in ``data["cities"]``.
        """
        cities = self._registry.active()
        if not cities:
            logger.warning("No active cities configured — skipping bias recalculation")
            return JobResult(success=True, data={"cities": [], "total": 0})

        logger.info(
            "Starting bias recalculation for {} city(s) (window ~{} day(s))",
            len(cities),
            self._config.historical_days,
        )

        results: list[dict] = []
        async with httpx.AsyncClient(timeout=30.0) as http_client:
            for _city_key, city_cfg in cities.items():
                city_name = city_cfg.name
                try:
                    start_date, end_date = await self._noaa.resolve_calibration_window(
                        station_id=city_cfg.station.id,
                        station_name=city_cfg.station.name,
                        historical_days=self._config.historical_days,
                    )
                    factors_total = 0
                    for metric in (TempMetric.HIGH, TempMetric.LOW):
                        station_data = await self._noaa.fetch_station_data_async(
                            station_id=city_cfg.station.id,
                            station_name=city_cfg.station.name,
                            start=start_date,
                            end=end_date,
                            metric=metric,
                        )

                        archive_ensemble = await self._open_meteo.fetch_historical_ensemble(
                            client=http_client,
                            city=city_name,
                            lat=city_cfg.lat,
                            lon=city_cfg.lon,
                            start_date=start_date,
                            end_date=end_date,
                            metric=metric,
                        )

                        forecasts = list(archive_ensemble.model_forecasts.values())
                        factors = recalculate_bias_for_city(
                            city=city_name,
                            station_data=station_data,
                            forecasts=forecasts,
                        )
                        factors_total += len(factors)

                    results.append(
                        {
                            "city": city_name,
                            "success": True,
                            "factors_computed": factors_total,
                        }
                    )
                    logger.info(
                        "Bias recalculation OK for {}: {} factor(s)",
                        city_name,
                        factors_total,
                    )

                except Exception as exc:  # noqa: BLE001
                    logger.exception("Bias recalculation failed for {}", city_name)
                    results.append(
                        {
                            "city": city_name,
                            "success": False,
                            "error": str(exc),
                        }
                    )

        any_success = any(r["success"] for r in results)
        logger.info(
            "Bias recalculation complete: {}/{} city(s) succeeded",
            sum(1 for r in results if r["success"]),
            len(results),
        )

        return JobResult(
            success=any_success,
            data={"cities": results, "total": len(results)},
        )


__all__ = [
    "BiasRecalculationJob",
    "BiasRecalculationJobConfig",
]
