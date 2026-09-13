"""Order-book mark price helpers shared by the price monitor and CLOB client."""

from __future__ import annotations

from typing import Any


def mark_from_top_of_book(best_bid: float, best_ask: float) -> float | None:
    """Derive a mark price from CLOB ``best_bid`` / ``best_ask`` fields.

    Mirrors the ``book`` event rules where possible:

    - **No real bid** (``best_bid <= 0``): use ``best_ask`` alone, the
      same path as an ask-only book. Placeholder asks at ``1.0`` (seen on
      illiquid near-zero-probability tokens when neither side has depth)
      are skipped — they are not tradable prices.
    - **Wide spread** (``best_ask - best_bid >= 0.5``): return ``None``.
      Averaging e.g. ``0.001`` and ``0.999`` into ``0.5`` falsely tripped
      take-profit on real positions (see the 2026-07-09 ``best_bid_ask``
      incident: ``bid=0, ask=1, spread=1`` on penny NO legs).
    - Otherwise: midpoint of the two sides.
    """
    if best_ask <= 0:
        return None
    if best_bid <= 0:
        if best_ask >= 1.0:
            return None
        return best_ask
    if best_ask <= best_bid:
        return None
    if best_ask - best_bid >= 0.5:
        return None
    return (best_bid + best_ask) / 2.0


def _level_price(level: Any) -> float | None:
    """Parse a price from a WS book level dict or REST ``[price, size]`` row."""
    if isinstance(level, dict):
        raw = level.get("price")
    elif isinstance(level, (list, tuple)) and level:
        raw = level[0]
    else:
        return None
    try:
        return float(raw)
    except (ValueError, TypeError):
        return None


def best_ask_from_book_side_levels(asks: list[Any]) -> float | None:
    """Return the lowest ask price from REST/WS ask levels, if tradeable.

    Args:
        asks: Ask levels as dicts with ``price`` or ``[price, size]`` rows.

    Returns:
        Best ask in ``(0, 1)``, or ``None`` when the book has no usable ask
        (empty, unparseable, or placeholder ``>= 1.0``).
    """
    ask_prices = [p for p in (_level_price(a) for a in asks) if p is not None]
    if not ask_prices:
        return None
    best_ask = min(ask_prices)
    if best_ask <= 0 or best_ask >= 1.0:
        return None
    return best_ask


def mark_from_book_side_levels(
    bids: list[Any],
    asks: list[Any],
    *,
    last_trade_price: float | None = None,
) -> float | None:
    """Derive a mark from full bid/ask level lists (WS or REST shapes).

    Scans for the highest bid and lowest ask regardless of array order
    (the CLOB has been observed sorting levels worst-first). When only
    asks are present, uses the best ask alone. ``last_trade_price`` is
    consulted only when both sides are empty.
    """
    bid_prices = [p for p in (_level_price(b) for b in bids) if p is not None]
    ask_prices = [p for p in (_level_price(a) for a in asks) if p is not None]

    if bid_prices and ask_prices:
        return mark_from_top_of_book(max(bid_prices), min(ask_prices))
    if ask_prices:
        best_ask = min(ask_prices)
        if best_ask <= 0 or best_ask >= 1.0:
            return None
        return best_ask
    if last_trade_price is not None:
        return last_trade_price
    return None


def is_plausible_mark_for_entry(entry_price: float, mark: float) -> bool:
    """Return whether *mark* is trustworthy relative to *entry_price*.

    Guards against REST ``/midpoint`` (and stale ticks) returning a bogus
    ``0.5`` on penny illiquid NO legs whose real tradable price never left
    the entry neighbourhood — the path that inflated closed P&L in the
    2026-07-09 incident even after the monitor fired a take-profit signal.
    """
    if entry_price <= 0:
        return True
    if entry_price >= 0.05:
        return True
    if abs(mark - 0.5) < 0.02:
        return False
    return mark <= entry_price + 0.15


__all__ = [
    "best_ask_from_book_side_levels",
    "is_plausible_mark_for_entry",
    "mark_from_book_side_levels",
    "mark_from_top_of_book",
]
