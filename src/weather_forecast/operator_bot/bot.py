"""Telegram bot assembly.

Wires together:
    - the aiogram ``Bot`` and ``Dispatcher``
    - the ``OperatorService`` (singletons in dispatcher workflow_data)
    - the ``GlobalScheduler`` singleton (for the Jobs status view)
    - the ``ServiceRegistry`` (for the Services status view)
    - the auth middleware (outer)
    - the routers (start, positions, statistics, scheduler, services, close)
    - a top-level error middleware that swallows handler exceptions
      and replies with a generic message (prevents the bot from
      crashing on a single bad update)
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from aiogram import BaseMiddleware, Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.dispatcher.event.bases import CancelHandler
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import (
    Message,
    TelegramObject,  # noqa: TC002  (used at runtime in __call__)
)
from loguru import logger

from weather_forecast.jobs import GlobalScheduler
from weather_forecast.operator import OperatorService
from weather_forecast.operator_bot.auth import build_auth_middleware
from weather_forecast.operator_bot.handlers import (
    build_close_router,
    build_positions_router,
    build_scheduler_router,
    build_services_router,
    build_start_router,
    build_statistics_router,
)
from weather_forecast.services.operator_bot_config import (  # noqa: TC001
    OperatorBotConfig,
)
from weather_forecast.services.pnl_cache import PnlCache
from weather_forecast.services.position_enricher import PositionEnricher
from weather_forecast.services.registry import ServiceRegistry
from weather_forecast.trader.clob import (
    ClobClientWrapper,  # noqa: TC001  (used at runtime in OperatorBot.__init__)
)

if TYPE_CHECKING:
    from weather_forecast.services.postgres_service import PostgresService


class ErrorMiddleware(BaseMiddleware):
    """Catch unhandled exceptions in handlers and reply with a generic message.

    Logs the full traceback at ERROR; sends a one-liner to the user
    (so internal state isn't leaked). The bot continues running.
    """

    async def __call__(
        self,
        handler: Any,
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        try:
            return await handler(event, data)
        except CancelHandler:
            raise  # let the dispatcher handle cancellation normally
        except Exception:  # noqa: BLE001
            logger.exception("Unhandled exception in handler; replying with generic error")
            # Best-effort reply. We don't know whether the event is a
            # Message, CallbackQuery, or something else, so we try the
            # common answer methods.
            try:
                if hasattr(event, "answer") and callable(event.answer):
                    await event.answer("Operation failed: internal error", show_alert=False)
                elif hasattr(event, "message") and event.message is not None:
                    await event.message.answer("Operation failed: internal error\\.")
            except TelegramBadRequest:
                logger.debug("Error reply skipped: callback query expired")
            except Exception:  # noqa: BLE001
                logger.exception("Failed to send error reply")
            return None


def build_dispatcher(
    allowed_chat_id: int | None,
    service: OperatorService,
    scheduler: GlobalScheduler,
    registry: ServiceRegistry,
) -> Dispatcher:
    """Build a configured :class:`aiogram.Dispatcher`.

    Wires the service, scheduler, and service registry into
    ``dp.workflow_data`` so handlers can use aiogram's parameter-injection
    (``service: OperatorService`` / ``scheduler: GlobalScheduler`` /
    ``registry: ServiceRegistry``) to receive them without a global.
    Registers the auth middleware as outer (so unauth updates are
    dropped before any router runs) and the error middleware as inner
    (so any unhandled exception is caught and reported).

    Args:
        allowed_chat_id: The single Telegram chat id permitted to
            interact with the bot.
        service: An :class:`OperatorService` instance (constructed by the
            caller so tests can inject a mock).
        scheduler: The in-process :class:`GlobalScheduler` singleton
            (passed in by the caller so the Jobs status handlers can
            read / mutate it and tests can inject a mock).
        registry: The in-process :class:`ServiceRegistry` (passed in by
            the caller so the Services status handlers can read
            snapshots from it and tests can inject a mock).

    Returns:
        A configured :class:`Dispatcher` ready for polling.
    """
    dp = Dispatcher()

    # Inject the service, scheduler, and registry into the workflow
    # data so handlers can use them as injected parameters.
    dp.workflow_data["service"] = service
    dp.workflow_data["scheduler"] = scheduler
    dp.workflow_data["registry"] = registry

    # Auth middleware runs first; unauth updates are cancelled before
    # any router is invoked.
    dp.message.middleware(build_auth_middleware(allowed_chat_id))
    dp.callback_query.middleware(build_auth_middleware(allowed_chat_id))

    # Error middleware runs after the handler; unhandled exceptions
    # are caught and a generic error reply is sent.
    dp.message.middleware(ErrorMiddleware())
    dp.callback_query.middleware(ErrorMiddleware())

    # Routers are registered in priority order: start first, then
    # positions, then the statistics view, then the status routers
    # (scheduler, services), then close. The order matters only for
    # the matching priority of commands; aiogram's Command filter
    # resolves unambiguously regardless of registration order.
    #
    # We build *fresh* router instances on every ``build_dispatcher``
    # call. aiogram raises ``RuntimeError`` if a router is attached
    # to two dispatchers, so module-level singletons would prevent
    # the operator-bot service and the test suite from coexisting.
    dp.include_router(build_start_router())
    dp.include_router(build_positions_router())
    dp.include_router(build_statistics_router())
    dp.include_router(build_scheduler_router())
    dp.include_router(build_services_router())
    dp.include_router(build_close_router())

    return dp


class OperatorBot:
    """High-level wrapper that owns the Bot + Dispatcher lifecycle.

    Usage::

        bot = OperatorBot(settings, clob, registry)
        await bot.start()    # registers handlers, starts polling
        # ... bot is running ...
        await bot.stop()     # graceful shutdown

    The bot is constructed lazily; ``start()`` is the only async
    entry point. ``stop()`` is idempotent.
    """

    def __init__(
        self,
        config: OperatorBotConfig,
        clob: ClobClientWrapper,
        registry: ServiceRegistry,
        *,
        pnl_cache: PnlCache | None = None,
        enricher: PositionEnricher | None = None,
        postgres: PostgresService | None = None,
    ) -> None:
        self._config = config
        self._clob = clob
        self._registry = registry
        self._service = OperatorService(
            price_target_delta=config.price_target_delta,
            clob=clob,
            pnl_cache=pnl_cache,
            enricher=enricher,
            postgres=postgres,
        )
        self._bot: Bot | None = None
        self._dispatcher: Dispatcher | None = None

    @property
    def service(self) -> OperatorService:
        """The underlying service (exposed for tests)."""
        return self._service

    @property
    def config(self) -> OperatorBotConfig:
        """The bot configuration (exposed for the notifier)."""
        return self._config

    async def send_message(self, text: str) -> Message | None:
        """Send a proactive MarkdownV2 message to the operator's chat.

        Returns the sent :class:`Message` if the bot is started and a chat
        id is configured, or ``None`` if not (the caller can decide whether
        to drop the notification or log a warning).
        """
        if self._bot is None or self._config.telegram_chat_id is None:
            return None
        return await self._bot.send_message(
            chat_id=self._config.telegram_chat_id,
            text=text,
        )

    async def start(self) -> None:
        """Construct the Bot, build the dispatcher, and start polling.

        Raises:
            RuntimeError: If ``config.telegram_bot_token``
                is None (the bot can't authenticate), or if the global
                scheduler singleton has not been initialised (the bot
                runs in-process with the scheduler per ADR-007).
        """
        token = self._config.telegram_bot_token
        if not token:
            raise RuntimeError(
                "TELEGRAM_BOT_TOKEN is not configured; cannot start the operator bot"
            )
        # The scheduler singleton is initialised by start_scheduler() in
        # weather_forecast.main before the bot starts (ADR-007: in-process).
        from weather_forecast.jobs import get_global_scheduler

        self._bot = Bot(
            token=token,
            default=DefaultBotProperties(parse_mode=ParseMode.MARKDOWN_V2),
        )
        self._dispatcher = build_dispatcher(
            self._config.telegram_chat_id,
            self._service,
            get_global_scheduler(),
            self._registry,
        )
        logger.info("OperatorBot starting polling")
        # ``dispatch_polling`` is the high-level entry point. The
        # ``skip_updates`` flag is False: we want to see every message
        # because the bot is single-operator (no backlog risk).
        await self._dispatcher.start_polling(self._bot)

    async def stop(self) -> None:
        """Stop polling and close the bot session.

        Idempotent. Safe to call from a signal handler.
        """
        if self._dispatcher is not None:
            try:
                await self._dispatcher.stop_polling()
            except Exception:  # noqa: BLE001
                logger.exception("Error stopping dispatcher polling")
        if self._bot is not None:
            try:
                await self._bot.session.close()
            except Exception:  # noqa: BLE001
                logger.exception("Error closing bot session")
        logger.info("OperatorBot stopped")


__all__ = ["OperatorBot", "build_dispatcher"]
