from __future__ import annotations

import os
from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

# Prevent fail-fast validation on import so tests control the environment
os.environ["_WEATHER_BOT_SKIP_IMPORT_VALIDATION"] = "1"

from weather_forecast.config import (
    CityConfig,
    EnsembleConfig,
    ExitConfig,
    MicroBetsConfig,
    ModelsConfig,
    OperatorConfig,
    OrdersConfig,
    ScheduleConfig,
    Settings,
    StationConfig,
    TradingConfig,
    _load_yaml,
    get_cities,
    get_settings,
)

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _clear_caches():
    """Clear singleton caches before each test."""
    get_settings.cache_clear()
    get_cities.cache_clear()
    yield
    get_settings.cache_clear()
    get_cities.cache_clear()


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


class TestTradingConfig:
    """Tests for TradingConfig validation."""

    def test_defaults(self) -> None:
        """Default values match default.yaml."""
        cfg = TradingConfig()
        assert cfg.min_edge == 0.08
        assert cfg.kelly_fraction == 0.25
        assert cfg.max_position_size == 5.0
        assert cfg.max_daily_exposure == 50.0
        assert cfg.min_liquidity == 500.0

    def test_min_edge_bounds(self) -> None:
        """min_edge must be in [0, 1]."""
        with pytest.raises(ValidationError):
            TradingConfig(min_edge=-0.1)
        with pytest.raises(ValidationError):
            TradingConfig(min_edge=1.5)

    def test_kelly_fraction_bounds(self) -> None:
        """kelly_fraction must be in [0, 1]."""
        with pytest.raises(ValidationError):
            TradingConfig(kelly_fraction=-0.1)
        with pytest.raises(ValidationError):
            TradingConfig(kelly_fraction=1.5)

    def test_positive_fields(self) -> None:
        """max_position_size, max_daily_exposure, min_liquidity must be > 0."""
        with pytest.raises(ValidationError):
            TradingConfig(max_position_size=0)
        with pytest.raises(ValidationError):
            TradingConfig(max_daily_exposure=-1)
        with pytest.raises(ValidationError):
            TradingConfig(min_liquidity=0)


class TestScheduleConfig:
    """Tests for ScheduleConfig validation."""

    def test_defaults(self) -> None:
        """Default schedule values are correct."""
        cfg = ScheduleConfig()
        assert cfg.model_update_hours == [0, 6, 12, 18]
        assert cfg.pipeline_delay_minutes == 15

    def test_invalid_hour(self) -> None:
        """Hours outside 0-23 are rejected."""
        with pytest.raises(ValidationError):
            ScheduleConfig(model_update_hours=[0, 25])

    def test_negative_hour(self) -> None:
        """Negative hours are rejected."""
        with pytest.raises(ValidationError):
            ScheduleConfig(model_update_hours=[-1, 6])

    def test_negative_delay(self) -> None:
        """Negative pipeline_delay_minutes is rejected."""
        with pytest.raises(ValidationError):
            ScheduleConfig(pipeline_delay_minutes=-5)


class TestModelsConfig:
    """Tests for ModelsConfig validation."""

    def test_valid_weights(self) -> None:
        """Weights summing to ~1.0 are accepted."""
        cfg = ModelsConfig(weights={"ecmwf": 0.4, "gfs": 0.35, "hrrr": 0.25})
        assert cfg.weights["ecmwf"] == 0.4

    def test_weights_must_sum_to_one(self) -> None:
        """Weights not summing to ~1.0 are rejected."""
        with pytest.raises(ValidationError):
            ModelsConfig(weights={"a": 0.5, "b": 0.3})

    def test_negative_weight(self) -> None:
        """Negative weights are rejected."""
        with pytest.raises(ValidationError):
            ModelsConfig(weights={"a": 1.0, "b": -0.1})

    def test_empty_weights_allowed(self) -> None:
        """Empty weights dict is allowed."""
        cfg = ModelsConfig(weights={})
        assert cfg.weights == {}


class TestEnsembleConfig:
    """Tests for EnsembleConfig validation."""

    def test_positive_max_std(self) -> None:
        """max_std must be > 0."""
        with pytest.raises(ValidationError):
            EnsembleConfig(max_std=0)
        with pytest.raises(ValidationError):
            EnsembleConfig(max_std=-1)


class TestOrdersConfig:
    """Tests for OrdersConfig validation."""

    def test_defaults(self) -> None:
        """Default order config values."""
        cfg = OrdersConfig()
        assert cfg.default_type == "GTC"
        assert cfg.types_allowed == []


class TestMicroBetsConfig:
    """Tests for MicroBetsConfig validation."""

    def test_defaults(self) -> None:
        """Default micro-bet config values."""
        cfg = MicroBetsConfig()
        assert cfg.enabled is False
        assert cfg.buy_yes_max_price == 0.15
        assert cfg.buy_no_min_price == 0.45
        assert cfg.max_size == 3.0

    def test_price_bounds(self) -> None:
        """Prices must be in [0, 1]."""
        with pytest.raises(ValidationError):
            MicroBetsConfig(buy_yes_max_price=1.5)
        with pytest.raises(ValidationError):
            MicroBetsConfig(buy_no_min_price=-0.1)

    def test_max_size_positive(self) -> None:
        """max_size must be > 0."""
        with pytest.raises(ValidationError):
            MicroBetsConfig(max_size=0)


class TestExitConfig:
    """Tests for ExitConfig validation."""

    def test_price_target_delta_bounds(self) -> None:
        """price_target_delta must be in [0, 1]."""
        with pytest.raises(ValidationError):
            ExitConfig(price_target_delta=-0.1)
        with pytest.raises(ValidationError):
            ExitConfig(price_target_delta=1.5)


class TestCityConfig:
    """Tests for CityConfig validation."""

    def test_valid_city(self) -> None:
        """A valid city config parses correctly."""
        city = CityConfig(
            name="London",
            lat=51.5074,
            lon=-0.1278,
            station=StationConfig(icao="EGLL", name="London Heathrow", id="037720099999"),
            active=True,
        )
        assert city.name == "London"
        assert city.lat == 51.5074
        assert city.lon == -0.1278
        assert city.active is True

    def test_latitude_bounds(self) -> None:
        """Latitude must be in [-90, 90]."""
        with pytest.raises(ValidationError):
            CityConfig(
                name="Bad",
                lat=91.0,
                lon=0.0,
                station=StationConfig(icao="X", name="X", id="1"),
                active=True,
            )
        with pytest.raises(ValidationError):
            CityConfig(
                name="Bad",
                lat=-91.0,
                lon=0.0,
                station=StationConfig(icao="X", name="X", id="1"),
                active=True,
            )

    def test_longitude_bounds(self) -> None:
        """Longitude must be in [-180, 180]."""
        with pytest.raises(ValidationError):
            CityConfig(
                name="Bad",
                lat=0.0,
                lon=181.0,
                station=StationConfig(icao="X", name="X", id="1"),
                active=True,
            )
        with pytest.raises(ValidationError):
            CityConfig(
                name="Bad",
                lat=0.0,
                lon=-181.0,
                station=StationConfig(icao="X", name="X", id="1"),
                active=True,
            )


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
        assert settings.polymarket_private_key is None
        assert settings.dry_run is True

    def test_private_key_required_in_live_mode(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Missing POLYMARKET_PRIVATE_KEY with DRY_RUN=false is allowed at the
        Settings level — the runtime ClobClientWrapper raises WalletNotConfiguredError."""
        monkeypatch.delenv("POLYMARKET_PRIVATE_KEY", raising=False)
        monkeypatch.setenv("DRY_RUN", "false")
        settings = Settings()
        assert settings.polymarket_private_key is None
        assert settings.dry_run is False

    def test_all_required_vars_present(self, valid_env_vars: None) -> None:
        """Settings loads successfully when all required env vars are present."""
        settings = Settings()
        assert settings.polymarket_private_key == "0x" + "ab" * 32
        assert settings.polygon_rpc_url == "https://polygon-rpc.com"

    def test_env_override_defaults(
        self, valid_env_vars: None, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Environment variables override YAML defaults."""
        monkeypatch.setenv("DRY_RUN", "false")
        monkeypatch.setenv("LOG_LEVEL", "DEBUG")
        monkeypatch.setenv("DATABASE_URL", "postgresql://localhost/db")
        settings = Settings()
        assert settings.dry_run is False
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
        monkeypatch.setenv("TRADING__MAX_POSITION_SIZE", "10.0")
        settings = Settings()
        assert settings.trading.min_edge == 0.12
        assert settings.trading.max_position_size == 10.0

    def test_caching(self, valid_env_vars: None) -> None:
        """get_settings returns the same cached instance."""
        s1 = get_settings()
        s2 = get_settings()
        assert s1 is s2


# ---------------------------------------------------------------------------
# Cities config
# ---------------------------------------------------------------------------


class TestCitiesConfig:
    """Tests for city configuration loading."""

    def test_load_from_yaml_file(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """get_cities loads and validates cities from a YAML file."""
        cities_file = tmp_path / "cities.yaml"
        cities_file.write_text(
            yaml.safe_dump(
                {
                    "cities": {
                        "test_city": {
                            "name": "Test City",
                            "lat": 40.0,
                            "lon": -74.0,
                            "station": {
                                "icao": "KTEST",
                                "name": "Test Station",
                                "id": "12345678901",
                            },
                            "active": True,
                        }
                    }
                }
            )
        )
        monkeypatch.setattr(
            "weather_forecast.config._CITIES_YAML_PATH",
            cities_file,
        )
        get_cities.cache_clear()
        cities = get_cities()
        assert "test_city" in cities
        assert cities["test_city"].name == "Test City"
        assert cities["test_city"].lat == 40.0
        assert cities["test_city"].station.icao == "KTEST"

    def test_invalid_city_data(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """Invalid city data raises ValidationError."""
        cities_file = tmp_path / "cities.yaml"
        cities_file.write_text(
            yaml.safe_dump(
                {
                    "cities": {
                        "bad_city": {
                            "name": "Bad",
                            "lat": 999.0,
                            "lon": 0.0,
                            "station": {"icao": "X", "name": "X", "id": "1"},
                            "active": True,
                        }
                    }
                }
            )
        )
        monkeypatch.setattr(
            "weather_forecast.config._CITIES_YAML_PATH",
            cities_file,
        )
        get_cities.cache_clear()
        with pytest.raises(ValidationError):
            get_cities()

    def test_caching(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """get_cities returns the same cached instance."""
        cities_file = tmp_path / "cities.yaml"
        cities_file.write_text(
            yaml.safe_dump(
                {
                    "cities": {
                        "city1": {
                            "name": "City One",
                            "lat": 40.0,
                            "lon": -74.0,
                            "station": {"icao": "K1", "name": "S1", "id": "1"},
                            "active": True,
                        }
                    }
                }
            )
        )
        monkeypatch.setattr(
            "weather_forecast.config._CITIES_YAML_PATH",
            cities_file,
        )
        get_cities.cache_clear()
        c1 = get_cities()
        c2 = get_cities()
        assert c1 is c2

    def test_file_not_found(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Missing cities.yaml raises FileNotFoundError."""
        monkeypatch.setattr(
            "weather_forecast.config._CITIES_YAML_PATH",
            Path("/nonexistent/cities.yaml"),
        )
        get_cities.cache_clear()
        with pytest.raises(FileNotFoundError):
            get_cities()


# ---------------------------------------------------------------------------
# YAML default config integration
# ---------------------------------------------------------------------------


class TestDefaultYamlIntegration:
    """Tests that verify loading from the real default.yaml."""

    def test_default_yaml_loads(self, valid_env_vars: None) -> None:
        """Settings loads successfully with the real default.yaml."""
        settings = Settings()
        assert settings.trading.min_edge == 0.08
        assert settings.trading.kelly_fraction == 0.25
        assert settings.schedule.model_update_hours == [0, 6, 12, 18]
        assert settings.schedule.pipeline_delay_minutes == 15
        assert settings.models.weights["ecmwf"] == 0.4
        assert settings.ensemble.max_std == 2.0
        assert settings.orders.default_type == "GTC"
        assert settings.orders.types_allowed == ["GTC", "GTD", "FOK", "IOC"]
        assert settings.micro_bets.enabled is False
        assert settings.exit_.price_target_delta == 0.20
        assert settings.exit_.hold_to_resolution is True


class TestCitiesYamlIntegration:
    """Tests that verify loading from the real cities.yaml."""

    def test_real_cities_load(self) -> None:
        """get_cities loads the real cities.yaml successfully."""
        get_cities.cache_clear()
        cities = get_cities()
        assert "london" in cities
        assert "new_york" in cities
        assert "tokyo" in cities
        assert cities["london"].name == "London"
        assert cities["london"].lat == 51.5074
        assert cities["london"].station.icao == "EGLL"
        assert cities["london"].active is True


# ---------------------------------------------------------------------------
# OperatorConfig
# ---------------------------------------------------------------------------


class TestOperatorConfig:
    """Tests for the operator interface configuration (T-041, T-043)."""

    def test_defaults(self) -> None:
        """Defaults: disabled, no token, empty chat-ids allowlist."""
        cfg = OperatorConfig()
        assert cfg.enabled is False
        assert cfg.telegram_bot_token is None
        assert cfg.telegram_allowed_chat_ids == []

    def test_settings_includes_operator(self, valid_env_vars: None) -> None:
        """Settings has an `operator` sub-config with OperatorConfig defaults."""
        settings = Settings()
        assert isinstance(settings.operator, OperatorConfig)
        assert settings.operator.enabled is False
        assert settings.operator.telegram_bot_token is None
        assert settings.operator.telegram_allowed_chat_ids == []

    def test_settings_operator_from_env(
        self, valid_env_vars: None, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """OPERATOR__* env vars populate the operator sub-config.

        Note: ``telegram_allowed_chat_ids`` is a complex env value, so the
        canonical env form is a JSON list (pydantic-settings default), not CSV.
        """
        monkeypatch.setenv("OPERATOR__ENABLED", "true")
        monkeypatch.setenv("OPERATOR__TELEGRAM_BOT_TOKEN", "test-token-from-env")
        monkeypatch.setenv(
            "OPERATOR__TELEGRAM_ALLOWED_CHAT_IDS", "[123, 456, 789]"
        )
        settings = Settings()
        assert settings.operator.enabled is True
        assert settings.operator.telegram_bot_token == "test-token-from-env"
        assert settings.operator.telegram_allowed_chat_ids == [123, 456, 789]
        # Items are real ints (not strings) so the bot can compare against
        # ``update.effective_chat.id`` directly.
        assert all(isinstance(i, int) for i in settings.operator.telegram_allowed_chat_ids)

    def test_chat_ids_reject_non_int(self) -> None:
        """Non-integer chat ids raise ValidationError (fail fast at startup)."""
        with pytest.raises(ValidationError):
            OperatorConfig(telegram_allowed_chat_ids=[1.5, 2.0])  # type: ignore[list-item]

    def test_chat_ids_accept_yaml_list(
        self, valid_env_vars: None, temp_yaml: Path
    ) -> None:
        """YAML list form binds cleanly (no JSON decode needed)."""
        # The default.yaml path is fixed; this test only verifies the
        # Pydantic model accepts a list-of-int directly.
        cfg = OperatorConfig(telegram_allowed_chat_ids=[1, 2, 3])
        assert cfg.telegram_allowed_chat_ids == [1, 2, 3]
