"""MarkdownV2-escaped message rendering for the operator bot.

Telegram's MarkdownV2 parser reserves a set of special characters that
must be escaped with a leading backslash. This module centralises the
escape rule and the message renderers so a future change to the
format is one PR.

Reserved characters: ``_ * [ ] ( ) ~ ` > # + - = | { } . !``
"""

from __future__ import annotations

from weather_forecast.operator.models import (
    CloseResult,
    CloseResults,
    PositionView,
)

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


def format_positions(positions: list[PositionView]) -> str:
    """Render the open-positions list as a MarkdownV2 message.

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
    for idx, p in enumerate(positions, start=1):
        # Numeric index for human reference (1-based; matches the
        # "Close #N" button label).
        side_marker = "🟢" if p.side == "BUY" else "🔴"
        current = f"@ `{p.current_price:.4f}`" if p.current_price is not None else "@ _unknown_"
        question = p.market_question or f"condition `{p.condition_id[:8]}`"
        lines.append(
            f"{idx}\\. {side_marker} *#{escape_md2(str(p.id))}* "
            f"\\| entry `{p.entry_price:.4f}` {current} "
            f"\\| size `{p.size:g}`"
        )
        lines.append(f"   {escape_md2(question)}")
    lines.append("")
    lines.append(f"_Total:_ {len(positions)} open position{'s' if len(positions) != 1 else ''}")
    return "\n".join(lines)


def format_close_result(result: CloseResult) -> str:
    """Render a single close result as a MarkdownV2 line.

    Used in batch close flows (one line per position).
    """
    if result.success:
        price = f" @ `{result.exit_price:.4f}`" if result.exit_price is not None else ""
        return f"✅ *#{result.position_id}* closed \\| status `{escape_md2(result.status)}`{price}"
    err = result.error_message or "unknown error"
    return (
        f"❌ *#{result.position_id}* failed \\| "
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


__all__ = [
    "escape_md2",
    "format_close_result",
    "format_close_results",
    "format_positions",
]
