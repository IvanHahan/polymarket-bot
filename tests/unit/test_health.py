"""Unit tests for the health check module.

All external I/O (database, HTTP) is mocked so tests run quickly and
reproducibly without network access.
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any
from unittest.mock import MagicMock, patch

import httpx
import pytest

from weather_forecast.health import (
    OPEN_METEO_URL,
    CheckResult,
    HealthReport,
    check_clob_api,
    check_database,
    check_open_meteo,
    check_wallet_key,
    run_all_checks,
)

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_httpx_response(status_code: int = 200) -> MagicMock:
    """Build a minimal mock ``httpx.Response``."""
    response = MagicMock(spec=httpx.Response)
    response.status_code = status_code
    response.raise_for_status = MagicMock()
    return response


def _make_httpx_error_response(status_code: int = 500) -> MagicMock:
    """Build a mock response that raises ``HTTPStatusError`` on ``raise_for_status``."""
    response = MagicMock(spec=httpx.Response)
    response.status_code = status_code
    response.raise_for_status.side_effect = httpx.HTTPStatusError(
        "Server error",
        request=MagicMock(spec=httpx.Request),
        response=response,
    )
    return response


# ---------------------------------------------------------------------------
# check_database
# ---------------------------------------------------------------------------


class TestCheckDatabase:
    """Tests for :func:`check_database`."""

    def test_ok(self) -> None:
        """Database check succeeds when SELECT 1 returns the expected row."""
        mock_conn = MagicMock(spec=sqlite3.Connection)
        mock_cursor = MagicMock()
        mock_cursor.fetchone.return_value = {"n": 1}
        mock_conn.execute.return_value = mock_cursor
        mock_conn.__enter__ = MagicMock(return_value=mock_conn)
        mock_conn.__exit__ = MagicMock(return_value=False)

        with patch("weather_forecast.health.get_connection", return_value=mock_conn):
            result = check_database()

        assert result.name == "database"
        assert result.status == "ok"
        assert "SELECT 1" in result.detail
        assert result.latency_ms is not None
        mock_conn.close.assert_called_once()

    def test_fail_unexpected_result(self) -> None:
        """Database check fails when SELECT 1 returns an unexpected value."""
        mock_conn = MagicMock(spec=sqlite3.Connection)
        mock_cursor = MagicMock()
        mock_cursor.fetchone.return_value = {"n": 42}
        mock_conn.execute.return_value = mock_cursor
        mock_conn.__enter__ = MagicMock(return_value=mock_conn)
        mock_conn.__exit__ = MagicMock(return_value=False)

        with patch("weather_forecast.health.get_connection", return_value=mock_conn):
            result = check_database()

        assert result.status == "fail"
        assert "unexpected" in result.detail.lower()

    def test_fail_exception(self) -> None:
        """Database check fails gracefully when ``get_connection`` raises."""
        with patch(
            "weather_forecast.health.get_connection",
            side_effect=sqlite3.OperationalError("unable to open database file"),
        ):
            result = check_database()

        assert result.status == "fail"
        assert "OperationalError" in result.detail


# ---------------------------------------------------------------------------
# check_open_meteo
# ---------------------------------------------------------------------------


class TestCheckOpenMeteo:
    """Tests for :func:`check_open_meteo`."""

    def test_ok(self) -> None:
        """Open-Meteo check succeeds on HTTP 200."""
        mock_response = _make_httpx_response(200)
        mock_client = MagicMock()
        mock_client.get.return_value = mock_response
        mock_client.__enter__ = MagicMock(return_value=mock_client)
        mock_client.__exit__ = MagicMock(return_value=False)

        with patch("weather_forecast.health.httpx.Client", return_value=mock_client):
            result = check_open_meteo()

        assert result.name == "open_meteo"
        assert result.status == "ok"
        assert "200" in result.detail
        mock_client.get.assert_called_once()
        call_args = mock_client.get.call_args
        assert call_args[0][0] == OPEN_METEO_URL
        assert "latitude" in call_args[1]["params"]

    def test_fail_http_error(self) -> None:
        """Open-Meteo check fails on HTTP 4xx/5xx."""
        mock_response = _make_httpx_error_response(503)
        mock_client = MagicMock()
        mock_client.get.return_value = mock_response
        mock_client.__enter__ = MagicMock(return_value=mock_client)
        mock_client.__exit__ = MagicMock(return_value=False)

        with patch("weather_forecast.health.httpx.Client", return_value=mock_client):
            result = check_open_meteo()

        assert result.status == "fail"
        assert "503" in result.detail

    def test_fail_request_error(self) -> None:
        """Open-Meteo check fails on network-level request error."""
        mock_client = MagicMock()
        mock_client.get.side_effect = httpx.ConnectError("Connection refused")
        mock_client.__enter__ = MagicMock(return_value=mock_client)
        mock_client.__exit__ = MagicMock(return_value=False)

        with patch("weather_forecast.health.httpx.Client", return_value=mock_client):
            result = check_open_meteo()

        assert result.status == "fail"
        assert "Request error" in result.detail

    def test_fail_unexpected_exception(self) -> None:
        """Open-Meteo check fails gracefully on unexpected exceptions."""
        mock_client = MagicMock()
        mock_client.get.side_effect = RuntimeError("boom")
        mock_client.__enter__ = MagicMock(return_value=mock_client)
        mock_client.__exit__ = MagicMock(return_value=False)

        with patch("weather_forecast.health.httpx.Client", return_value=mock_client):
            result = check_open_meteo()

        assert result.status == "fail"
        assert "RuntimeError" in result.detail


# ---------------------------------------------------------------------------
# check_clob_api
# ---------------------------------------------------------------------------


class TestCheckClobApi:
    """Tests for :func:`check_clob_api`."""

    def test_ok_200(self) -> None:
        """CLOB check succeeds on HTTP 200."""
        mock_response = _make_httpx_response(200)
        mock_client = MagicMock()
        mock_client.head.return_value = mock_response
        mock_client.__enter__ = MagicMock(return_value=mock_client)
        mock_client.__exit__ = MagicMock(return_value=False)

        with patch("weather_forecast.health.httpx.Client", return_value=mock_client):
            result = check_clob_api()

        assert result.name == "clob_api"
        assert result.status == "ok"
        assert "200" in result.detail

    def test_ok_405(self) -> None:
        """CLOB check succeeds on HTTP 405 (HEAD not allowed but service is up)."""
        mock_response = _make_httpx_response(405)
        mock_client = MagicMock()
        mock_client.head.return_value = mock_response
        mock_client.__enter__ = MagicMock(return_value=mock_client)
        mock_client.__exit__ = MagicMock(return_value=False)

        with patch("weather_forecast.health.httpx.Client", return_value=mock_client):
            result = check_clob_api()

        assert result.status == "ok"
        assert "405" in result.detail

    def test_fail_500(self) -> None:
        """CLOB check fails on HTTP 5xx."""
        mock_response = _make_httpx_response(502)
        mock_client = MagicMock()
        mock_client.head.return_value = mock_response
        mock_client.__enter__ = MagicMock(return_value=mock_client)
        mock_client.__exit__ = MagicMock(return_value=False)

        with patch("weather_forecast.health.httpx.Client", return_value=mock_client):
            result = check_clob_api()

        assert result.status == "fail"
        assert "502" in result.detail

    def test_fail_request_error(self) -> None:
        """CLOB check fails on network-level request error."""
        mock_client = MagicMock()
        mock_client.head.side_effect = httpx.TimeoutException("Request timed out")
        mock_client.__enter__ = MagicMock(return_value=mock_client)
        mock_client.__exit__ = MagicMock(return_value=False)

        with patch("weather_forecast.health.httpx.Client", return_value=mock_client):
            result = check_clob_api()

        assert result.status == "fail"
        assert "Request error" in result.detail


# ---------------------------------------------------------------------------
# check_wallet_key
# ---------------------------------------------------------------------------


class TestCheckWalletKey:
    """Tests for :func:`check_wallet_key`."""

    def test_ok_dry_run_no_key(self) -> None:
        """Dry-run with no key is OK (key is not required)."""
        mock_settings = MagicMock()
        mock_settings.clob.polymarket_private_key = None
        mock_settings.clob.dry_run = True
        with patch("weather_forecast.config.get_settings", return_value=mock_settings):
            result = check_wallet_key()
        assert result.name == "wallet_key"
        assert result.status == "ok"
        assert "not configured" in result.detail
        assert "dry-run" in result.detail

    def test_ok_dry_run_with_key(self) -> None:
        """Dry-run with a key is OK (no harm)."""
        mock_settings = MagicMock()
        mock_settings.clob.polymarket_private_key = "0x" + "ab" * 32
        mock_settings.clob.dry_run = True
        with patch("weather_forecast.config.get_settings", return_value=mock_settings):
            result = check_wallet_key()
        assert result.status == "ok"
        assert "configured" in result.detail

    def test_ok_live_with_key(self) -> None:
        """Live mode with a key is OK."""
        mock_settings = MagicMock()
        mock_settings.clob.polymarket_private_key = "0x" + "ab" * 32
        mock_settings.clob.dry_run = False
        with patch("weather_forecast.config.get_settings", return_value=mock_settings):
            result = check_wallet_key()
        assert result.status == "ok"
        assert result.detail == "configured"

    def test_fail_live_no_key(self) -> None:
        """Live mode without a key fails with a clear message."""
        mock_settings = MagicMock()
        mock_settings.clob.polymarket_private_key = None
        mock_settings.clob.dry_run = False
        with patch("weather_forecast.config.get_settings", return_value=mock_settings):
            result = check_wallet_key()
        assert result.status == "fail"
        assert "not configured" in result.detail
        assert "DRY_RUN=false" in result.detail

    def test_fail_settings_load_error(self) -> None:
        """A failure to load Settings is reported as fail with the error."""
        with patch(
            "weather_forecast.config.get_settings",
            side_effect=RuntimeError("env exploded"),
        ):
            result = check_wallet_key()
        assert result.status == "fail"
        assert "Failed to load settings" in result.detail


# ---------------------------------------------------------------------------
# run_all_checks / overall status computation
# ---------------------------------------------------------------------------


class TestRunAllChecks:
    """Tests for :func:`run_all_checks` and overall status logic."""

    def test_all_ok_returns_ready(self) -> None:
        """When every check passes the overall status is ``ready``."""
        with (
            patch("weather_forecast.health.check_database", return_value=_ok("database")),
            patch("weather_forecast.health.check_open_meteo", return_value=_ok("open_meteo")),
            patch("weather_forecast.health.check_clob_api", return_value=_ok("clob_api")),
            patch("weather_forecast.health.check_wallet_key", return_value=_ok("wallet_key")),
        ):
            report = run_all_checks()

        assert report.overall_status == "ready"
        assert len(report.checks) == 4
        assert all(c.status == "ok" for c in report.checks)

    def test_critical_fail_returns_unhealthy(self) -> None:
        """Failure of any critical check yields ``unhealthy``."""
        with (
            patch(
                "weather_forecast.health.check_database",
                return_value=_fail("database"),
            ),
            patch("weather_forecast.health.check_open_meteo", return_value=_ok("open_meteo")),
            patch("weather_forecast.health.check_clob_api", return_value=_ok("clob_api")),
        ):
            report = run_all_checks()

        assert report.overall_status == "unhealthy"

    def test_multiple_critical_fails_still_unhealthy(self) -> None:
        """Multiple critical failures still report ``unhealthy``."""
        with (
            patch(
                "weather_forecast.health.check_database",
                return_value=_fail("database"),
            ),
            patch(
                "weather_forecast.health.check_open_meteo",
                return_value=_fail("open_meteo"),
            ),
            patch("weather_forecast.health.check_clob_api", return_value=_ok("clob_api")),
        ):
            report = run_all_checks()

        assert report.overall_status == "unhealthy"

    def test_non_critical_fail_returns_degraded(self) -> None:
        """Failure of a non-critical check yields ``degraded``."""
        from weather_forecast.health import _compute_overall_status

        checks = [
            _ok("database"),
            _ok("open_meteo"),
            _ok("clob_api"),
            CheckResult(name="extra", status="fail", detail="down"),
        ]
        assert _compute_overall_status(checks) == "degraded"


# ---------------------------------------------------------------------------
# HealthReport.to_dict
# ---------------------------------------------------------------------------


class TestHealthReportDict:
    """Tests for :meth:`HealthReport.to_dict`."""

    def test_structure(self) -> None:
        """The dict contains ``status`` and ``checks`` keys."""
        report = HealthReport(
            overall_status="ready",
            checks=[
                CheckResult("database", "ok", "up"),
                CheckResult("open_meteo", "ok", "up"),
            ],
        )
        d = report.to_dict()
        assert "status" in d
        assert "checks" in d
        assert d["status"] == "ready"
        assert set(d["checks"].keys()) == {"database", "open_meteo"}
        assert d["checks"]["database"]["status"] == "ok"
        assert d["checks"]["database"]["detail"] == "up"

    def test_json_serializable(self) -> None:
        """`to_dict` output can be round-tripped through JSON."""
        report = HealthReport(
            overall_status="unhealthy",
            checks=[
                CheckResult("database", "fail", "down", latency_ms=12.345),
                CheckResult("open_meteo", "ok", "up", latency_ms=234.0),
            ],
        )
        d = report.to_dict()
        raw = json.dumps(d)
        parsed: dict[str, Any] = json.loads(raw)
        assert parsed["status"] == "unhealthy"
        assert parsed["checks"]["database"]["status"] == "fail"


# ---------------------------------------------------------------------------
# scripts/health.py entry point
# ---------------------------------------------------------------------------


class TestHealthScript:
    """Tests for the standalone ``scripts/health.py`` script."""

    def test_exit_code_zero_when_ready(self, capsys: pytest.CaptureFixture[str]) -> None:
        """Script exits 0 when overall status is ``ready``."""
        report = HealthReport(
            overall_status="ready",
            checks=[_ok("database"), _ok("open_meteo"), _ok("clob_api")],
        )
        with patch("scripts.health.run_all_checks", return_value=report):
            from scripts.health import main

            code = main()

        assert code == 0
        captured = capsys.readouterr()
        parsed = json.loads(captured.out)
        assert parsed["status"] == "ready"

    def test_exit_code_zero_when_degraded(self, capsys: pytest.CaptureFixture[str]) -> None:
        """Script exits 0 when overall status is ``degraded``."""
        report = HealthReport(
            overall_status="degraded",
            checks=[_ok("database"), _ok("open_meteo"), _ok("clob_api")],
        )
        with patch("scripts.health.run_all_checks", return_value=report):
            from scripts.health import main

            code = main()

        assert code == 0
        captured = capsys.readouterr()
        parsed = json.loads(captured.out)
        assert parsed["status"] == "degraded"

    def test_exit_code_one_when_unhealthy(self, capsys: pytest.CaptureFixture[str]) -> None:
        """Script exits 1 when overall status is ``unhealthy``."""
        report = HealthReport(
            overall_status="unhealthy",
            checks=[_fail("database"), _ok("open_meteo"), _ok("clob_api")],
        )
        with patch("scripts.health.run_all_checks", return_value=report):
            from scripts.health import main

            code = main()

        assert code == 1
        captured = capsys.readouterr()
        parsed = json.loads(captured.out)
        assert parsed["status"] == "unhealthy"


# ---------------------------------------------------------------------------
# Factory helpers for test data
# ---------------------------------------------------------------------------


def _ok(name: str) -> CheckResult:
    """Return a passing :class:`CheckResult` for *name*."""
    return CheckResult(name=name, status="ok", detail="up")


def _fail(name: str) -> CheckResult:
    """Return a failing :class:`CheckResult` for *name*."""
    return CheckResult(name=name, status="fail", detail="down")
