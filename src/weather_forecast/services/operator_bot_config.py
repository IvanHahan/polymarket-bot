"""Configuration for the Telegram operator bot service."""

from __future__ import annotations

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class OperatorBotConfig(BaseSettings):
    """Configuration for the Telegram operator bot service.

    Attributes:
        telegram_bot_token: Bot token from @BotFather.
        telegram_chat_id: Single Telegram chat ID permitted to use
            the bot.
        price_target_delta: Price improvement threshold for
            profitable-position exit (passed through to
            :class:`OperatorService`).
    """

    model_config = SettingsConfigDict(extra="ignore", env_prefix="OPERATOR_BOT__")

    telegram_bot_token: str | None = None
    telegram_chat_id: int | None = None
    price_target_delta: float = Field(default=0.20, ge=0.0, le=1.0)


__all__ = ["OperatorBotConfig"]
