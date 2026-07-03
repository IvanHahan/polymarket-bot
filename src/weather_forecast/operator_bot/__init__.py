"""Telegram bot for the operator interface (T-043).

Layer responsibilities:
    - Translate Telegram ``Update`` objects into calls to
      :class:`weather_forecast.operator.OperatorService`.
    - Render positions and close results as MarkdownV2 text with
      inline keyboards.
    - Enforce the chat-id allowlist via an :class:`AuthMiddleware`.

This package **does not** contain business logic — that lives in
:mod:`weather_forecast.operator`. Keeping the two separate means a
future operator surface (CLI, web) can reuse the same service
without going through Telegram.

See ADR-007 for the current binding architectural decision (the bot runs
in-process with the scheduler); ADR-006 (separate service) is superseded.
"""

from weather_forecast.operator_bot.bot import OperatorBot, build_dispatcher
from weather_forecast.operator_bot.service import OperatorBotService

__all__ = ["OperatorBot", "OperatorBotService", "build_dispatcher"]
