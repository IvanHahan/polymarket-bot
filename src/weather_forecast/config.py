from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal

import yaml
from dotenv import load_dotenv
from pydantic import BaseModel, Field
from pydantic_settings import BaseSettings, SettingsConfigDict

from weather_forecast.fetcher.noaa import NoaaClientConfig
from weather_forecast.fetcher.open_meteo import OpenMeteoClientConfig
from weather_forecast.services.operator_bot_config import OperatorBotConfig
from weather_forecast.services.position_monitor import PriceMonitorConfig
from weather_forecast.services.position_resolver import ResolverConfig
from weather_forecast.services.trading_service import TradingServiceConfig
from weather_forecast.strategies.weather_strategy import WeatherStrategyConfig
from weather_forecast.trader.clob import ClobClientConfig

# Load .env file if present (lowest priority among env sources)
load_dotenv()


# ---------------------------------------------------------------------------
# Paths
# ---------------------------------------------------------------------------

_PROJECT_ROOT = Path(__file__).resolve().parents[2]
_CONFIG_DIR = _PROJECT_ROOT / "config"
_DEFAULT_YAML_PATH = _CONFIG_DIR / "default.yaml"


# ---------------------------------------------------------------------------
# YAML helpers
# ---------------------------------------------------------------------------


def _load_yaml(path: Path) -> dict[str, Any]:
    """Load a YAML file and return its contents as a dict.

    Args:
        path: Path to the YAML file.

    Returns:
        Parsed YAML content.

    Raises:
        FileNotFoundError: If the file does not exist.
        yaml.YAMLError: If the file cannot be parsed.
    """
    with open(path, encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


# ---------------------------------------------------------------------------
# Sub-models
# ---------------------------------------------------------------------------


class ScheduleConfig(BaseModel):
    """Schedule parameter sub-config."""

    frequency_hours: int = Field(ge=1, le=24, default=1)
    pipeline_delay_minutes: int = Field(ge=0, default=15)


class CityDiscoveryConfig(BaseModel):
    """City discovery job tuning (ADR-015)."""

    max_cities: int = Field(default=20, gt=0, le=200)
    min_event_liquidity: float = Field(default=0.0, ge=0.0)
    historical_days: int = Field(default=60, gt=0, le=365)
    gamma_fetch_limit: int = Field(default=200, gt=0, le=500)


class OperatorConfig(BaseModel):
    """Operator interface configuration (Telegram bot, T-043).

    The bot is always enabled when the process is running; to disable
    it, simply don't deploy the process.

    Env vars (highest priority; ``__`` is the pydantic-settings nested
    delimiter and matches the project's existing convention — see
    ``TRADING__MIN_EDGE`` etc.):

        OPERATOR__TELEGRAM_BOT_TOKEN     — bot token from @BotFather
        OPERATOR__TELEGRAM_CHAT_ID         — single Telegram chat ID permitted
                                            to use the bot (e.g. ``"123"``)

    The bot token and chat id are never defaulted (they must be set
    explicitly in the environment or a private YAML override).
    """

    telegram_bot_token: str | None = None
    telegram_chat_id: int | None = None


# ---------------------------------------------------------------------------
# Settings (environment + YAML)
# ---------------------------------------------------------------------------


class Settings(BaseSettings):
    """Application settings loaded from environment variables and YAML files.

    Precedence (highest to lowest):
        1. Environment variables
        2. .env file (loaded via python-dotenv)
        3. config/default.yaml
    """

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        env_nested_delimiter="__",
        extra="ignore",
    )

    # CLOB client configuration. The dedicated config for
    # :class:`ClobClientWrapper`; ``Settings`` does not duplicate
    # any of its fields. Override via the ``clob:`` section of
    # ``config/default.yaml`` or via the standard env vars
    # (POLYMARKET_PRIVATE_KEY, POLYGON_RPC_URL, DRY_RUN, ...).
    clob: ClobClientConfig = Field(default_factory=ClobClientConfig)

    # Fetcher clients. Both wrap an in-memory ForecastCache and are
    # constructed once in start_scheduler(); no per-call threading
    # required. Override TTL/timeout/retry knobs via the matching
    # ``open_meteo:`` / ``noaa:`` sections of ``config/default.yaml``
    # or the standard OPEN_METEO__* / NOAA__* env vars.
    open_meteo: OpenMeteoClientConfig = Field(default_factory=OpenMeteoClientConfig)
    noaa: NoaaClientConfig = Field(default_factory=NoaaClientConfig)

    # Database
    database_url: str = Field(default="sqlite:///data/trades.db")

    # Redis (PnL cache + position lock). The default points at a
    # local redis; the docker-compose stack overrides this to
    # ``redis://redis:6379/0`` so the bot and redis share the
    # compose network.
    redis_url: str = Field(default="redis://localhost:6379/0")

    # Logging
    log_level: Literal["DEBUG", "INFO", "WARN", "ERROR"] = "INFO"
    log_format: Literal["json", "text"] = "json"

    # Schedule
    schedule: ScheduleConfig = Field(default_factory=ScheduleConfig)

    # Operator interface (Telegram bot, T-043; see ADR-006)
    operator_bot: OperatorBotConfig = Field(default_factory=OperatorBotConfig)
    trading: TradingServiceConfig = Field(default_factory=TradingServiceConfig)
    weather_strategy: WeatherStrategyConfig = Field(default_factory=WeatherStrategyConfig)
    position_monitor: PriceMonitorConfig = Field(default_factory=PriceMonitorConfig)
    position_resolver: ResolverConfig = Field(default_factory=ResolverConfig)
    city_discovery: CityDiscoveryConfig = Field(default_factory=CityDiscoveryConfig)

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: Any,
        env_settings: Any,
        dotenv_settings: Any,
        file_secret_settings: Any,
    ) -> tuple[Any, ...]:
        """Customise settings sources to include YAML files.

        Precedence (highest to lowest):
            1. init_settings (constructor kwargs)
            2. env_settings (environment variables)
            3. dotenv_settings (.env file)
            4. yaml_settings (config/default.yaml)
        """
        yaml_settings = _YamlConfigSource(_DEFAULT_YAML_PATH)
        return (
            init_settings,
            env_settings,
            dotenv_settings,
            yaml_settings,
            file_secret_settings,
        )


class _YamlConfigSource:
    """Pydantic-settings source that reads from a YAML file."""

    def __init__(self, path: Path) -> None:
        self._path = path

    def __call__(self) -> dict[str, Any]:
        if not self._path.exists():
            return {}
        data = _load_yaml(self._path)
        # Flatten nested dicts so pydantic-settings can map them
        return data


# ---------------------------------------------------------------------------
# Singleton accessors
# ---------------------------------------------------------------------------


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return the cached Settings instance.

    Settings are loaded once and cached for the lifetime of the process.

    Returns:
        Fully validated Settings instance.

    Raises:
        pydantic.ValidationError: If required environment variables are missing
            or config values are invalid.
    """
    return Settings()


# ---------------------------------------------------------------------------
# Fail-fast validation on import
# ---------------------------------------------------------------------------

# Validate settings immediately on module import so that configuration
# errors surface at startup rather than mid-pipeline. We guard this so
# tests can patch environment variables before import. City validation
# lives in :mod:`weather_forecast.jobs.bias_recalculation` (the city
# registry) and runs lazily on first lookup.
if os.environ.get("_WEATHER_BOT_SKIP_IMPORT_VALIDATION") != "1":
    _settings = get_settings()
