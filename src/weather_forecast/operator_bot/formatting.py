"""MarkdownV2-escaped message rendering for the operator bot.

Telegram's MarkdownV2 parser reserves a set of special characters that
must be escaped with a leading backslash. This module centralises the
escape rule and the message renderers so a future change to the
format is one PR.

Reserved characters: ``_ * [ ] ( ) ~ ` > # + - = | { } . !``
"""

from __future__ import annotations

from datetime import datetime

from weather_forecast.events import Listener
from weather_forecast.jobs import JobSnapshot
from weather_forecast.models.position import Position
from weather_forecast.operator.models import (
    CloseResult,
    CloseResults,
    StatisticsView,
)
from weather_forecast.services.service import ServiceSnapshot

#: MarkdownV2 reserved characters (per Telegram Bot API docs).
_RESERVED = set(r"_*[]()~`>#+-=|{}.!")


def escape_md2(text: str) -> str:
    """Escape a string for safe use in Telegram MarkdownV2.

    Every reserved character is prefixed with a backslash. The escape
    is applied character-by-character, so embedded user input (market
    questions, condition ids) cannot inject formatting or break the
    parser.

    Args:
        text: Raw text to escape.

    Returns:
        MarkdownV2-safe text.
    """
    if not text:
        return text
    out: list[str] = []
    for ch in text:
        if ch in _RESERVED:
            out.append("\\")
        out.append(ch)
    return "".join(out)


# ---------------------------------------------------------------------------
# Message renderers
# ---------------------------------------------------------------------------


def _fmt_pnl(value: float) -> str:
    """Format a P&L amount with sign and a profitability emoji."""
    if value > 0.005:
        return f"📈 +${value:.2f}"
    if value < -0.005:
        return f"📉 -${abs(value):.2f}"
    return "⚪ $0.00"


def format_positions(positions: list[Position]) -> str:
    """Render the open-positions list as a MarkdownV2 message.

    A position with one or more legs renders one line per leg (the
    leg is the atomic unit of exposure; the position is the
    aggregate). For a single-leg position (today's case) this is
    one line per position.

    Args:
        positions: Positions to render (most-recently-opened first).

    Returns:
        A MarkdownV2-safe string. Empty list returns a "no positions"
        stub so the keyboard still renders.
    """
    if not positions:
        return (
            "*Open positions*\n\n"
            "\\_\\_\n"  # MarkdownV2 horizontal rule (two escaped underscores)
            "No open positions\\."
        )

    lines: list[str] = ["*Open positions*", ""]
    idx = 0
    for p in positions:
        for leg in p.open_legs:
            idx += 1
            side_marker = "🟢" if leg.direction == "YES" else "🔴"
            current = (
                f"@ `{leg.current_price:.4f}`" if leg.current_price is not None else "@ _unknown_"
            )
            pnl_str = _fmt_pnl(leg.net_pnl) if leg.net_pnl is not None else "⚪ _no price_"
            lines.append(
                f"{idx}\\. {side_marker} *\\#{escape_md2(str(p.id))}* "
                f"\\({escape_md2(leg.direction)}\\) "
                f"\\| entry `{leg.entry_price:.4f}` {current} "
                f"\\| cost `{leg.cost_usdc:g}` \\| {escape_md2(pnl_str)}"
            )
    lines.append("")
    lines.append(f"_Total:_ {len(positions)} open position{'s' if len(positions) != 1 else ''}")
    return "\n".join(lines)


def format_close_result(result: CloseResult) -> str:
    """Render a single close result as a MarkdownV2 line.

    Used in batch close flows (one line per position).
    """
    if result.success:
        price = f" @ `{result.exit_price:.4f}`" if result.exit_price is not None else ""
        if result.net_pnl is not None:
            if result.net_pnl > 0:
                emoji = "💰"
            elif result.net_pnl < 0:
                emoji = "💸"
            else:
                emoji = "💵"
            pnl_text = f"P&L: `{_fmt_money(result.net_pnl)}` \\| "
        else:
            emoji = "💵"
            pnl_text = ""
        reason = result.reason or "manual"
        return (
            f"{emoji} *\\#{result.position_id}* closed \\| "
            f"{pnl_text}"
            f"reason `{escape_md2(reason)}` \\| "
            f"status `{escape_md2(result.status)}`{price}"
        )
    err = result.error_message or "unknown error"
    return (
        f"❌ *\\#{result.position_id}* failed \\| "
        f"status `{escape_md2(result.status)}` \\| {escape_md2(err)}"
    )


def format_close_results(results: CloseResults, *, header: str) -> str:
    """Render a batch of close results as a MarkdownV2 message."""
    lines: list[str] = [escape_md2(header), ""]
    if not results.results:
        lines.append("_No matching positions\\._")
        return "\n".join(lines)
    for r in results.results:
        lines.append(format_close_result(r))
    lines.append("")
    lines.append(f"_Result:_ {results.succeeded} of {results.total} succeeded")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Scheduler status
# ---------------------------------------------------------------------------


def _fmt_dt(dt: datetime | None) -> str:
    """Render an optional UTC datetime as an escaped MarkdownV2 stub.

    Returns an escaped em dash when the value is ``None`` (never run /
    no next run scheduled).
    """
    if dt is None:
        return "—"
    return escape_md2(dt.strftime("%Y-%m-%d %H:%M UTC"))


def format_scheduler(jobs: list[JobSnapshot]) -> str:
    """Render the scheduler status as a MarkdownV2 message.

    Each registered job is shown with an icon that reflects its effective
    state (paused / running / failed / completed / idle), its name and
    status word, the last run time, the next scheduled run time, and —
    if the last run failed — a short error excerpt.

    Args:
        jobs: Scheduler snapshots (from ``GlobalScheduler.get_status()``).

    Returns:
        A MarkdownV2-safe string. An empty list yields a "no jobs" stub
        so the keyboard still renders.
    """
    if not jobs:
        return "*Scheduler*\n\n_No registered jobs\\._"

    lines: list[str] = ["*Scheduler*", ""]
    for j in jobs:
        # Effective status word: a paused job reports "paused" regardless
        # of its last execution outcome.
        effective = "paused" if j.is_paused else j.status
        if j.is_paused:
            icon = "⏸️"
        elif j.status == "running":
            icon = "🔄"
        elif j.status == "failed":
            icon = "❌"
        elif j.status == "completed":
            icon = "✅"
        else:
            icon = "🟢"  # idle
        lines.append(f"{icon} *{escape_md2(j.name)}* \\({escape_md2(effective)}\\)")
        lines.append(f"   last: {_fmt_dt(j.last_run)}")
        lines.append(f"   next: {_fmt_dt(j.next_run)}")
        if j.last_error:
            lines.append(f"   error: {escape_md2(j.last_error[:80])}")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Services status
# ---------------------------------------------------------------------------


def format_services(services: list[ServiceSnapshot]) -> str:
    """Render the service registry status as a MarkdownV2 message.

    Each registered service is shown with an icon that reflects its
    effective state (paused / running / starting / stopped / failed), its
    name and status word, an optional service-defined operational
    state, the start time (if it ever reached ``RUNNING``), and —
    if the service is ``FAILED`` — a short error excerpt.

    Args:
        services: Service snapshots (from ``ServiceRegistry.get_status()``).
            Order matches registration order.

    Returns:
        A MarkdownV2-safe string. An empty list yields a "no services"
        stub so the keyboard still renders.
    """
    if not services:
        return "*Services*\n\n_No registered services\\._"

    lines: list[str] = ["*Services*", ""]
    for s in services:
        # Effective status word: a paused service reports "paused" regardless
        # of its underlying execution status.
        effective = "paused" if s.is_paused else s.status.value
        if s.is_paused:
            icon = "⏸️"
        elif s.status.value == "running":
            icon = "🟢"
        elif s.status.value == "starting":
            icon = "🔄"
        elif s.status.value == "failed":
            icon = "❌"
        else:
            icon = "⚪"  # stopped
        lines.append(f"{icon} *{escape_md2(s.name)}* \\({escape_md2(effective)}\\)")
        lines.append(f"   id: `{escape_md2(s.service_id)}`")
        if s.operational_state:
            lines.append(f"   state: `{escape_md2(s.operational_state)}`")
        if s.started_at is not None:
            lines.append(f"   started: {_fmt_dt(s.started_at)}")
        if s.last_error:
            lines.append(f"   error: {escape_md2(s.last_error[:80])}")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Listeners status
# ---------------------------------------------------------------------------


def format_listeners(listeners: list[Listener]) -> str:
    """Render the live event-bus listeners as a MarkdownV2 message.

    Listeners are grouped by service name.  Each group shows the
    event type(s) the service subscribes to and the last time each
    event was received.

    Args:
        listeners: Flat list of :class:`Listener` from
            ``EventBus.get_listeners()``.

    Returns:
        A MarkdownV2-safe string. An empty list yields a "no listeners"
        stub so the keyboard still renders.
    """
    if not listeners:
        return "*Listeners*\n\n_No registered listeners\\._"

    grouped: dict[str, list[Listener]] = {}
    for listener in listeners:
        grouped.setdefault(listener.name, []).append(listener)

    lines: list[str] = ["*Listeners*", ""]
    for name in sorted(grouped, key=str.casefold):
        lines.append(f"*{escape_md2(name)}*")
        for listener in grouped[name]:
            last = _fmt_dt(listener.last_received_at)
            lines.append(f"   `{escape_md2(listener.event_type)}` · last: {last}")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Statistics
# ---------------------------------------------------------------------------


def _fmt_money(value: float) -> str:
    """Format a signed dollar amount with two decimals and an explicit sign.

    Used for P&L lines so positive values are prefixed with ``+`` and
    negative values with ``-`` (zero is unsigned). The currency symbol
    is omitted to keep the MarkdownV2 message compact; the renderer
    uses backticks around the figure to set it off.
    """
    if value > 0:
        return f"+${value:.2f}"
    if value < 0:
        return f"-${abs(value):.2f}"
    return "$0.00"


def _fmt_money_abs(value: float) -> str:
    """Format a non-negative dollar amount with two decimals (no sign).

    Used for the ``Fees paid`` line — the value is always non-negative
    by construction (it is a sum of fees), so the ``+/-`` sign that
    :func:`_fmt_money` adds would be misleading. Tiny rounding noise
    below zero is clamped to ``$0.00``.
    """
    return f"${max(0.0, value):.2f}"


def format_statistics(view: StatisticsView) -> str:
    """Render the P&L statistics as a MarkdownV2 message.

    Layout (top to bottom):

        *Statistics*
        PnL: $X.XX
        Unrealized: $X.XX
        Realized profit: $X.XX
        Realized loss: -$X.XX
        Fees paid: $X.XX
        N open / M closed

    Sign convention: profit figures carry a ``+`` prefix, losses a
    ``-`` prefix, zero is unsigned. ``Fees paid`` is always
    non-negative and rendered without a sign (it is a cost, not a
    gain/loss). The headline PnL is already net of fees; the fees
    line is shown for transparency so the operator can see how much
    of the realized P&L went to Polymarket commissions.

    The numbers are derived from :class:`StatisticsView`; the
    renderer does no arithmetic.

    Args:
        view: The statistics snapshot (from
            :meth:`OperatorService.compute_statistics`).

    Returns:
        A MarkdownV2-safe string.
    """
    lines: list[str] = ["*Statistics*", ""]
    lines.append(f"PnL: `{_fmt_money(view.pnl)}`")
    lines.append(f"Unrealized: `{_fmt_money(view.unrealized_pnl)}`")
    lines.append(f"Realized profit: `{_fmt_money(view.realized_profit)}`")
    lines.append(f"Realized loss: `{_fmt_money(view.realized_loss)}`")
    lines.append(f"Fees paid: `{_fmt_money_abs(view.fees_paid)}`")
    lines.append("")
    plural_open = "s" if view.open_count != 1 else ""
    plural_closed = "s" if view.closed_count != 1 else ""
    lines.append(
        f"_Coverage:_ {view.open_count} open position{plural_open} / "
        f"{view.closed_count} closed position{plural_closed}"
    )
    return "\n".join(lines)


__all__ = [
    "escape_md2",
    "format_close_result",
    "format_close_results",
    "format_listeners",
    "format_positions",
    "format_scheduler",
    "format_services",
    "format_statistics",
]
