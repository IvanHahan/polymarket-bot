"""Telegram bot handlers for the operator interface.

Each module exposes a ``build_*_router()`` factory that returns a
fresh :class:`aiogram.Router`. Factories (not module-level singletons)
are the only way to keep ``build_dispatcher`` idempotent: aiogram
raises ``RuntimeError`` if a router is attached to two dispatchers.

Routers are registered on the dispatcher in this order:
    1. ``start`` — /start, /help
    2. ``positions`` — /positions command + the ``list`` callback
    3. ``statistics`` — P&L statistics view (PnL / unrealized /
       realized profit / realized loss)
    4. ``scheduler`` — Status submenu + scheduler pause/resume/run-now
    5. ``services`` — Services status view (read-only ServiceRegistry snapshot)
    6. ``close`` — single + batch close actions, with FSM confirmation

Each handler is wrapped in a try/except at the dispatcher level
(see :mod:`weather_forecast.operator_bot.bot`) so an unhandled
exception in one handler doesn't crash the bot.
"""

from weather_forecast.operator_bot.handlers.close import build_close_router
from weather_forecast.operator_bot.handlers.positions import build_positions_router
from weather_forecast.operator_bot.handlers.scheduler import build_scheduler_router
from weather_forecast.operator_bot.handlers.services import build_services_router
from weather_forecast.operator_bot.handlers.start import build_start_router
from weather_forecast.operator_bot.handlers.statistics import build_statistics_router

__all__ = [
    "build_close_router",
    "build_positions_router",
    "build_scheduler_router",
    "build_services_router",
    "build_start_router",
    "build_statistics_router",
]
