"""Telegram notifier — proactive push notifications for position events.

Subscribes to ``position_opened`` / ``position_closed`` on the event bus,
queries the DB for position details, and sends a formatted MarkdownV2
message to the operator's Telegram chat via :class:`OperatorBot`.

Lifecycle
---------
Always-on subscriber (same pattern as the position monitor /
resolver bus listeners): ``_run`` subscribes to both events, marks
``RUNNING``, and blocks until cancelled. The ``finally`` block
unsubscribes on shutdown.

Both handlers create a short-lived DB connection, fetch the position,
format the message, and call ``bot.send_message()``. Connection errors
are logged and silently skipped — one failed notification does not
crash the service.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

from weather_forecast.db.async_connection import db_connection
from weather_forecast.db.position_crud import PositionCrud
from weather_forecast.events import EventType, Listener, get_bus
from weather_forecast.models.position import CloseReason
from weather_forecast.operator_bot.formatting import escape_md2
from weather_forecast.services.service import Service

if TYPE_CHECKING:
    from weather_forecast.models.position import Position
    from weather_forecast.operator_bot.bot import OperatorBot
    from weather_forecast.services.postgres_service import PostgresService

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
        postgres: The shared :class:`~weather_forecast.services.postgres_service.PostgresService`,
            passed to :func:`~weather_forecast.db.async_connection.db_connection`
            by every DB call below. ``None`` in unit tests and for
            the sqlite dev/test path — those fall back to the
            un-pooled connect-per-call path.
    """

    def __init__(self, bot: OperatorBot, *, postgres: PostgresService | None = None) -> None:
        super().__init__("telegram_notifier", "Telegram Notifier")
        self._bot = bot
        self._bus = get_bus()
        self._listeners: list[Listener] = []
        self._gate = asyncio.Event()
        self._postgres = postgres

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    async def _run(self) -> None:
        """Subscribe to position events and block until cancelled.

        Listens for:
            - ``POSITION_OPENED`` and ``POSITION_CLOSED`` (pre-existing)
            - ``POSITION_RESOLVED`` (T-061): the position was finalized
              by the resolver via on-chain redemption or loss recording
            - ``POSITION_RESOLUTION_UNKNOWN`` (T-061): the market closed
              but the resolver could not determine the outcome (UMA
              dispute / oracle voided) — operator review required
            - ``POSITION_REDEEM_FAILED`` (T-061): a winning leg was
              identified but the on-chain redeem failed after all
              retries — operator intervention required
        """
        self._bus.set_loop()
        self._listeners = [
            self._bus.add_listener("Telegram Notifier", EventType.POSITION_OPENED, self._on_opened),
            self._bus.add_listener("Telegram Notifier", EventType.POSITION_CLOSED, self._on_closed),
            self._bus.add_listener(
                "Telegram Notifier", EventType.POSITION_RESOLVED, self._on_resolved
            ),
            self._bus.add_listener(
                "Telegram Notifier",
                EventType.POSITION_RESOLUTION_UNKNOWN,
                self._on_resolution_unknown,
            ),
            self._bus.add_listener(
                "Telegram Notifier",
                EventType.POSITION_REDEEM_FAILED,
                self._on_redeem_failed,
            ),
            self._bus.add_listener(
                "Telegram Notifier",
                EventType.SETTLEMENT_UNAVAILABLE,
                self._on_city_skip,
            ),
            self._bus.add_listener(
                "Telegram Notifier",
                EventType.STATION_UNMAPPED,
                self._on_city_skip,
            ),
            self._bus.add_listener(
                "Telegram Notifier",
                EventType.STATION_CONFLICT,
                self._on_city_skip,
            ),
            self._bus.add_listener(
                "Telegram Notifier",
                EventType.CITY_UNKNOWN,
                self._on_city_skip,
            ),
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

        try:
            async with db_connection(self._postgres) as conn:
                crud = PositionCrud(conn)
                position = await crud.get_by_id(position_id)
                if position is None:
                    logger.warning("TelegramNotifier: position {} not found", position_id)
                    return
                text = _format_opened(position)
                await self._bot.send_message(text)
        except Exception:  # noqa: BLE001
            logger.exception("TelegramNotifier: failed to notify open #{}", position_id)

    async def _on_closed(self, payload: Any) -> None:
        """Query the position and send a close notification.

        Resolution closes are skipped here: the resolver also emits
        :attr:`EventType.POSITION_RESOLVED`, and
        :meth:`_on_resolved` is the operator-facing message for that
        path. Emitting both produced a confusing pair of messages
        (generic "closed (market resolution)" with P&L N/A plus the
        proper Resolved won/lost payout line). ``POSITION_CLOSED`` is
        still emitted for watch-list refresh; only the Telegram
        notification is suppressed.
        """
        if isinstance(payload, dict):
            reason = payload.get("reason")
            if reason == CloseReason.RESOLUTION or reason == CloseReason.RESOLUTION.value:
                logger.debug(
                    "TelegramNotifier: skipping closed notification for resolution "
                    "(POSITION_RESOLVED covers it)"
                )
                return

        position_id = _extract_id(payload)
        if position_id is None:
            logger.warning("TelegramNotifier: invalid closed payload {!r}", payload)
            return

        try:
            async with db_connection(self._postgres) as conn:
                crud = PositionCrud(conn)
                position = await crud.get_by_id(position_id)
                if position is None:
                    logger.warning("TelegramNotifier: position {} not found", position_id)
                    return
                text = _format_closed(position)
                await self._bot.send_message(text)
        except Exception:  # noqa: BLE001
            logger.exception("TelegramNotifier: failed to notify close #{}", position_id)

    # ------------------------------------------------------------------
    # T-061 resolution event handlers
    # ------------------------------------------------------------------

    async def _on_resolved(self, payload: Any) -> None:
        """Send a POSITION_RESOLVED notification.

        The payload is the dict form of
        :class:`~weather_forecast.models.resolution.PositionResolutionEvent`
        (emitted by the resolver with ``event.model_dump()``). It
        carries the aggregated ``outcome`` (``won`` / ``lost`` /
        ``mixed`` / ``invalid``) and ``payout_usdc`` (USDC sum of
        leg payouts) so the notification can render a single line
        per position without a DB round-trip.
        """
        if not isinstance(payload, dict):
            logger.warning("TelegramNotifier: invalid resolved payload {!r}", payload)
            return
        try:
            text = _format_resolved(payload)
        except Exception:  # noqa: BLE001
            logger.exception("TelegramNotifier: failed to format resolved payload")
            return
        try:
            await self._bot.send_message(text)
        except Exception:  # noqa: BLE001
            logger.exception("TelegramNotifier: failed to send resolved notification")

    async def _on_resolution_unknown(self, payload: Any) -> None:
        """Send a POSITION_RESOLUTION_UNKNOWN notification.

        Emitted when a market resolves but the resolver could not
        determine the winning outcome (UMA dispute, oracle voided,
        missing ``winning_outcome`` from Gamma). The position is
        left ``open`` for operator review; the notification makes
        the situation loud so the operator opens the bot and
        decides.
        """
        if not isinstance(payload, dict):
            logger.warning("TelegramNotifier: invalid resolution_unknown payload {!r}", payload)
            return
        try:
            text = _format_resolution_unknown(payload)
        except Exception:  # noqa: BLE001
            logger.exception("TelegramNotifier: failed to format resolution_unknown payload")
            return
        try:
            await self._bot.send_message(text)
        except Exception:  # noqa: BLE001
            logger.exception("TelegramNotifier: failed to send resolution_unknown")

    async def _on_redeem_failed(self, payload: Any) -> None:
        """Send a POSITION_REDEEM_FAILED notification.

        Emitted when a winning leg was identified but the on-chain
        redeem failed after all retries. The position is marked
        ``won`` in the DB but the actual USDC transfer is pending.
        The notification is the operator's signal to intervene
        (retry manually, check wallet, etc.).
        """
        if not isinstance(payload, dict):
            logger.warning("TelegramNotifier: invalid redeem_failed payload {!r}", payload)
            return
        try:
            text = _format_redeem_failed(payload)
        except Exception:  # noqa: BLE001
            logger.exception("TelegramNotifier: failed to format redeem_failed payload")
            return
        try:
            await self._bot.send_message(text)
        except Exception:  # noqa: BLE001
            logger.exception("TelegramNotifier: failed to send redeem_failed")

    async def _on_city_skip(self, payload: Any) -> None:
        """Send a settlement-gating skip notification."""
        if not isinstance(payload, dict):
            logger.warning("TelegramNotifier: invalid city_skip payload {!r}", payload)
            return
        try:
            text = _format_city_skip(payload)
        except Exception:  # noqa: BLE001
            logger.exception("TelegramNotifier: failed to format city_skip payload")
            return
        try:
            await self._bot.send_message(text)
        except Exception:  # noqa: BLE001
            logger.exception("TelegramNotifier: failed to send city_skip notification")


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
        if leg.market_question:
            # Truncate long questions and escape special chars
            q = leg.market_question[:80]
            lines.append(escape_md2(q))
        cond = escape_md2(leg.condition_id[:8])
        lines.append(
            f"`{cond}` \\| {escape_md2(leg.direction)} \\| "
            f"`{leg.cost_usdc:.2f}` USDC @ `{leg.entry_price:.4f}`"
        )
    return "\n".join(lines)


def _format_closed(position: Position) -> str:
    """Render a MarkdownV2 message for a closed position.

    The leading emoji reflects profitability and the reason explains why
    the position closed:
    - 💰 if net P&L is positive (profit)
    - 💸 if net P&L is negative (loss)
    - 💵 if net P&L is exactly zero (break-even)
    """
    pnl = position.net_pnl
    if pnl is not None:
        if pnl > 0:
            emoji = "💰"
        elif pnl < 0:
            emoji = "💸"
        else:
            emoji = "💵"
        pnl_str = _fmt_money(pnl)
    else:
        emoji = "💵"
        pnl_str = "N/A"

    reason = position.close_reason
    reason_text = _format_close_reason(reason)

    lines = [f"{emoji} *\\#{position.id} closed* \\({escape_md2(reason_text)}\\)"]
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


def _format_close_reason(reason: Any) -> str:
    """Human-readable close reason for Telegram messages."""
    if reason is None:
        return "unknown"
    mapping = {
        "manual": "manual",
        "take_profit": "take profit",
        "stop_loss": "stop loss",
        "resolution": "market resolution",
    }
    return mapping.get(str(reason), str(reason))


def _fmt_money(value: float) -> str:
    """Format a signed dollar amount with two decimals and an explicit sign."""
    if value > 0:
        return f"+${value:.2f}"
    if value < 0:
        return f"-${abs(value):.2f}"
    return "$0.00"


# ---------------------------------------------------------------------------
# T-061 resolution formatters
# ---------------------------------------------------------------------------


def _format_resolved(payload: dict[str, Any]) -> str:
    """Render a POSITION_RESOLVED notification.

    Shows what we bet on vs what actually happened, plus signed net
    P&L (not just redemption payout — a loss is ``Payout: $0`` but
    still cost money). Example::

        💸 Resolved #12: lost
        Will London reach ≥22°C on Jul 15?
        Bet: NO | Result: YES
        P&L: -$4.50
        Payout: $0.00

    The leading emoji reflects the outcome: 🎉 for won, 💸 for lost,
    ⚖️ for mixed, ⚠️ for invalid.
    """
    position_id = payload.get("position_id", "?")
    outcome = str(payload.get("outcome", ""))
    payout = float(payload.get("payout_usdc", 0.0) or 0.0)
    condition_id = str(payload.get("condition_id", ""))
    run_id = str(payload.get("run_id", ""))
    winning_outcome = payload.get("winning_outcome")
    bet_direction = payload.get("bet_direction")
    market_question = payload.get("market_question")
    net_pnl = payload.get("net_pnl_usdc")

    emoji_map = {"won": "🎉", "lost": "💸", "mixed": "⚖️", "invalid": "⚠️"}
    emoji = emoji_map.get(outcome, "•")

    lines = [f"{emoji} *Resolved \\#{position_id}*: `{escape_md2(outcome)}`"]
    if market_question:
        lines.append(escape_md2(market_question[:100]))
    if bet_direction and winning_outcome:
        lines.append(
            f"Bet: `{escape_md2(bet_direction)}` \\| Result: `{escape_md2(winning_outcome)}`"
        )
    elif bet_direction:
        lines.append(f"Bet: `{escape_md2(bet_direction)}`")
    lines.append(f"Market: `{escape_md2(condition_id[:8])}`")
    if net_pnl is not None:
        lines.append(f"P&L: `{_fmt_money(float(net_pnl))}`")
    if payout > 0:
        lines.append(f"Payout: `{_fmt_money(payout)}`")
    elif payout == 0 and outcome == "lost":
        lines.append("Payout: `$0.00`")
    if run_id:
        lines.append(f"Run: `{escape_md2(run_id[:12])}`")
    return "\n".join(lines)


def _format_resolution_unknown(payload: dict[str, Any]) -> str:
    """Render a POSITION_RESOLUTION_UNKNOWN notification.

    Two flavours, distinguished by the ``reason`` field on the payload:

    - ``reason="not_found"`` (default in the new code path): the
      market was removed from Gamma's index. The operator needs to
      investigate — it usually means the market is genuinely gone
      and the position can only be closed manually via the bot.
    - ``reason="invalid"`` / ``"no_winning_outcome"``: the market
      closed but no winning outcome was determined (UMA dispute,
      oracle void, ambiguous price).

    Both cases leave the position ``open`` for operator review.
    """
    position_id = payload.get("position_id", "?")
    condition_id = str(payload.get("condition_id", ""))
    reason = str(payload.get("reason", ""))

    if reason == "not_found":
        streak = payload.get("consecutive_not_found_polls", "?")
        detail = (
            f"\nGamma has no record of this market after {streak} "
            f"consecutive poll{'s' if streak != 1 else ''}."
        )
        return (
            f"⚠️ *Resolution unknown \\#{position_id}* \\(market removed\\)\n"
            f"Market: `{escape_md2(condition_id[:8])}`"
            f"{escape_md2(detail)}\n"
            f"Position left *open* — close manually via the bot\\."
        )

    # Legacy / generic case: market closed but no winning outcome.
    market_resolution = payload.get("market_resolution")
    invalid_reason = ""
    if isinstance(market_resolution, dict):
        invalid = market_resolution.get("invalid", False)
        winning = market_resolution.get("winning_outcome")
        if invalid:
            invalid_reason = " (marked invalid by oracle)"
        elif winning is None:
            invalid_reason = " (no determinable winner)"

    return (
        f"⚠️ *Resolution unknown \\#{position_id}*{escape_md2(invalid_reason)}\n"
        f"Market: `{escape_md2(condition_id[:8])}` closed but no winner\\.\n"
        f"Position left *open* — review in the bot\\."
    )


def _format_redeem_failed(payload: dict[str, Any]) -> str:
    """Render a POSITION_REDEEM_FAILED notification.

    A winning leg was identified but the on-chain redeem failed
    after all retries. The position is marked ``won`` in the DB
    but the USDC transfer is pending. The operator should retry
    manually (or check wallet / RPC health).
    """
    leg_id = payload.get("leg_id", "?")
    position_id = payload.get("position_id", "?")
    token_id = str(payload.get("token_id", ""))
    shares = payload.get("shares", 0.0)
    attempts = payload.get("attempts", "?")
    last_error = payload.get("last_error", "")

    lines = [
        "❌ *Redeem failed*",
        f"Leg: `#{leg_id}` \\(position `#{position_id}`\\)",
        f"Token: `{escape_md2(token_id[:12])}` \\| Shares: `{shares}`",
        f"Attempts: `{attempts}`",
    ]
    if last_error:
        lines.append(f"Last error: `{escape_md2(str(last_error)[:120])}`")
    lines.append("Position is marked `won` in DB but the USDC transfer is pending\\.")
    lines.append("Retry manually or check wallet \\/ RPC health\\.")
    return "\n".join(lines)


def _format_city_skip(payload: dict[str, Any]) -> str:
    """Render a settlement-gating skip notification."""
    reason = str(payload.get("reason", "unknown"))
    city = str(payload.get("city") or payload.get("city_key") or "?")
    condition_id = str(payload.get("condition_id") or "")
    reason_labels = {
        "settlement_unavailable": "no settlement station in Polymarket rules",
        "station_unmapped": "ICAO not in NOAA station registry",
        "station_conflict": "conflicting settlement ICAO across events",
        "city_unknown": "city not in discovered active set",
    }
    label = reason_labels.get(reason, reason.replace("_", " "))
    lines = [
        f"⚠️ *City skipped: {escape_md2(city)}*",
        f"Reason: {escape_md2(label)}",
    ]
    if condition_id:
        lines.append(f"Sample market: `{escape_md2(condition_id[:12])}`")
    return "\n".join(lines)


__all__ = ["TelegramNotifier"]
