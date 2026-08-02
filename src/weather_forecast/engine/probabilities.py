"""Probability distribution fitting and bucket mapping.

Fits a normal distribution to ensemble results and maps the distribution
onto discrete temperature buckets defined by market outcomes.
"""

from __future__ import annotations

from typing import Protocol

from scipy import stats

from weather_forecast.engine.ensemble import EnsembleResult
from weather_forecast.models.market import BucketKind


class FrozenDistribution(Protocol):
    """Structural type for a frozen scipy.stats continuous distribution.

    Calling a scipy distribution generator with fixed parameters (e.g.
    ``stats.norm(loc=mu, scale=sigma)``) returns an ``rv_continuous_frozen``
    instance, not the generator's own ``rv_continuous`` type — scipy
    doesn't export that frozen type publicly. This Protocol captures the
    methods this module (and the weather strategy) actually calls, so
    :func:`fit_normal` / :func:`map_to_buckets` type-check correctly
    without reaching into scipy's private internals.
    """

    def cdf(self, x: float) -> float: ...

    def mean(self) -> float: ...

    def std(self) -> float: ...


class BucketProbabilities:
    """Probability assignment across discrete temperature buckets.

    Attributes:
        probabilities: Mapping from bucket label to probability.
            Labels are formatted as "{low}–{high}°C".
        bucket_boundaries: The original boundary values used.
        total_probability: Sum of all assigned probabilities.
    """

    def __init__(
        self,
        probabilities: dict[str, float],
        bucket_boundaries: list[float],
        total_probability: float,
    ) -> None:
        self.probabilities = probabilities
        self.bucket_boundaries = bucket_boundaries
        self.total_probability = total_probability

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, BucketProbabilities):
            return NotImplemented
        return (
            self.probabilities == other.probabilities
            and self.bucket_boundaries == other.bucket_boundaries
            and abs(self.total_probability - other.total_probability) < 1e-9
        )

    def __repr__(self) -> str:
        return (
            f"BucketProbabilities("
            f"probabilities={self.probabilities!r}, "
            f"bucket_boundaries={self.bucket_boundaries!r}, "
            f"total_probability={self.total_probability:.6f})"
        )


def fit_normal(
    ensemble_result: EnsembleResult,
    min_std: float = 1.0,
    residual_std: float | None = None,
) -> FrozenDistribution:
    """Fit a normal distribution to ensemble statistics.

    Uses the ensemble mean as the distribution mean. The scale (sigma) is
    the maximum of:

    * ensemble model-disagreement standard deviation
    * historical bias residual std (when provided)
    * ``min_std`` floor

    A zero or tiny model-disagreement std (single surviving model, or
    near-perfect agreement) must not collapse into a degenerate spike,
    which would assign extreme probabilities to a single 1°C bucket and
    manufacture phantom edges. The residual std from bias correction
    captures true forecast error when models agree but are wrong together.
    The default floor of 1.0 °C reflects typical next-day forecast error.

    Args:
        ensemble_result: The computed ensemble result.
        min_std: Minimum sigma floor (°C). Defaults to 1.0.
        residual_std: Optional historical residual std from bias
            correction (°C). When set, used as a lower bound on sigma
            alongside ``min_std``.

    Returns:
        A frozen scipy.stats.norm distribution.
    """
    mu = ensemble_result.mean
    sigma = ensemble_result.std
    if residual_std is not None and residual_std > sigma:
        sigma = residual_std
    if sigma < min_std:
        sigma = min_std
    return stats.norm(loc=mu, scale=sigma)


def probability_for_bucket(
    distribution: FrozenDistribution,
    bucket_temp: float,
    bucket_kind: BucketKind = BucketKind.EXACT,
) -> float:
    """Return YES probability for a temperature market outcome.

    Exact markets use the half-open 1°C bin ``[T, T+1)``. Open-ended
    kinds use the CDF tails aligned with that same binning (see
    :class:`~weather_forecast.models.market.BucketKind`).

    Args:
        distribution: Frozen continuous distribution (typically from
            :func:`fit_normal`).
        bucket_temp: Temperature threshold or bin lower bound from the
            market question.
        bucket_kind: Outcome geometry (exact vs open-ended).

    Returns:
        Probability in ``[0, 1]``, rounded to 4 decimal places.
    """
    if bucket_kind is BucketKind.EXACT:
        p = float(distribution.cdf(bucket_temp + 1.0) - distribution.cdf(bucket_temp))
    elif bucket_kind is BucketKind.AT_MOST:
        p = float(distribution.cdf(bucket_temp + 1.0))
    elif bucket_kind is BucketKind.AT_LEAST:
        p = float(1.0 - distribution.cdf(bucket_temp))
    elif bucket_kind is BucketKind.BELOW:
        p = float(distribution.cdf(bucket_temp))
    elif bucket_kind is BucketKind.ABOVE:
        p = float(1.0 - distribution.cdf(bucket_temp + 1.0))
    else:
        msg = f"unsupported bucket_kind: {bucket_kind!r}"
        raise ValueError(msg)

    return round(max(0.0, min(1.0, p)), 4)


def map_to_buckets(
    distribution: FrozenDistribution,
    buckets: list[float],
) -> BucketProbabilities:
    """Map a probability distribution onto discrete temperature buckets.

    Each bucket is defined as the half-open interval [low, high).
    The last bucket includes its upper bound to capture all remaining
    probability mass.

    Args:
        distribution: A frozen scipy.stats distribution (typically from
            fit_normal).
        buckets: Sorted list of boundary values defining bucket edges.
            For example [17, 18, 19, 20] defines three buckets:
            [17, 18), [18, 19), [19, 20].

    Returns:
        BucketProbabilities with per-bucket probabilities and total sum.

    Raises:
        ValueError: If buckets is empty or has fewer than 2 values.
    """
    if not buckets:
        raise ValueError("buckets must not be empty")
    if len(buckets) < 2:
        raise ValueError("buckets must contain at least two boundary values")

    probabilities: dict[str, float] = {}
    total = 0.0

    for i in range(len(buckets) - 1):
        low = buckets[i]
        high = buckets[i + 1]
        p = distribution.cdf(high) - distribution.cdf(low)
        probabilities[f"{low}–{high}°C"] = round(p, 4)
        total += p

    return BucketProbabilities(
        probabilities=probabilities,
        bucket_boundaries=buckets,
        total_probability=round(total, 6),
    )
