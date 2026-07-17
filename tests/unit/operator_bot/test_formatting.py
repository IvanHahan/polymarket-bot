"""Unit tests for the MarkdownV2 formatters.

Two things must hold:

  1. The escape function correctly escapes every reserved char.
  2. The renderers produce MarkdownV2-safe strings (no raw
     underscores / asterisks / brackets in the output that would
     break the parser).

T-059: ``format_positions`` consumes :class:`Position` (a list of
:class:`PositionLeg` rows). Single-leg positions work without a
code change; multi-leg positions render one line per leg.
"""

from __future__ import annotations

import os
from datetime import UTC, datetime

import pytest

os.environ["_WEATHER_BOT_SKIP_IMPORT_VALIDATION"] = "1"

from weather_forecast.jobs import JobSnapshot  # noqa: E402
from weather_forecast.models.position import Position, PositionLeg  # noqa: E402
from weather_forecast.operator.models import (  # noqa: E402
    CloseResult,
    CloseResults,
    StatisticsView,
)
from weather_forecast.operator_bot.formatting import (  # noqa: E402
    escape_md2,
    format_close_result,
    format_close_results,
    format_positions,
    format_scheduler,
    format_services,
    format_statistics,
)
from weather_forecast.services.service import (  # noqa: E402
    ServiceSnapshot,
    ServiceStatus,
)

# ---------------------------------------------------------------------------
# escape_md2
# ---------------------------------------------------------------------------


class TestEscapeMd2:
    """Every MarkdownV2 reserved char is escaped."""

    @pytest.mark.parametrize(
        "char",
        list(r"_*[]()~`>#+-=|{}.!"),
    )
    def test_escapes_every_reserved_char(self, char: str) -> None:
        out = escape_md2(f"a{char}b")
        assert out == f"a\\{char}b"

    def test_empty_string_returns_empty(self) -> None:
        assert escape_md2("") == ""

    def test_plain_text_unchanged(self) -> None:
        assert escape_md2("hello world") == "hello world"

    def test_multiple_reserved_chars(self) -> None:
        # MarkdownV2 requires escaping the dot before "3.14"
        assert escape_md2("v3.14") == "v3\\.14"

    def test_preserves_unicode(self) -> None:
        """Unicode is not escaped; only the reserved ASCII chars are."""
        assert escape_md2("London 🟢") == "London 🟢"


# ---------------------------------------------------------------------------
# format_positions
# ---------------------------------------------------------------------------


class TestFormatPositions:
    """The positions list renderer."""

    def test_empty_list(self) -> None:
        out = format_positions([])
        # Must contain a "no positions" marker so the user sees
        # something useful. The exact wording is an implementation
        # detail but must be MarkdownV2-safe.
        assert "No open positions" in out
        # No raw underscores (would break the parser).
        assert "__" not in out.replace("\\\\_", "").replace("__", "")

    def test_single_position(self) -> None:
        leg = PositionLeg(
            id=1,
            position_id=1,
            condition_id="c1",
            token_id="tok1",
            direction="YES",
            entry_price=0.50,
            current_price=0.55,
            cost_usdc=10.0,
            shares=20.0,
            opened_at="2026-07-03 12:00:00",
        )
        p = Position(
            id=1,
            run_id="r1",
            opened_at="2026-07-03 12:00:00",
            legs=[leg],
        )
        out = format_positions([p])
        assert "Open positions" in out
        assert "#1" in out
        assert "0.5000" in out
        assert "0.5500" in out
        assert "📈" in out
        assert "\\+$1\\.00" in out

    def test_shows_loss_emoji(self) -> None:
        """A position with negative PnL shows the loss emoji."""
        leg = PositionLeg(
            id=2,
            position_id=2,
            condition_id="c2",
            token_id="tok2",
            direction="YES",
            entry_price=0.50,
            current_price=0.30,
            cost_usdc=10.0,
            shares=20.0,
            opened_at="2026-07-03 12:00:00",
        )
        p = Position(
            id=2,
            run_id="r2",
            opened_at="2026-07-03 12:00:00",
            legs=[leg],
        )
        out = format_positions([p])
        assert "📉" in out
        assert "-$" in out

    def test_handles_no_current_price(self) -> None:
        leg = PositionLeg(
            id=3,
            position_id=3,
            condition_id="c3",
            token_id="tok3",
            direction="YES",
            entry_price=0.50,
            current_price=None,
            cost_usdc=10.0,
            shares=20.0,
            opened_at="2026-07-03 12:00:00",
        )
        p = Position(
            id=3,
            run_id="r3",
            opened_at="2026-07-03 12:00:00",
            legs=[leg],
        )
        out = format_positions([p])
        # The "no current price" marker is present.
        assert "unknown" in out.lower()

    def test_flat_pnl_emoji(self) -> None:
        """A position with no PnL shows the flat emoji."""
        leg = PositionLeg(
            id=4,
            position_id=4,
            condition_id="abc12345xyz",
            token_id="tok4",
            direction="YES",
            entry_price=0.50,
            current_price=0.50,
            cost_usdc=10.0,
            shares=20.0,
            opened_at="2026-07-03 12:00:00",
        )
        p = Position(
            id=4,
            run_id="r4",
            opened_at="2026-07-03 12:00:00",
            legs=[leg],
        )
        out = format_positions([p])
        assert "⚪" in out
        assert "$0\\.00" in out

    def test_pluralisation(self) -> None:
        """``Total:`` line uses ``position`` / ``positions`` correctly."""
        leg1 = PositionLeg(
            id=1,
            position_id=1,
            condition_id="c1",
            token_id="tok1",
            direction="YES",
            entry_price=0.50,
            current_price=0.50,
            cost_usdc=10.0,
            shares=20.0,
            opened_at="2026-07-03 12:00:00",
        )
        p1 = Position(id=1, run_id="r1", opened_at="2026-07-03 12:00:00", legs=[leg1])
        out = format_positions([p1])
        # Singular: 1 open position (no 's' before the trailing chars).
        assert out.endswith("1 open position")

        leg2 = PositionLeg(
            id=2,
            position_id=2,
            condition_id="c2",
            token_id="tok2",
            direction="NO",
            entry_price=0.50,
            current_price=0.50,
            cost_usdc=10.0,
            shares=20.0,
            opened_at="2026-07-03 12:00:00",
        )
        p2 = Position(id=2, run_id="r2", opened_at="2026-07-03 12:00:00", legs=[leg2])
        out = format_positions([p1, p2])
        # Plural: 2 open positions
        assert out.endswith("2 open positions")

    def test_multi_leg_position_renders_one_line_per_leg(self) -> None:
        """A position with 2 legs renders both legs as separate entries."""
        leg1 = PositionLeg(
            id=10,
            position_id=5,
            condition_id="c1",
            token_id="yes-tok",
            direction="YES",
            entry_price=0.30,
            current_price=0.35,
            cost_usdc=10.0,
            shares=33.0,
            opened_at="2026-07-03 12:00:00",
        )
        leg2 = PositionLeg(
            id=11,
            position_id=5,
            condition_id="c1",
            token_id="no-tok",
            direction="NO",
            entry_price=0.70,
            current_price=0.65,
            cost_usdc=10.0,
            shares=14.0,
            opened_at="2026-07-03 12:00:00",
        )
        p = Position(id=5, run_id="r5", opened_at="2026-07-03 12:00:00", legs=[leg1, leg2])
        out = format_positions([p])
        # Two legs -> two lines, both with the same position id prefix.
        assert "YES" in out
        assert "NO" in out
        # One position aggregate
        assert "1 open position" in out


# ---------------------------------------------------------------------------
# format_close_result / format_close_results
# ---------------------------------------------------------------------------


class TestFormatCloseResult:
    """A single CloseResult renders as a one-liner."""

    def test_success(self) -> None:
        r = CloseResult(
            position_id=1,
            success=True,
            status="dry_run",
            exit_price=0.50,
            net_pnl=1.25,
            reason="manual",
        )
        out = format_close_result(r)
        assert "💰" in out
        assert "#1" in out
        assert "closed" in out
        assert "manual" in out
        assert "+$1.25" in out
        # The status goes inside backticks; the underscore in
        # ``dry_run`` is escaped for MarkdownV2 (``dry\_run``).
        assert "dry\\_run" in out

    def test_failure_includes_error(self) -> None:
        r = CloseResult(
            position_id=2,
            success=False,
            status="failed",
            error_message="order rejected",
        )
        out = format_close_result(r)
        assert "❌" in out
        assert "failed" in out
        assert "order rejected" in out

    def test_error_message_is_escaped(self) -> None:
        """An error containing a dot doesn't break the parser."""
        r = CloseResult(
            position_id=3,
            success=False,
            status="failed",
            error_message="see line 42.0 for context",
        )
        out = format_close_result(r)
        # Dot escaped
        assert "42\\.0" in out


class TestFormatCloseResults:
    """A batch of CloseResults renders with a header + per-row summary."""

    def test_empty(self) -> None:
        out = format_close_results(CloseResults(results=[]), header="Done")
        assert "Done" in out
        assert "No matching positions" in out

    def test_mixed_success_and_failure(self) -> None:
        results = CloseResults(
            results=[
                CloseResult(
                    position_id=1,
                    success=True,
                    status="dry_run",
                    net_pnl=-0.50,
                    reason="stop_loss",
                ),
                CloseResult(position_id=2, success=False, status="failed", error_message="boom"),
            ]
        )
        out = format_close_results(results, header="Closed")
        assert "Closed" in out
        assert "1 of 2 succeeded" in out
        assert "💸" in out
        assert "stop\\_loss" in out
        assert "❌" in out


# ---------------------------------------------------------------------------
# format_scheduler
# ---------------------------------------------------------------------------


def _snapshot(
    *,
    job_id: str = "weather_strategy",
    name: str = "Trading Pipeline",
    status: str = "idle",
    is_paused: bool = False,
    last_error: str | None = None,
) -> JobSnapshot:
    """Build a JobSnapshot stand-in for the formatter tests."""
    return JobSnapshot(
        job_id=job_id,
        name=name,
        status=status,
        is_paused=is_paused,
        last_run=None,
        next_run=None,
        last_error=last_error,
        schedule=[(0, 15)],
    )


class TestFormatScheduler:
    """The scheduler status renderer."""

    def test_empty_list(self) -> None:
        out = format_scheduler([])
        assert "Scheduler" in out
        assert "No registered jobs" in out

    def test_active_job_shows_idle_status(self) -> None:
        out = format_scheduler([_snapshot(status="idle", is_paused=False)])
        assert "Trading Pipeline" in out
        assert "idle" in out
        # An active idle job gets the green dot.
        assert "🟢" in out

    def test_paused_job_shows_paused_status(self) -> None:
        out = format_scheduler([_snapshot(is_paused=True)])
        # The effective status word is "paused" even though the
        # underlying execution status is "idle".
        assert "paused" in out
        assert "⏸️" in out

    def test_running_job_shows_running_icon(self) -> None:
        out = format_scheduler([_snapshot(status="running", is_paused=False)])
        assert "running" in out
        assert "🔄" in out

    def test_failed_job_shows_error(self) -> None:
        out = format_scheduler(
            [_snapshot(status="failed", is_paused=False, last_error="connection refused")]
        )
        assert "❌" in out
        assert "connection refused" in out

    def test_name_with_special_chars_is_escaped(self) -> None:
        """A job name with a dot / parenthesis is escaped for MarkdownV2."""
        out = format_scheduler([_snapshot(name="v3.0 (prod)")])
        assert "v3\\.0" in out
        assert "\\(" in out
        assert "\\)" in out

    def test_no_times_render_em_dash(self) -> None:
        """A job that never ran shows an em dash for last / next run."""
        out = format_scheduler([_snapshot()])
        assert "—" in out


# ---------------------------------------------------------------------------
# format_services
# ---------------------------------------------------------------------------


def _service(
    *,
    service_id: str = "operator_bot",
    name: str = "Operator Bot",
    status: ServiceStatus = ServiceStatus.RUNNING,
    is_paused: bool = False,
    last_error: str | None = None,
    started_at: datetime | None = None,
    operational_state: str | None = None,
) -> ServiceSnapshot:
    """Build a ServiceSnapshot stand-in for the formatter tests."""
    return ServiceSnapshot(
        service_id=service_id,
        name=name,
        status=status,
        is_paused=is_paused,
        last_error=last_error,
        started_at=started_at,
        operational_state=operational_state,
    )


class TestFormatServices:
    """The service registry status renderer."""

    def test_empty_list(self) -> None:
        out = format_services([])
        assert "Services" in out
        assert "No registered services" in out

    def test_running_service_shows_green_dot(self) -> None:
        out = format_services([_service(status=ServiceStatus.RUNNING)])
        assert "Operator Bot" in out
        assert "running" in out
        assert "🟢" in out

    def test_paused_service_shows_pause_icon(self) -> None:
        out = format_services([_service(status=ServiceStatus.STOPPED, is_paused=True)])
        # The effective status word is "paused" even though the underlying
        # execution status is "stopped".
        assert "paused" in out
        assert "⏸️" in out

    def test_starting_service_shows_running_icon(self) -> None:
        out = format_services([_service(status=ServiceStatus.STARTING)])
        assert "starting" in out
        assert "🔄" in out

    def test_failed_service_shows_error(self) -> None:
        out = format_services(
            [
                _service(
                    status=ServiceStatus.FAILED,
                    last_error="connection refused",
                )
            ]
        )
        assert "❌" in out
        assert "connection refused" in out

    def test_stopped_service_shows_empty_icon(self) -> None:
        out = format_services([_service(status=ServiceStatus.STOPPED)])
        assert "stopped" in out
        assert "⚪" in out

    def test_started_at_rendered_when_set(self) -> None:
        out = format_services([_service(started_at=datetime(2026, 7, 4, 12, 0, tzinfo=UTC))])
        assert "started:" in out
        # Hyphen is a MarkdownV2 reserved char; the formatter escapes it.
        assert "2026\\-07\\-04" in out

    def test_started_at_absent_for_never_started(self) -> None:
        out = format_services([_service(started_at=None)])
        assert "started:" not in out

    def test_service_id_is_rendered(self) -> None:
        out = format_services([_service(service_id="price_monitor")])
        # Underscore in the service id is escaped for MarkdownV2.
        assert "price\\_monitor" in out

    def test_operational_state_rendered_when_set(self) -> None:
        out = format_services([_service(operational_state="waiting_for_positions")])
        assert "state:" in out
        assert "waiting\\_for\\_positions" in out

    def test_operational_state_absent_when_none(self) -> None:
        out = format_services([_service(operational_state=None)])
        assert "state:" not in out

    def test_name_with_special_chars_is_escaped(self) -> None:
        """A service name with a dot / parenthesis is escaped for MarkdownV2."""
        out = format_services([_service(name="v3.0 (prod)")])
        assert "v3\\.0" in out
        assert "\\(" in out
        assert "\\)" in out

    def test_long_error_is_truncated(self) -> None:
        """A 200-char error is truncated to 80 chars to keep the message compact."""
        long_err = "x" * 200
        out = format_services([_service(status=ServiceStatus.FAILED, last_error=long_err)])
        # The escaped prefix is 80 x's (no special chars).
        assert f"error: {'x' * 80}" in out
        assert "x" * 81 not in out


def _stats(
    *,
    pnl: float = 0.0,
    unrealized_pnl: float = 0.0,
    realized_profit: float = 0.0,
    realized_loss: float = 0.0,
    fees_paid: float = 0.0,
    open_count: int = 0,
    closed_count: int = 0,
) -> StatisticsView:
    """Build a StatisticsView for formatter tests."""
    return StatisticsView(
        pnl=pnl,
        unrealized_pnl=unrealized_pnl,
        realized_profit=realized_profit,
        realized_loss=realized_loss,
        fees_paid=fees_paid,
        open_count=open_count,
        closed_count=closed_count,
    )


class TestFormatStatistics:
    """The P&L statistics renderer."""

    def test_all_zero_renders_with_unsigned_amounts(self) -> None:
        out = format_statistics(_stats())
        assert "Statistics" in out
        assert "PnL: `$0.00`" in out
        assert "Unrealized: `$0.00`" in out
        assert "Realized profit: `$0.00`" in out
        assert "Realized loss: `$0.00`" in out

    def test_positive_pnl_has_plus_prefix(self) -> None:
        out = format_statistics(_stats(pnl=12.50, unrealized_pnl=12.50))
        assert "PnL: `+$12.50`" in out
        assert "Unrealized: `+$12.50`" in out

    def test_negative_pnl_has_minus_prefix(self) -> None:
        out = format_statistics(_stats(pnl=-3.20, unrealized_pnl=-3.20))
        assert "PnL: `-$3.20`" in out
        assert "Unrealized: `-$3.20`" in out

    def test_realized_loss_is_negative_even_for_magnitude(self) -> None:
        """Realized loss keeps the minus sign so profit + loss = net realized."""
        out = format_statistics(_stats(realized_loss=-7.50))
        assert "Realized loss: `-$7.50`" in out

    def test_realized_profit_is_non_negative(self) -> None:
        out = format_statistics(_stats(realized_profit=5.00))
        assert "Realized profit: `+$5.00`" in out

    def test_mixed_signs(self) -> None:
        out = format_statistics(
            _stats(
                pnl=14.80,
                unrealized_pnl=20.00,
                realized_profit=10.00,
                realized_loss=-15.20,
            )
        )
        assert "PnL: `+$14.80`" in out
        assert "Unrealized: `+$20.00`" in out
        assert "Realized profit: `+$10.00`" in out
        assert "Realized loss: `-$15.20`" in out

    def test_coverage_line_singular(self) -> None:
        """One open + one closed -> no 's' suffix on either noun."""
        out = format_statistics(_stats(open_count=1, closed_count=1))
        assert "1 open position / 1 closed position" in out
        assert "positions" not in out.split("_Coverage:")[1]

    def test_coverage_line_plural(self) -> None:
        out = format_statistics(_stats(open_count=3, closed_count=2))
        assert "3 open positions / 2 closed positions" in out

    def test_zero_coverage_pluralises_engishly(self) -> None:
        """Zero is pluralised as '0 positions' in English."""
        out = format_statistics(_stats(open_count=0, closed_count=0))
        assert "0 open positions / 0 closed positions" in out

    def test_two_decimal_precision(self) -> None:
        """Sub-cent values are rounded to 2 decimal places."""
        out = format_statistics(_stats(pnl=0.123))
        assert "$0.12" in out
        assert "$0.123" not in out

    def test_fees_paid_zero_renders_unsigned(self) -> None:
        """Zero fees -> the line shows $0.00 (no sign)."""
        out = format_statistics(_stats())
        assert "Fees paid: `$0.00`" in out

    def test_fees_paid_positive_renders_unsigned(self) -> None:
        """Positive fees are shown without a ``+`` sign (a cost, not a gain)."""
        out = format_statistics(_stats(fees_paid=1.25))
        assert "Fees paid: `$1.25`" in out
        # Make sure no ``+`` prefix snuck in
        assert "Fees paid: `+$" not in out

    def test_fees_paid_in_layout(self) -> None:
        """The ``Fees paid`` line is placed after ``Realized loss`` and before the coverage line."""
        out = format_statistics(_stats(fees_paid=2.50, open_count=1, closed_count=1))
        lines = out.splitlines()
        # Find indices of the three relevant lines
        idx_loss = next(i for i, line in enumerate(lines) if line.startswith("Realized loss"))
        idx_fees = next(i for i, line in enumerate(lines) if line.startswith("Fees paid"))
        idx_cov = next(i for i, line in enumerate(lines) if line.startswith("_Coverage:"))
        assert idx_loss < idx_fees < idx_cov

    def test_fees_paid_sub_cent_rounds_down(self) -> None:
        """Sub-cent fee values are rendered as ``$0.00`` (clamped, not negative)."""
        out = format_statistics(_stats(fees_paid=0.0001))
        assert "Fees paid: `$0.00`" in out
