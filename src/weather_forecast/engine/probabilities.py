"""Probability distribution fitting and bucket mapping.

Fits a normal distribution to ensemble results and maps the distribution
onto discrete temperature buckets defined by market outcomes.
"""

from __future__ import annotations

from scipy import stats

from weather_forecast.engine.ensemble import EnsembleResult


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


def fit_normal(ensemble_result: EnsembleResult) -> stats.rv_continuous:
    """Fit a normal distribution to ensemble statistics.

    Uses the ensemble mean as the distribution mean and the ensemble
    standard deviation as the scale. If std is zero (single model or
    perfect agreement), falls back to a small default std of 1.0 to
    avoid a degenerate distribution.

    Args:
        ensemble_result: The computed ensemble result.

    Returns:
        A frozen scipy.stats.norm distribution.
    """
    mu = ensemble_result.mean
    sigma = ensemble_result.std if ensemble_result.std > 0 else 1.0
    return stats.norm(loc=mu, scale=sigma)


def map_to_buckets(
    distribution: stats.rv_continuous,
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
