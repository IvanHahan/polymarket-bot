"""Telegram notifier — proactive push notifications for position events.

Subscribes to ``position_opened`` / ``position_closed`` on the event bus,
queries the DB for position details, and sends a formatted MarkdownV2
message to the operator's Telegram chat via :class:`OperatorBot`.

Lifecycle
---------
Always-on subscriber (same pattern as :class:`PositionWatcher`):
``_run`` subscribes to both events, marks ``RUNNING``, and blocks until
cancelled. The ``finally`` block unsubscribes on shutdown.

Both handlers create a short-lived DB connection, fetch the position,
format the message, and call ``bot.send_message()``. Connection errors
are logged and silently skipped — one failed notification does not
crash the service.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

from weather_forecast.db.async_connection import get_async_connection
from weather_forecast.db.position_crud import PositionCrud
from weather_forecast.events import EventType, Listener, get_bus
from weather_forecast.operator_bot.formatting import escape_md2
from weather_forecast.services.service import Service

if TYPE_CHECKING:
    from weather_forecast.models.position import Position
    from weather_forecast.operator_bot.bot import OperatorBot

from loguru import logger


class TelegramNotifier(Service):
    """Proactive Telegram notifier for position events.

    Subscribes to ``position_opened`` and ``position_closed`` on the
    :class:`EventBus` and sends formatted MarkdownV2 messages to the
    operator's chat via the :class:`OperatorBot` instance.

    Args:
        bot: The :class:`OperatorBot` instance (lazily started, but
            ``send_message`` handles the not-yet-started case by
            returning ``None``).
    """

    def __init__(self, bot: OperatorBot) -> None:
        super().__init__("telegram_notifier", "Telegram Notifier")
        self._bot = bot
        self._bus = get_bus()
        self._listeners: list[Listener] = []
        self._gate = asyncio.Event()

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    async def _run(self) -> None:
        """Subscribe to position events and block until cancelled."""
        self._bus.set_loop()
        self._listeners = [
            self._bus.add_listener("Telegram Notifier", EventType.POSITION_OPENED, self._on_opened),
            self._bus.add_listener("Telegram Notifier", EventType.POSITION_CLOSED, self._on_closed),
        ]

        self._mark_running()
        logger.info("TelegramNotifier: subscribed and running")

        try:
            await self._gate.wait()
        finally:
            for listener in self._listeners:
                self._bus.remove_listener(listener)
            self._listeners.clear()
            logger.info("TelegramNotifier: stopped")

    # ------------------------------------------------------------------
    # Handlers
    # ------------------------------------------------------------------

    async def _on_opened(self, payload: Any) -> None:
        """Query the position and send an open notification."""
        position_id = _extract_id(payload)
        if position_id is None:
            logger.warning("TelegramNotifier: invalid opened payload {!r}", payload)
            return

        conn = await get_async_connection()
        try:
            crud = PositionCrud(conn)
            position = await crud.get_by_id(position_id)
            if position is None:
                logger.warning("TelegramNotifier: position {} not found", position_id)
                return
            text = _format_opened(position)
            await self._bot.send_message(text)
        except Exception:  # noqa: BLE001
            logger.exception("TelegramNotifier: failed to notify open #{}", position_id)
        finally:
            await conn.close()

    async def _on_closed(self, payload: Any) -> None:
        """Query the position and send a close notification."""
        position_id = _extract_id(payload)
        if position_id is None:
            logger.warning("TelegramNotifier: invalid closed payload {!r}", payload)
            return

        conn = await get_async_connection()
        try:
            crud = PositionCrud(conn)
            position = await crud.get_by_id(position_id)
            if position is None:
                logger.warning("TelegramNotifier: position {} not found", position_id)
                return
            text = _format_closed(position)
            await self._bot.send_message(text)
        except Exception:  # noqa: BLE001
            logger.exception("TelegramNotifier: failed to notify close #{}", position_id)
        finally:
            await conn.close()


# ------------------------------------------------------------------
# Helpers
# ------------------------------------------------------------------


def _extract_id(payload: Any) -> int | None:
    """Pull ``position_id`` from the event payload."""
    if isinstance(payload, dict) and "position_id" in payload:
        try:
            return int(payload["position_id"])
        except (ValueError, TypeError):
            return None
    return None


def _format_opened(position: Position) -> str:
    """Render a MarkdownV2 message for a newly opened position."""
    leg = position.legs[0] if position.legs else None
    lines = [f"🟢 *Opened \\#{position.id}*"]
    if leg:
        cond = escape_md2(leg.condition_id[:8])
        lines.append(
            f"`{cond}` \\| {escape_md2(leg.direction)} \\| "
            f"`{leg.cost_usdc:.2f}` USDC @ `{leg.entry_price:.4f}`"
        )
    return "\n".join(lines)


def _format_closed(position: Position) -> str:
    """Render a MarkdownV2 message for a closed position.

    The leading emoji reflects profitability:
    - 🟢 if net P&L is non-negative (profitable / break-even)
    - 🔴 if net P&L is negative (loss)
    """
    pnl = position.net_pnl
    emoji = "🟢" if pnl is not None and pnl >= 0 else "🔴"
    pnl_str = _fmt_money(pnl) if pnl is not None else "N/A"
    lines = [f"{emoji} *\\#{position.id} closed*"]
    leg = position.legs[0] if position.legs else None
    if leg:
        lines.append(
            f"`{escape_md2(leg.condition_id[:8])}` "
            f"\\| {escape_md2(leg.direction)} \\| "
            f"P&L: `{pnl_str}`"
        )
    else:
        lines.append(f"P&L: `{pnl_str}`")
    return "\n".join(lines)


def _fmt_money(value: float) -> str:
    """Format a signed dollar amount with two decimals and an explicit sign."""
    if value > 0:
        return f"+${value:.2f}"
    if value < 0:
        return f"-${abs(value):.2f}"
    return "$0.00"


__all__ = ["TelegramNotifier"]
