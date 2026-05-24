"""Multi-model ensemble computation.

Computes weighted mean and standard deviation from multiple weather model
forecasts, producing an EnsembleResult with confidence classification.
"""

from __future__ import annotations

import numpy as np
from pydantic import BaseModel, Field

from weather_forecast.config import get_settings
from weather_forecast.models.forecast import EnsembleForecast


class EnsembleResult(BaseModel):
    """Result of ensemble computation across multiple weather models.

    Attributes:
        mean: Weighted mean temperature (Celsius).
        std: Weighted standard deviation of temperatures (Celsius).
        model_count: Number of models included in the ensemble.
        model_names: Sorted list of model names included.
        confidence: "high" if std <= max_std threshold, else "low".
    """

    mean: float
    std: float
    model_count: int = Field(ge=0)
    model_names: list[str]
    confidence: str = Field(pattern=r"^(high|low)$")


def compute_ensemble(
    ensemble_forecast: EnsembleForecast,
    target_date: str | None = None,
    settings = None,
) -> EnsembleResult:
    """Compute weighted ensemble statistics from multiple model forecasts.

    Extracts temperatures for each model for the same target date, then
    computes a weighted mean and standard deviation using model weights
    from configuration. Weights default to equal if not specified for a
    model.

    Args:
        ensemble_forecast: Ensemble of forecasts from multiple models.
        target_date: ISO date string (YYYY-MM-DD) to compute ensemble for.
            If None, uses the first date present in the first model's
            forecast (all models are expected to share the same dates).
        settings: Optional Settings instance. If None, loads from config.

    Returns:
        EnsembleResult with mean, std, model count, names, and confidence.

    Raises:
        ValueError: If no models have data for the target date, or if the
            ensemble forecast contains no models.
    """
    if not ensemble_forecast.model_forecasts:
        raise ValueError("ensemble_forecast must contain at least one model")

    if target_date is None:
        first_forecast = next(iter(ensemble_forecast.model_forecasts.values()))
        if not first_forecast.dates:
            raise ValueError("no dates available in forecast")
        target_date = first_forecast.dates[0]

    temps: list[float] = []
    model_names: list[str] = []
    for model_name in sorted(ensemble_forecast.model_forecasts.keys()):
        forecast = ensemble_forecast.model_forecasts[model_name]
        try:
            idx = forecast.dates.index(target_date)
            temps.append(forecast.temperatures[idx])
            model_names.append(model_name)
        except ValueError:
            continue

    if not temps:
        raise ValueError(f"date {target_date!r} not found in any model forecast")

    if settings is None:
        settings = get_settings()
    weights_config = settings.models.weights

    weights = np.array(
        [
            weights_config.get(name, 1.0)
            for name in model_names
        ]
    )
    weights = weights / weights.sum()

    temps_array = np.array(temps)
    mean = float(np.average(temps_array, weights=weights))

    if len(temps) > 1:
        variance = float(np.average((temps_array - mean) ** 2, weights=weights))
        std = float(np.sqrt(variance))
    else:
        std = 0.0

    max_std = settings.ensemble.max_std
    confidence = "high" if std <= max_std else "low"

    return EnsembleResult(
        mean=mean,
        std=std,
        model_count=len(temps),
        model_names=model_names,
        confidence=confidence,
    )
