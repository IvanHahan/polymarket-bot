"""Trader layer — CLOB client, position sizing, and price monitoring."""

from weather_forecast.trader.clob import (
    ClobClientWrapper,
    OrderValidationError,
    WalletNotConfiguredError,
)
from weather_forecast.trader.service import (
    ExitSignal,
    PositionWatch,
    PriceMonitorService,
)

__all__ = [
    "ClobClientWrapper",
    "ExitSignal",
    "OrderValidationError",
    "PositionWatch",
    "PriceMonitorService",
    "WalletNotConfiguredError",
]
