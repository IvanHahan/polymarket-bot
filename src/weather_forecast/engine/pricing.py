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


def _level_size(level: Any) -> float | None:
    """Parse a size from a WS book level dict or REST ``[price, size]`` row."""
    if isinstance(level, dict):
        raw = level.get("size")
    elif isinstance(level, (list, tuple)) and len(level) > 1:
        raw = level[1]
    else:
        return None
    try:
        return float(raw)
    except (ValueError, TypeError):
        return None


def buy_vwap_for_usdc(asks: list[Any], usdc: float) -> float | None:
    """Return the average price paid to BUY ``usdc`` worth by walking the asks.

    Placeholder asks at ``>= 1.0`` are ignored. A one-sided book (bids
    only) has no fillable price — its ``/midpoint`` is
    ``(best_bid + 1.0) / 2`` and must not be treated as tradeable.

    Args:
        asks: Ask levels as dicts with ``price``/``size`` or ``[price, size]`` rows.
        usdc: Amount of USDC to spend. Must be > 0.

    Returns:
        Volume-weighted fill price in ``(0, 1)``, or ``None`` when the
        visible asks cannot absorb ``usdc``.
    """
    if usdc <= 0:
        return None
    levels: list[tuple[float, float]] = []
    for level in asks:
        price = _level_price(level)
        size = _level_size(level)
        if price is None or size is None or not (0.0 < price < 1.0) or size <= 0:
            continue
        levels.append((price, size))
    remaining = usdc
    shares = 0.0
    for price, size in sorted(levels):
        take = min(remaining, price * size)
        shares += take / price
        remaining -= take
        if remaining <= 1e-9:
            return usdc / shares
    return None


def recent_buy_usdc(
    trades: list[Any],
    *,
    outcome: str,
    now_ts: float,
    window_seconds: float,
    near_price: float,
    price_band: float,
) -> float:
    """Sum USDC of recent BUY prints for ``outcome`` near ``near_price``.

    Resolution prints at ``>= 0.97`` are ignored. A resting ask with no
    prints returns ``0``.

    Args:
        trades: Data-API trade rows (``price``, ``size``, ``side``, ``outcome``, ``timestamp``).
        outcome: ``"YES"`` or ``"NO"``.
        now_ts: Current time, unix seconds.
        window_seconds: How far back a print still counts.
        near_price: Price the bot would pay.
        price_band: Maximum absolute distance from ``near_price``.

    Returns:
        USDC bought (``price * size``) inside the window and band.
    """
    if window_seconds <= 0 or price_band < 0:
        return 0.0
    wanted = outcome.upper()
    total = 0.0
    for trade in trades:
        if not isinstance(trade, dict):
            continue
        if str(trade.get("side", "")).upper() != "BUY":
            continue
        if str(trade.get("outcome", "")).upper() != wanted:
            continue
        try:
            price = float(trade["price"])
            size = float(trade["size"])
            ts = float(trade["timestamp"])
        except (KeyError, TypeError, ValueError):
            continue
        if ts > 10**12:
            ts /= 1000.0
        if price >= 0.97 or size <= 0:
            continue
        if abs(price - near_price) > price_band:
            continue
        if now_ts - window_seconds <= ts <= now_ts + 60:
            total += price * size
    return total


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
    "buy_vwap_for_usdc",
    "recent_buy_usdc",
    "is_plausible_mark_for_entry",
    "mark_from_book_side_levels",
    "mark_from_top_of_book",
]
