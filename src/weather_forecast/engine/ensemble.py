"""Multi-model ensemble computation.

Computes weighted mean and standard deviation from multiple weather model
forecasts, producing an EnsembleResult with confidence classification.

The module is config-agnostic: callers pass model weights and the
max-std threshold as direct arguments. There is no ``EnsembleConfig``
or ``ModelsConfig`` sub-model — those concerns belong to whichever
service/job invokes the function.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Literal

import numpy as np
from pydantic import BaseModel

from weather_forecast.models.forecast import EnsembleForecast


def compute_ensemble(
    ensemble_forecast: EnsembleForecast,
    target_date: str | None = None,
    *,
    model_weights: Mapping[str, float] | None = None,
    max_std: float = 2.0,
) -> EnsembleResult:
    """Compute weighted ensemble statistics from multiple model forecasts.

    Extracts temperatures for each model for the same target date, then
    computes a weighted mean and standard deviation using the provided
    model weights. Weights default to equal if a model is missing from
    the mapping.

    Args:
        ensemble_forecast: Ensemble of forecasts from multiple models.
        target_date: ISO date string (YYYY-MM-DD) to compute ensemble for.
            If None, uses the first date present in the first model's
            forecast (all models are expected to share the same dates).
        model_weights: Per-model weight overrides. Missing models
            default to weight 1.0. If ``None`` or empty, all models
            get equal weight.
        max_std: Standard-deviation threshold above which the result
            is classified as ``confidence="low"``.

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

    weights_map = model_weights or {}
    weights = np.array([weights_map.get(name, 1.0) for name in model_names])
    weights = weights / weights.sum()

    temps_array = np.array(temps)
    mean = float(np.average(temps_array, weights=weights))

    if len(temps) > 1:
        variance = float(np.average((temps_array - mean) ** 2, weights=weights))
        std = float(np.sqrt(variance))
    else:
        std = 0.0

    confidence: Literal["high", "low"] = "high" if std <= max_std else "low"

    return EnsembleResult(
        mean=mean,
        std=std,
        model_count=len(temps),
        model_names=model_names,
        confidence=confidence,
    )


class EnsembleResult(BaseModel):
    """Result of ensemble computation across multiple weather models.

    Attributes:
        mean: Weighted mean temperature (Celsius).
        std: Weighted standard deviation of temperatures (Celsius).
        model_count: Number of models included in the ensemble.
        model_names: Names of the models that contributed.
        confidence: ``"high"`` if ``std <= max_std``; ``"low"`` otherwise.
    """

    mean: float
    std: float
    model_count: int
    model_names: list[str]
    confidence: Literal["high", "low"]


__all__ = [
    "EnsembleResult",
    "compute_ensemble",
]
