"""Daily bias-recalculation job.

Fetches the last 60 days of NOAA station data and Open-Meteo archive
forecasts for every active city, recomputes bias factors per model, and
persists them to the ``bias_factors`` table.

Per-city isolation: one city failure does not affect others.
"""

from __future__ import annotations

import logging
from datetime import UTC, date, datetime, timedelta

import httpx

from typing import TYPE_CHECKING

from weather_forecast.config import get_cities, get_settings

if TYPE_CHECKING:
    from weather_forecast.config import Settings
from weather_forecast.engine.bias import recalculate_bias_for_city
from weather_forecast.fetcher.noaa import fetch_station_data_async
from weather_forecast.fetcher.open_meteo import fetch_historical_ensemble
from weather_forecast.jobs.job import Job, JobContext, JobResult, Schedule

logger = logging.getLogger(__name__)

_DEFAULT_TRIGGER_TIMES: list[tuple[int, int]] = [(3, 0)]
_DEFAULT_SCHEDULE = Schedule(trigger_times=_DEFAULT_TRIGGER_TIMES)

# Number of days of historical data to fetch for bias computation.
# 60 days provides a 30-day overlap buffer after accounting for
# archive data latency and station data gaps.
_HISTORICAL_DAYS = 60


class BiasRecalculationJob(Job):
    """Daily job that recomputes bias factors for every active city.

    Runs at 03:00 UTC by default, after the daily forecast pipeline
    has completed and NOAA station data is available.
    """

    def __init__(self, schedule: Schedule | None = None) -> None:
        """Initialize the bias recalculation job.

        Args:
            schedule: Custom schedule. Defaults to daily at 03:00 UTC.
        """
        super().__init__(
            job_id="bias_recalculation",
            name="Bias Recalculation",
            schedule=schedule or _DEFAULT_SCHEDULE,
        )
        self._settings: Settings | None = None

    @property
    def _resolved_settings(self) -> Settings:
        if self._settings is None:
            self._settings = get_settings()
        return self._settings

    async def execute(self, context: JobContext) -> JobResult:
        """Run bias recalculation for all active cities.

        For each city:
          1. Fetch NOAA station observations for the last 60 days.
          2. Fetch Open-Meteo archive forecasts for the same period.
          3. Recompute and store bias factors per model.

        Args:
            context: Job execution context.

        Returns:
            JobResult with per-city detail in ``data["cities"]``.
        """
        cities = {k: v for k, v in get_cities().items() if v.active}
        if not cities:
            logger.warning("No active cities configured — skipping bias recalculation")
            return JobResult(success=True, data={"cities": [], "total": 0})

        end_date = date.today()
        start_date = end_date - timedelta(days=_HISTORICAL_DAYS)
        logger.info(
            "Starting bias recalculation for %d city(s) over %s to %s",
            len(cities),
            start_date.isoformat(),
            end_date.isoformat(),
        )

        results: list[dict] = []
        async with httpx.AsyncClient(timeout=30.0) as http_client:
            for city_key, city_cfg in cities.items():
                city_name = city_cfg.name
                try:
                    station_data = await fetch_station_data_async(
                        station_id=city_cfg.station.id,
                        station_name=city_cfg.station.name,
                        start=start_date,
                        end=end_date,
                    )

                    archive_ensemble = await fetch_historical_ensemble(
                        client=http_client,
                        city=city_name,
                        lat=city_cfg.lat,
                        lon=city_cfg.lon,
                        start_date=start_date,
                        end_date=end_date,
                    )

                    forecasts = list(archive_ensemble.model_forecasts.values())
                    factors = recalculate_bias_for_city(
                        city=city_name,
                        station_data=station_data,
                        forecasts=forecasts,
                    )

                    results.append(
                        {
                            "city": city_name,
                            "success": True,
                            "factors_computed": len(factors),
                        }
                    )
                    logger.info(
                        "Bias recalculation OK for %s: %d factor(s)",
                        city_name,
                        len(factors),
                    )

                except Exception as exc:  # noqa: BLE001
                    logger.exception("Bias recalculation failed for %s", city_name)
                    results.append(
                        {
                            "city": city_name,
                            "success": False,
                            "error": str(exc),
                        }
                    )

        any_success = any(r["success"] for r in results)
        logger.info(
            "Bias recalculation complete: %d/%d city(s) succeeded",
            sum(1 for r in results if r["success"]),
            len(results),
        )

        return JobResult(
            success=any_success,
            data={"cities": results, "total": len(results)},
        )
