"""Operator interface for the weather forecast trading bot.

UI-agnostic business logic for reading and acting on open positions.
Currently consumed by the Telegram bot (T-043); designed to be reusable
from a future CLI or web surface without change.

Layer responsibilities:
    - This package reads and writes the ``positions`` and ``trades``
      tables, and talks to the CLOB client for live order submission.
    - It does NOT know about Telegram, keyboards, or HTTP — that lives
      in :mod:`weather_forecast.operator_bot`.

See ADR-006 for the binding architectural decision.
"""

from weather_forecast.operator.models import (
    CloseResult,
    CloseResults,
    PositionView,
)
from weather_forecast.operator.service import OperatorService

__all__ = [
    "CloseResult",
    "CloseResults",
    "OperatorService",
    "PositionView",
]
