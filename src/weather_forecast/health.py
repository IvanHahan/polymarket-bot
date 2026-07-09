"""Health check module for the Weather Forecast Trading Bot.

Provides typed health check functions for all external dependencies.
Can be imported for programmatic use or run via ``scripts/health.py`` for
operator / process-monitor health probes.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Literal

import httpx

from weather_forecast.db.connection import get_connection

CheckStatus = Literal["ok", "fail"]
OverallStatus = Literal["ready", "degraded", "unhealthy"]

#: Dependencies considered *critical* — failure yields ``unhealthy``.
CRITICAL_CHECKS = {"database", "open_meteo", "clob_api"}

#: Timeout for HTTP health probes (seconds).
HTTP_TIMEOUT = 5.0

#: Open-Meteo health-check endpoint (minimal request).
OPEN_METEO_URL = "https://api.open-meteo.com/v1/forecast"

#: Polymarket CLOB API base URL.
CLOB_API_URL = "https://clob.polymarket.com"


@dataclass
class CheckResult:
    """Result of a single health check.

    Attributes:
        name: Identifier for the check (e.g. ``"database"``).
        status: ``"ok"`` or ``"fail"``.
        detail: Human-readable description of the result.
        latency_ms: Round-trip latency in milliseconds, or *None* if not measured.
    """

    name: str
    status: CheckStatus
    detail: str
    latency_ms: float | None = None


@dataclass
class HealthReport:
    """Aggregated health report across all checks.

    Attributes:
        overall_status: ``"ready"`` if all pass, ``"degraded"`` if some
            non-critical fail, ``"unhealthy"`` if any critical check fails.
        checks: List of individual :class:`CheckResult` objects.
    """

    overall_status: OverallStatus
    checks: list[CheckResult] = field(default_factory=list)

    def to_dict(self) -> dict:
        """Serialize the report to a plain dictionary.

        Returns:
            Dictionary with ``status`` and ``checks`` keys matching the
            JSON output contract defined in DESIGN.md §6.3.
        """
        return {
            "status": self.overall_status,
            "checks": {
                check.name: {
                    "status": check.status,
                    "detail": check.detail,
                }
                for check in self.checks
            },
        }


def check_database() -> CheckResult:
    """Verify the database is writable by opening a connection and running ``SELECT 1``.

    Returns:
        :class:`CheckResult` with status ``"ok"`` on success or ``"fail"``
        on any exception.
    """
    start = time.perf_counter()
    try:
        conn = get_connection()
        with conn:
            row = conn.execute("SELECT 1 AS n").fetchone()
            if row is None or row["n"] != 1:
                return CheckResult(
                    name="database",
                    status="fail",
                    detail="SELECT 1 returned unexpected result",
                    latency_ms=_elapsed_ms(start),
                )
        conn.close()
        return CheckResult(
            name="database",
            status="ok",
            detail="Connected and SELECT 1 succeeded",
            latency_ms=_elapsed_ms(start),
        )
    except Exception as exc:  # noqa: BLE001
        return CheckResult(
            name="database",
            status="fail",
            detail=f"{type(exc).__name__}: {exc}",
            latency_ms=_elapsed_ms(start),
        )


def check_open_meteo() -> CheckResult:
    """Verify the Open-Meteo API is reachable.

    Sends a minimal GET request with a tiny parameter set so the API
    returns a real (but small) response.

    Returns:
        :class:`CheckResult` with status ``"ok"`` on HTTP 200 or
        ``"fail"`` on timeout / error / non-2xx status.
    """
    start = time.perf_counter()
    try:
        params: dict[str, str | float] = {
            "latitude": 0.0,
            "longitude": 0.0,
            "current": "temperature_2m",
        }
        with httpx.Client(timeout=HTTP_TIMEOUT) as client:
            response = client.get(OPEN_METEO_URL, params=params)
        response.raise_for_status()
        return CheckResult(
            name="open_meteo",
            status="ok",
            detail=f"HTTP {response.status_code}",
            latency_ms=_elapsed_ms(start),
        )
    except httpx.HTTPStatusError as exc:
        return CheckResult(
            name="open_meteo",
            status="fail",
            detail=f"HTTP {exc.response.status_code}",
            latency_ms=_elapsed_ms(start),
        )
    except httpx.RequestError as exc:
        return CheckResult(
            name="open_meteo",
            status="fail",
            detail=f"Request error: {exc}",
            latency_ms=_elapsed_ms(start),
        )
    except Exception as exc:  # noqa: BLE001
        return CheckResult(
            name="open_meteo",
            status="fail",
            detail=f"{type(exc).__name__}: {exc}",
            latency_ms=_elapsed_ms(start),
        )


def check_clob_api() -> CheckResult:
    """Verify the Polymarket CLOB API is reachable.

    Sends a HEAD request to the CLOB base URL.

    Returns:
        :class:`CheckResult` with status ``"ok"`` on any 2xx/3xx response
        (the endpoint may redirect) or ``"fail"`` on timeout / error.
    """
    start = time.perf_counter()
    try:
        with httpx.Client(timeout=HTTP_TIMEOUT, follow_redirects=True) as client:
            response = client.head(CLOB_API_URL)
        # CLOB may return 405 for HEAD; treat any non-5xx as reachable
        if response.status_code >= 500:
            return CheckResult(
                name="clob_api",
                status="fail",
                detail=f"HTTP {response.status_code}",
                latency_ms=_elapsed_ms(start),
            )
        return CheckResult(
            name="clob_api",
            status="ok",
            detail=f"HTTP {response.status_code}",
            latency_ms=_elapsed_ms(start),
        )
    except httpx.RequestError as exc:
        return CheckResult(
            name="clob_api",
            status="fail",
            detail=f"Request error: {exc}",
            latency_ms=_elapsed_ms(start),
        )
    except Exception as exc:  # noqa: BLE001
        return CheckResult(
            name="clob_api",
            status="fail",
            detail=f"{type(exc).__name__}: {exc}",
            latency_ms=_elapsed_ms(start),
        )


def check_wallet_key() -> CheckResult:
    """Report wallet-key configuration relative to the operating mode.

    The Polymarket private key is required only in live mode. In dry-run
    the bot never signs orders, so a missing key is normal. This check
    is non-critical — a missing key in live mode is a configuration issue,
    not an outage.

    Returns:
        :class:`CheckResult` with status ``"ok"`` if the key state is
        consistent with the operating mode, or ``"fail"`` if the key is
        missing while live mode is requested.
    """
    start = time.perf_counter()
    try:
        from weather_forecast.config import get_settings

        settings = get_settings()
        key = settings.clob.polymarket_private_key
        dry_run = settings.clob.dry_run
    except Exception as exc:  # noqa: BLE001
        return CheckResult(
            name="wallet_key",
            status="fail",
            detail=f"Failed to load settings: {type(exc).__name__}: {exc}",
            latency_ms=_elapsed_ms(start),
        )

    if dry_run:
        detail = (
            "not configured (dry-run mode, not required)"
            if key is None
            else "configured (not required in dry-run)"
        )
        return CheckResult(
            name="wallet_key",
            status="ok",
            detail=detail,
            latency_ms=_elapsed_ms(start),
        )

    if key is None:
        return CheckResult(
            name="wallet_key",
            status="fail",
            detail="not configured (required when DRY_RUN=false)",
            latency_ms=_elapsed_ms(start),
        )

    return CheckResult(
        name="wallet_key",
        status="ok",
        detail="configured",
        latency_ms=_elapsed_ms(start),
    )


def _compute_overall_status(checks: list[CheckResult]) -> OverallStatus:
    """Determine the aggregate status from individual check results.

    Rules:
        - ``"unhealthy"`` if any check in :data:`CRITICAL_CHECKS` fails.
        - ``"degraded"`` if any non-critical check fails but all critical pass.
        - ``"ready"`` if every check passes.

    Args:
        checks: Results from all executed health checks.

    Returns:
        The overall status string.
    """
    failed = {c.name for c in checks if c.status == "fail"}
    if failed & CRITICAL_CHECKS:
        return "unhealthy"
    if failed:
        return "degraded"
    return "ready"


def run_all_checks() -> HealthReport:
    """Run all configured health checks and return an aggregated report.

    Returns:
        :class:`HealthReport` containing every check result and the computed
        overall status.
    """
    checks = [
        check_database(),
        check_open_meteo(),
        check_clob_api(),
        check_wallet_key(),
    ]
    overall = _compute_overall_status(checks)
    return HealthReport(overall_status=overall, checks=checks)


def _elapsed_ms(start: float) -> float:
    """Return elapsed time since *start* in milliseconds, rounded to 3 decimals."""
    return round((time.perf_counter() - start) * 1000, 3)
