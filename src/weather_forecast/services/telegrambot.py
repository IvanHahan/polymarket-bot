"""Service adapter for the Telegram operator bot.

Wraps the existing :class:`OperatorBot` class as a
:class:`weather_forecast.services.service.Service`, so the bot is registered
and supervised by the process-level :class:`ServiceRegistry` (T-047)
alongside any future long-lived services (e.g. the WebSocket price
monitor in T-049).

The bot is an **asyncio-native loop-owner**: the long-running work
is ``await bot.start()`` (aiogram polling). The base class's default
``start()`` schedules :meth:`_run` as an :class:`asyncio.Task`; the
default ``stop()`` cancels and awaits it. We override ``stop()`` to
do the aiogram-specific cleanup (close session, stop polling)
**before** cancelling the task, so ``bot.start()`` returns naturally
and the task completes cleanly.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from weather_forecast.operator_bot.bot import OperatorBot
from weather_forecast.services.service import Service

if TYPE_CHECKING:
    from weather_forecast.services.operator_bot_config import OperatorBotConfig
    from weather_forecast.services.registry import ServiceRegistry
    from weather_forecast.trader.clob import ClobClientWrapper

from loguru import logger

# ---------------------------------------------------------------------------
# Service
# ---------------------------------------------------------------------------


class OperatorBotService(Service):
    """Service adapter that runs the Telegram operator bot in-process.

    The bot is constructed lazily on first ``start()`` so the import
    of :class:`OperatorBot` (and its aiogram dependency) is deferred
    until the operator is actually enabled.

    Lifecycle:
        - The base class's ``start()`` schedules :meth:`_run` as a
          task. ``_run`` constructs the bot, marks ``RUNNING``, and
          calls ``await bot.start()`` (the long-blocking aiogram
          polling loop). When polling stops, ``_run`` returns and
          the done-callback marks ``STOPPED``.
        - ``stop()`` is overridden to call ``await bot.stop()``
          first (stops the dispatcher, closes the aiogram session),
          then call ``super().stop()`` to cancel + await the task
          as a fallback (in case ``bot.stop()`` did not cause
          ``bot.start()`` to return).

    Status transitions:
        - ``STOPPED`` -> ``STARTING`` (base class) -> ``RUNNING``
          (top of ``_run``) -> ``STOPPED`` (clean return /
          cancellation) or ``FAILED`` (any other exception).
    """

    def __init__(
        self,
        config: OperatorBotConfig,
        clob: ClobClientWrapper,
        registry: ServiceRegistry,
        bot: OperatorBot | None = None,
    ) -> None:
        """Initialise the service.

        Args:
            config: Validated operator-bot configuration.
            clob: A :class:`ClobClientWrapper` instance (used by the
                bot to close positions).
            registry: The process-level :class:`ServiceRegistry`. The
                bot reads it in the Services status view (read-only
                snapshot of every registered service's state).
            bot: Optional pre-created :class:`OperatorBot` instance.
                When provided the bot is used directly instead of lazy
                construction — this allows callers to share a single
                bot instance with other services (e.g.
                :class:`TelegramNotifier`).
        """
        super().__init__("operator_bot", "Telegram Operator Bot")
        self._config = config
        self._clob = clob
        self._registry = registry
        self._bot: OperatorBot | None = bot

    def _ensure_bot(self) -> OperatorBot:
        """Construct the underlying :class:`OperatorBot` on first use.

        Defers the aiogram import until the operator is actually
        enabled and ``start()`` is called. Idempotent.
        """
        if self._bot is None:
            self._bot = OperatorBot(self._config, self._clob, self._registry)
        return self._bot

    async def _run(self) -> None:
        """Long-running body scheduled by the base class's ``start()``.

        Constructs the bot, marks ``RUNNING``, then awaits the bot's
        long-blocking polling call. The done-callback (set in
        :meth:`Service.start`) handles the final status transition.
        """
        bot = self._ensure_bot()
        self._mark_running()
        await bot.start()

    async def stop(self) -> None:
        """Stop the bot, then cancel + await the backing task.

        Order matters: we call ``bot.stop()`` first so the aiogram
        dispatcher stops polling and closes its session. This causes
        ``bot.start()`` (which :meth:`_run` is awaiting) to return
        naturally, and the task completes cleanly. The fallback
        ``super().stop()`` cancels the task in case ``bot.stop()``
        did not make ``bot.start()`` return (e.g. aiogram is
        stuck).
        """
        if self._bot is not None:
            bot, self._bot = self._bot, None
            try:
                await bot.stop()
            except Exception:  # noqa: BLE001
                logger.exception("Error stopping bot {}", self.service_id)
        await super().stop()


__all__ = ["OperatorBotService"]
