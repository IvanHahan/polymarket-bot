"""Multi-model ensemble computation.

Computes weighted mean and standard deviation from multiple weather model
forecasts, producing an EnsembleResult with confidence classification.
"""

from __future__ import annotations

import numpy as np
from pydantic import BaseModel, Field, field_validator

from weather_forecast.models.forecast import EnsembleForecast


class ModelsConfig(BaseModel):
    """Forecast model weights sub-config.

    Lives in this module (not in :mod:`weather_forecast.config`) so that
    ``engine.ensemble`` can be imported without dragging in the
    ``config`` aggregator. The aggregator re-imports this class to
    assemble the ``Settings`` model.
    """

    weights: dict[str, float] = Field(default_factory=dict)

    @field_validator("weights", mode="after")
    @classmethod
    def _validate_weights(cls, v: dict[str, float]) -> dict[str, float]:
        if not v:
            return v
        total = sum(v.values())
        if not (0.99 <= total <= 1.01):
            raise ValueError(f"Model weights must sum to ~1.0, got {total}")
        for w in v.values():
            if w < 0:
                raise ValueError("Model weights must be non-negative")
        return v


class EnsembleConfig(BaseModel):
    """Ensemble parameter sub-config.

    Lives in this module (not in :mod:`weather_forecast.config`) so that
    ``engine.ensemble`` can be imported without dragging in the
    ``config`` aggregator. The aggregator re-imports this class to
    assemble the ``Settings`` model.
    """

    max_std: float = Field(gt=0.0, default=2.0)
    # Minimum sigma floor applied when fitting the probability
    # distribution (see ``fit_normal``). Prevents a zero/tiny
    # model-disagreement std from collapsing into a degenerate spike.
    min_std: float = Field(gt=0.0, default=1.0)


__all__ = [
    "EnsembleConfig",
    "EnsembleResult",
    "ModelsConfig",
    "compute_ensemble",
]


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
    settings=None,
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
        settings: Settings-like object exposing ``.models.weights``
            (dict[str, float]) and ``.ensemble.max_std`` (float). The
            caller owns construction — ``compute_ensemble`` does not
            import or look up the global :func:`get_settings` (the
            ensemble module is config-agnostic; see the module
            docstring on :mod:`weather_forecast.config`).

    Returns:
        EnsembleResult with mean, std, model count, names, and confidence.

    Raises:
        ValueError: If no models have data for the target date, or if the
            ensemble forecast contains no models.
    """
    if settings is None:
        raise ValueError(
            "compute_ensemble requires `settings`; pass an object with "
            ".models.weights and .ensemble.max_std"
        )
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

    weights_config = settings.models.weights

    weights = np.array([weights_config.get(name, 1.0) for name in model_names])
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
