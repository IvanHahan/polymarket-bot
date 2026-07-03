from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal

import yaml
from dotenv import load_dotenv
from pydantic import BaseModel, Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# Load .env file if present (lowest priority among env sources)
load_dotenv()


# ---------------------------------------------------------------------------
# Paths
# ---------------------------------------------------------------------------

_PROJECT_ROOT = Path(__file__).resolve().parents[2]
_CONFIG_DIR = _PROJECT_ROOT / "config"
_DEFAULT_YAML_PATH = _CONFIG_DIR / "default.yaml"
_CITIES_YAML_PATH = _CONFIG_DIR / "cities.yaml"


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


class StationConfig(BaseModel):
    """NOAA station metadata for a city."""

    icao: str = Field(min_length=1)
    name: str = Field(min_length=1)
    id: str = Field(min_length=1)


class CityConfig(BaseModel):
    """Configuration for a single city."""

    name: str = Field(min_length=1)
    lat: float = Field(ge=-90.0, le=90.0)
    lon: float = Field(ge=-180.0, le=180.0)
    station: StationConfig
    active: bool


class TradingConfig(BaseModel):
    """Trading parameter sub-config."""

    min_edge: float = Field(ge=0.0, le=1.0, default=0.08)
    kelly_fraction: float = Field(ge=0.0, le=1.0, default=0.25)
    max_position_size: float = Field(gt=0.0, default=5.0)
    max_daily_exposure: float = Field(gt=0.0, default=50.0)
    min_liquidity: float = Field(gt=0.0, default=500.0)


class ScheduleConfig(BaseModel):
    """Schedule parameter sub-config."""

    model_update_hours: list[int] = Field(default_factory=lambda: [0, 6, 12, 18])
    pipeline_delay_minutes: int = Field(ge=0, default=15)

    @field_validator("model_update_hours", mode="after")
    @classmethod
    def _validate_hours(cls, v: list[int]) -> list[int]:
        for h in v:
            if not 0 <= h <= 23:
                raise ValueError(f"Hour {h} is out of range 0-23")
        return v


class ModelsConfig(BaseModel):
    """Forecast model weights sub-config."""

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
    """Ensemble parameter sub-config."""

    max_std: float = Field(gt=0.0, default=2.0)


class OrdersConfig(BaseModel):
    """Order configuration sub-config."""

    default_type: str = Field(min_length=1, default="GTC")
    types_allowed: list[str] = Field(default_factory=list)


class MicroBetsConfig(BaseModel):
    """Micro-bet rules sub-config."""

    enabled: bool = False
    buy_yes_max_price: float = Field(ge=0.0, le=1.0, default=0.15)
    buy_no_min_price: float = Field(ge=0.0, le=1.0, default=0.45)
    max_size: float = Field(gt=0.0, default=3.0)


class ExitConfig(BaseModel):
    """Exit rules sub-config."""

    price_target_delta: float = Field(ge=0.0, le=1.0, default=0.20)
    hold_to_resolution: bool = True


class OperatorConfig(BaseModel):
    """Operator interface configuration (Telegram bot, T-043).

    The bot is off by default. To enable it, set ``OPERATOR__ENABLED=true``
    in the environment (or ``.env``) **and** provide both the bot token
    and at least one allowed chat id — the entry-point script raises a
    clear error if any of these is missing when ``enabled`` is true.

    Env vars (highest priority; ``__`` is the pydantic-settings nested
    delimiter and matches the project's existing convention — see
    ``TRADING__MIN_EDGE`` etc.):

        OPERATOR__ENABLED                — "true" to enable the operator-bot
        OPERATOR__TELEGRAM_BOT_TOKEN     — bot token from @BotFather
        OPERATOR__TELEGRAM_ALLOWED_CHAT_IDS
                                          — JSON list of Telegram chat IDs
                                            permitted to use the bot
                                            (e.g. ``"[123,456,789]"``)

    YAML (``config/default.yaml``) defaults to ``enabled: false``; the
    bot token and chat ids are never defaulted (they must be set
    explicitly in the environment or a private YAML override).
    """

    enabled: bool = False
    telegram_bot_token: str | None = None
    # pydantic-settings JSON-decodes complex env values; the canonical
    # env form is therefore a JSON list (``"[123,456,789]"``), not CSV.
    # In YAML use a plain list (``telegram_allowed_chat_ids: [123, 456]``).
    telegram_allowed_chat_ids: list[int] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Settings (environment + YAML)
# ---------------------------------------------------------------------------


class Settings(BaseSettings):
    """Application settings loaded from environment variables and YAML files.

    Precedence (highest to lowest):
        1. Environment variables
        2. .env file (loaded via python-dotenv)
        3. config/default.yaml
        4. config/cities.yaml (city data only)
    """

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        env_nested_delimiter="__",
        extra="ignore",
    )

    # Polymarket
    polymarket_private_key: str | None = Field(default=None)
    polygon_rpc_url: str = Field(default="https://polygon-rpc.com")

    # Trading
    trading: TradingConfig = Field(default_factory=TradingConfig)

    # Mode
    dry_run: bool = True

    # Database
    database_url: str = Field(default="sqlite:///data/trades.db")

    # Logging
    log_level: Literal["DEBUG", "INFO", "WARN", "ERROR"] = "INFO"
    log_format: Literal["json", "text"] = "json"

    # Schedule
    schedule: ScheduleConfig = Field(default_factory=ScheduleConfig)

    # Models
    models: ModelsConfig = Field(default_factory=ModelsConfig)

    # Ensemble
    ensemble: EnsembleConfig = Field(default_factory=EnsembleConfig)

    # Orders
    orders: OrdersConfig = Field(default_factory=OrdersConfig)

    # Micro bets
    micro_bets: MicroBetsConfig = Field(default_factory=MicroBetsConfig)

    # Exit
    exit_: ExitConfig = Field(default_factory=ExitConfig, alias="exit")

    # Operator interface (Telegram bot, T-043; see ADR-006)
    operator: OperatorConfig = Field(default_factory=OperatorConfig)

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
# Cities config
# ---------------------------------------------------------------------------


class CitiesConfig(BaseModel):
    """Container for all city configurations."""

    cities: dict[str, CityConfig]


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


@lru_cache(maxsize=1)
def get_cities() -> dict[str, CityConfig]:
    """Return the cached city configurations.

    City configs are loaded from config/cities.yaml once and cached.

    Returns:
        Mapping of city_key -> CityConfig.

    Raises:
        FileNotFoundError: If config/cities.yaml does not exist.
        pydantic.ValidationError: If city data is invalid.
    """
    raw = _load_yaml(_CITIES_YAML_PATH)
    cfg = CitiesConfig.model_validate(raw)
    return cfg.cities


# ---------------------------------------------------------------------------
# Fail-fast validation on import
# ---------------------------------------------------------------------------

# Validate settings and cities immediately on module import so that
# configuration errors surface at startup rather than mid-pipeline.
# We guard this so tests can patch environment variables before import.
if os.environ.get("_WEATHER_BOT_SKIP_IMPORT_VALIDATION") != "1":
    _settings = get_settings()
    _cities = get_cities()
