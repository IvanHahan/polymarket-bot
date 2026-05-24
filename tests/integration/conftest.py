"""Shared fixtures and helpers for integration tests.

All integration tests in this directory hit real (read-only) API endpoints.
Tests should be safe, idempotent, and gracefully skip when services are
unreachable.
"""

from __future__ import annotations

from typing import Any

import httpx
import pytest


def pytest_configure(config: pytest.Config) -> None:
    """Register the ``integration`` marker so that pytest doesn't warn."""
    config.addinivalue_line(
        "markers",
        "integration: mark test as an integration test that hits real APIs",
    )


def skip_if_unreachable(url: str, timeout: float = 10.0) -> None:
    """Skip the current test if *url* cannot be reached.

    Uses a synchronous HTTP HEAD request so it works inside async test
    functions (which already run in an asyncio event loop).

    Args:
        url: Full URL to probe.
        timeout: Maximum seconds to wait for a response.
    """
    try:
        response = httpx.head(url, timeout=timeout, follow_redirects=True)
        reachable = response.status_code < 500
    except Exception:
        reachable = False

    if not reachable:
        pytest.skip(f"API at {url} is unreachable (timeout={timeout}s)")
