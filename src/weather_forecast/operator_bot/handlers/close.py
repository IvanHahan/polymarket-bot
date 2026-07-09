"""Close handlers: single + batch (with FSM confirmation).

Flow:
    - "Close #N"   -> show confirmation keyboard; on Yes, run
                      ``close_position_manual(N)``
    - "Close all"  -> show confirmation keyboard; on Yes, run
                      ``close_all_positions()``
    - "Close profitable" -> show confirmation keyboard; on Yes, run
                           ``close_profitable_positions()``

All manual close actions go through a two-tap confirmation flow
backed by aiogram's FSM (the ``ConfirmFSM`` StatesGroup).
"""

from __future__ import annotations

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery
from loguru import logger

from weather_forecast.operator import OperatorService
from weather_forecast.operator_bot.callbacks import (
    ConfirmCallback,
    PositionsCallback,
)
from weather_forecast.operator_bot.formatting import format_close_result
from weather_forecast.operator_bot.keyboards import confirm_keyboard


def build_close_router() -> Router:
    """Return a fresh Router with the close handlers + FSM state.

    Note: the ``ConfirmFSM`` StatesGroup is defined at module scope
    (so the ``State`` can be referenced from the filter). All
    routers share the same StatesGroup class, so state survives
    router-instance replacement — aiogram stores state in the
    storage backend (in-memory by default) keyed by user+chat.
    """
    r = Router(name="operator.close")
    r.callback_query.register(on_close_position, PositionsCallback.filter(F.action == "close"))
    r.callback_query.register(
        on_close_all_request, PositionsCallback.filter(F.action == "close_all")
    )
    r.callback_query.register(
        on_close_profitable_request,
        PositionsCallback.filter(F.action == "close_profitable"),
    )
    r.callback_query.register(
        on_confirm_yes,
        ConfirmFSM.confirming,
        ConfirmCallback.filter(F.yes == True),  # noqa: E712
    )
    r.callback_query.register(
        on_confirm_no,
        ConfirmFSM.confirming,
        ConfirmCallback.filter(F.yes == False),  # noqa: E712
    )
    return r


class ConfirmFSM(StatesGroup):
    """FSM state: the operator is being asked to confirm a destructive action."""

    confirming = State()


# ---------------------------------------------------------------------------
# Single-position close — start the confirmation flow
# ---------------------------------------------------------------------------


async def on_close_position(
    callback: CallbackQuery,
    callback_data: PositionsCallback,
    state: FSMContext,
) -> None:
    """Show the confirmation keyboard for closing one position."""
    if callback.message is None:
        await callback.answer()
        return
    position_id = callback_data.id
    await state.set_state(ConfirmFSM.confirming)
    text = (
        f"Close position *\\#{position_id}*\\? A SELL order will be "
        "submitted at the current CLOB midpoint\\."
    )
    try:
        await callback.message.edit_text(  # type: ignore[union-attr]
            text,
            reply_markup=confirm_keyboard("close", position_id=position_id),
        )
    except Exception:  # noqa: BLE001
        logger.warning("edit_text failed; sending fresh confirmation message")
        await callback.message.answer(
            text,
            reply_markup=confirm_keyboard("close", position_id=position_id),
        )
    await callback.answer()


# ---------------------------------------------------------------------------
# "Close all" — start the confirmation flow
# ---------------------------------------------------------------------------


async def on_close_all_request(callback: CallbackQuery, state: FSMContext) -> None:
    """Show the confirmation keyboard for "close all"."""
    if callback.message is None:
        await callback.answer()
        return
    await state.set_state(ConfirmFSM.confirming)
    try:
        await callback.message.edit_text(  # type: ignore[union-attr]
            "Close *ALL* open positions? Each one will be submitted as a "
            "SELL order at the current CLOB midpoint\\.",
            reply_markup=confirm_keyboard("close_all"),
        )
    except Exception:  # noqa: BLE001
        logger.warning("edit_text failed; sending fresh confirmation message")
        await callback.message.answer(
            "Close *ALL* open positions? Each one will be submitted as a "
            "SELL order at the current CLOB midpoint\\.",
            reply_markup=confirm_keyboard("close_all"),
        )
    await callback.answer()


# ---------------------------------------------------------------------------
# "Close profitable" — start the confirmation flow
# ---------------------------------------------------------------------------


async def on_close_profitable_request(callback: CallbackQuery, state: FSMContext) -> None:
    """Show the confirmation keyboard for "close profitable"."""
    if callback.message is None:
        await callback.answer()
        return
    await state.set_state(ConfirmFSM.confirming)
    try:
        await callback.message.edit_text(  # type: ignore[union-attr]
            "Close all *profitable* open positions? A position counts as "
            "profitable if its net P&L \\(after fees, including the "
            "pending close fee\\) is positive right now\\. Unprofitable "
            "positions are skipped\\.",
            reply_markup=confirm_keyboard("close_profitable"),
        )
    except Exception:  # noqa: BLE001
        logger.warning("edit_text failed; sending fresh confirmation message")
        await callback.message.answer(
            "Close all *profitable* open positions? A position counts as "
            "profitable if its net P&L \\(after fees, including the "
            "pending close fee\\) is positive right now\\. Unprofitable "
            "positions are skipped\\.",
            reply_markup=confirm_keyboard("close_profitable"),
        )
    await callback.answer()


# ---------------------------------------------------------------------------
# Confirmation handlers (FSM-gated)
# ---------------------------------------------------------------------------


async def on_confirm_yes(
    callback: CallbackQuery,
    callback_data: ConfirmCallback,
    state: FSMContext,
    service: OperatorService,
) -> None:
    """Run the confirmed action. ``callback_data.action`` tells us which one."""
    if callback.message is None:
        await state.clear()
        await callback.answer()
        return
    try:
        if callback_data.action == "close":
            result = await service.close_position_manual(callback_data.id)
            await state.clear()
            try:
                await callback.message.edit_text(format_close_result(result))  # type: ignore[union-attr]
            except Exception:  # noqa: BLE001
                logger.warning("edit_text failed; sending fresh result message")
                await callback.message.answer(format_close_result(result))
            await callback.answer()
            return
        if callback_data.action == "close_all":
            results = await service.close_all_positions()
            header = "Closed all positions:"
        elif callback_data.action == "close_profitable":
            results = await service.close_profitable_positions()
            header = "Closed profitable positions:"
        else:
            # Defensive: an unknown action. Should be unreachable
            # because the keyboard only emits known actions.
            await state.clear()
            await callback.answer("Unknown action", show_alert=True)
            return
    except Exception:  # noqa: BLE001
        logger.exception("on_confirm_yes failed")
        await state.clear()
        await callback.answer("Operation failed: internal error", show_alert=True)
        return

    await state.clear()
    # Build a per-position report. Keep it MarkdownV2-safe.
    lines: list[str] = [f"*{header}*", ""]
    if not results.results:
        lines.append("_No matching positions\\._")
    else:
        for r in results.results:
            lines.append(format_close_result(r))
    lines.append("")
    lines.append(f"_Result:_ {results.succeeded} of {results.total} succeeded")
    try:
        await callback.message.edit_text("\n".join(lines))  # type: ignore[union-attr]
    except Exception:  # noqa: BLE001
        logger.warning("edit_text failed; sending fresh result message")
        await callback.message.answer("\n".join(lines))
    await callback.answer()


async def on_confirm_no(callback: CallbackQuery, state: FSMContext) -> None:
    """Cancel the confirmation. Return the original positions list view."""
    if callback.message is None:
        await state.clear()
        await callback.answer()
        return
    await state.clear()
    try:
        await callback.message.edit_text(  # type: ignore[union-attr]
            "Cancelled\\. No positions were closed\\."
        )
    except Exception:  # noqa: BLE001
        await callback.message.answer("Cancelled\\. No positions were closed\\.")
    await callback.answer()
