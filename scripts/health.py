#!/usr/bin/env python3
"""Standalone health check script for the Weather Forecast Trading Bot.

Run directly or via a process monitor (systemd, Docker HEALTHCHECK, etc.):

    python scripts/health.py

Exit codes:
    0  – All critical checks passed (status ``ready`` or ``degraded``).
    1  – At least one critical check failed (status ``unhealthy``).

Output: JSON to stdout with per-dependency status details.
"""

from __future__ import annotations

import json
import sys

# Allow import of ``weather_forecast`` when running from repo root.
sys.path.insert(0, "src")

from weather_forecast.health import run_all_checks


def main() -> int:
    """Execute all health checks, print JSON, and return the exit code.

    Returns:
        ``0`` if the overall status is ``ready`` or ``degraded``,
        ``1`` if the status is ``unhealthy``.
    """
    report = run_all_checks()
    payload = report.to_dict()
    print(json.dumps(payload, indent=2))
    return 0 if report.overall_status != "unhealthy" else 1


if __name__ == "__main__":
    sys.exit(main())
