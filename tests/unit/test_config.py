from __future__ import annotations

import os
from pathlib import Path

import pytest
from pydantic import ValidationError

# Prevent fail-fast validation on import so tests control the environment
os.environ["_WEATHER_BOT_SKIP_IMPORT_VALIDATION"] = "1"

from weather_forecast.config import (
    Settings,
    _load_yaml,
    get_settings,
)
from weather_forecast.jobs.job import JobScheduleConfig

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _clear_caches():
    """Clear singleton caches before each test."""
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.fixture
def valid_env_vars(monkeypatch: pytest.MonkeyPatch) -> None:
    """Set required environment variables to valid values."""
    monkeypatch.setenv("POLYMARKET_PRIVATE_KEY", "0x" + "ab" * 32)
    monkeypatch.setenv("POLYGON_RPC_URL", "https://polygon-rpc.com")


@pytest.fixture
def temp_yaml(tmp_path: Path) -> Path:
    """Return a temporary YAML file path."""
    return tmp_path / "test.yaml"


# ---------------------------------------------------------------------------
# YAML loading
# ---------------------------------------------------------------------------


class TestLoadYaml:
    """Tests for _load_yaml helper."""

    def test_loads_valid_yaml(self, temp_yaml: Path) -> None:
        """_load_yaml parses a simple YAML file."""
        temp_yaml.write_text("foo: 1\nbar: hello\n")
        result = _load_yaml(temp_yaml)
        assert result == {"foo": 1, "bar": "hello"}

    def test_loads_nested_yaml(self, temp_yaml: Path) -> None:
        """_load_yaml handles nested structures."""
        temp_yaml.write_text("trading:\n  min_edge: 0.1\n")
        result = _load_yaml(temp_yaml)
        assert result == {"trading": {"min_edge": 0.1}}

    def test_file_not_found(self, tmp_path: Path) -> None:
        """_load_yaml raises FileNotFoundError for missing files."""
        with pytest.raises(FileNotFoundError):
            _load_yaml(tmp_path / "nonexistent.yaml")

    def test_empty_file_returns_empty_dict(self, temp_yaml: Path) -> None:
        """_load_yaml returns empty dict for empty file."""
        temp_yaml.write_text("")
        result = _load_yaml(temp_yaml)
        assert result == {}


# ---------------------------------------------------------------------------
# Sub-model validation
# ---------------------------------------------------------------------------


# NOTE: TestTradingConfig was removed when ``TradingConfig`` was renamed
# to ``TradingServiceConfig`` (and its fields were split between the
# service config and the trading defaults loaded from YAML). A fresh
# test for ``TradingServiceConfig`` is a separate cleanup item; see
# docs/handoff.md for the open follow-up.
#
# TestModelsConfig / TestEnsembleConfig / TestOrdersConfig were removed
# when those sub-configs were deleted — model weights, ensemble bounds,
# and order policy now live on WeatherStrategyConfig / ClobClientConfig
# directly. See test_weather_strategy.py and test_clob.py.
#
# TestCityConfig / TestCitiesConfig / TestCitiesYamlIntegration were
# moved to test_city_registry.py when ``weather_forecast.cities`` was
# renamed to ``weather_forecast.city_registry`` and the registry became
# a standalone service entity.


class TestJobScheduleConfig:
    """Tests for JobScheduleConfig validation."""

    def test_defaults(self) -> None:
        """Default schedule values are correct."""
        cfg = JobScheduleConfig()
        assert cfg.frequency_hours == 1
        assert cfg.delay_minutes == 0
        assert cfg.start_hour == 0

    def test_to_schedule_hourly(self) -> None:
        cfg = JobScheduleConfig(frequency_hours=1, delay_minutes=15)
        assert cfg.to_schedule().trigger_times == [(h, 15) for h in range(24)]

    def test_to_schedule_daily_at_three(self) -> None:
        cfg = JobScheduleConfig(frequency_hours=24, delay_minutes=0, start_hour=3)
        assert cfg.to_schedule().trigger_times == [(3, 0)]

    def test_frequency_out_of_range(self) -> None:
        """Frequency outside 1-24 is rejected."""
        with pytest.raises(ValidationError):
            JobScheduleConfig(frequency_hours=0)
        with pytest.raises(ValidationError):
            JobScheduleConfig(frequency_hours=25)

    def test_negative_delay(self) -> None:
        """Negative delay_minutes is rejected."""
        with pytest.raises(ValidationError):
            JobScheduleConfig(delay_minutes=-5)


class TestMicroBetsConfig:
    """Tests removed — MicroBetsConfig was deleted in the city-registry
    refactor. The "micro-bet rules" were specced in
    ``config/default.yaml`` but never implemented; ``Settings`` no
    longer carries a ``micro_bets`` field.
    """


class TestExitConfig:
    """Tests removed — ExitConfig was deleted in the city-registry
    refactor. The exit thresholds live on ``PositionMonitorConfig``
    (via ``Settings.position_monitor``), which is the only runtime
    consumer.
    """


# ---------------------------------------------------------------------------
# Settings (full integration)
# ---------------------------------------------------------------------------


class TestSettings:
    """Tests for the top-level Settings model."""

    def test_private_key_optional_in_dry_run(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """POLYMARKET_PRIVATE_KEY is optional when DRY_RUN is true (default)."""
        monkeypatch.delenv("POLYMARKET_PRIVATE_KEY", raising=False)
        monkeypatch.delenv("DRY_RUN", raising=False)
        settings = Settings()
        assert settings.clob.polymarket_private_key is None
        assert settings.clob.dry_run is True

    def test_private_key_required_in_live_mode(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Missing POLYMARKET_PRIVATE_KEY with DRY_RUN=false is allowed at the
        Settings level — the runtime ClobClientWrapper raises WalletNotConfiguredError."""
        monkeypatch.delenv("POLYMARKET_PRIVATE_KEY", raising=False)
        monkeypatch.setenv("DRY_RUN", "false")
        settings = Settings()
        assert settings.clob.polymarket_private_key is None
        assert settings.clob.dry_run is False

    def test_all_required_vars_present(self, valid_env_vars: None) -> None:
        """Settings loads successfully when all required env vars are present."""
        settings = Settings()
        assert settings.clob.polymarket_private_key == "0x" + "ab" * 32
        assert settings.clob.polygon_rpc_url == "https://polygon-rpc.com"

    def test_env_override_defaults(
        self, valid_env_vars: None, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Environment variables override YAML defaults."""
        monkeypatch.setenv("DRY_RUN", "false")
        monkeypatch.setenv("LOG_LEVEL", "DEBUG")
        monkeypatch.setenv("DATABASE_URL", "postgresql://localhost/db")
        settings = Settings()
        assert settings.clob.dry_run is False
        assert settings.log_level == "DEBUG"
        assert settings.database_url == "postgresql://localhost/db"

    def test_log_level_literal(self, valid_env_vars: None, monkeypatch: pytest.MonkeyPatch) -> None:
        """Invalid log level is rejected."""
        monkeypatch.setenv("LOG_LEVEL", "VERBOSE")
        with pytest.raises(ValidationError):
            Settings()

    def test_log_format_literal(
        self, valid_env_vars: None, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Invalid log format is rejected."""
        monkeypatch.setenv("LOG_FORMAT", "xml")
        with pytest.raises(ValidationError):
            Settings()

    def test_trading_from_env(self, valid_env_vars: None, monkeypatch: pytest.MonkeyPatch) -> None:
        """Trading sub-fields can be set via nested env vars."""
        monkeypatch.setenv("TRADING__MIN_EDGE", "0.12")
        monkeypatch.setenv("TRADING__POSITION_BUDGET", "75.0")
        settings = Settings()
        assert settings.trading.min_edge == 0.12
        assert settings.trading.position_budget == 75.0

    def test_caching(self, valid_env_vars: None) -> None:
        """get_settings returns the same cached instance."""
        s1 = get_settings()
        s2 = get_settings()
        assert s1 is s2


# ---------------------------------------------------------------------------
# YAML default config integration
# ---------------------------------------------------------------------------


class TestDefaultYamlIntegration:
    """Tests that verify loading from the real default.yaml."""

    def test_default_yaml_loads(self, valid_env_vars: None) -> None:
        """Settings loads successfully with the real default.yaml."""
        settings = Settings()
        assert settings.trading.min_edge == 0.10
        assert settings.trading.kelly_fraction == 0.25
        assert settings.trading.position_budget == 20.0
        assert settings.trading.fees.default == 0.05
        assert settings.trading.fees.by_category["weather"] == 0.05
        assert settings.weather_strategy.min_edge == 0.05
        assert settings.weather_strategy.min_side_price == 0.55
        assert settings.weather_strategy.max_signals_per_run == 5
        assert settings.weather_strategy.allowed_sides == ["BUY_NO", "BUY_YES"]
        assert settings.weather_strategy.city_denylist == [
            "ankara",
            "seoul",
            "dallas",
            "atlanta",
        ]
        assert settings.weather_strategy.trade_high_temp_only is False
        assert settings.weather_strategy.skip_fahrenheit_range is False
        assert settings.weather_strategy.gamma_fetch_limit == 500
        assert settings.weather_strategy.forecast_days == 14
        assert settings.weather_strategy.min_recent_trade_usdc == 5.0
        assert settings.city_discovery.max_cities == 50
        assert settings.city_discovery.gamma_fetch_limit == 500
        assert settings.weather_strategy.schedule.frequency_hours == 1
        assert settings.weather_strategy.schedule.delay_minutes == 15
        assert settings.city_discovery.schedule.frequency_hours == 1
        assert settings.city_discovery.schedule.delay_minutes == 0
        assert settings.clob.default_type == "FOK"
        assert settings.clob.types_allowed == []  # env / class default; YAML has no `clob:` section
        assert settings.position_monitor.price_target_delta == 0.20
        assert settings.position_monitor.hold_to_resolution is True


# ---------------------------------------------------------------------------
# OperatorConfig
# ---------------------------------------------------------------------------

# NOTE: TestOperatorConfig was removed when the operator sub-config was
# extracted from ``weather_forecast.config`` to
# ``weather_forecast.services.operator_bot_config.OperatorBotConfig``
# (the field on Settings is now ``operator_bot``, not ``operator``).
# A fresh test for ``OperatorBotConfig`` is a separate cleanup item;
# see docs/handoff.md for the open follow-up.
