"""Redis-backed PnL cache for open position legs.

The position monitor's WebSocket sub-task receives a midpoint
price on every CLOB tick. The legacy path was to write that
price to the ``position_legs.current_price`` column on every
tick — a write per tick, per leg, that the operator's
``/refresh`` button could re-read to show live PnL.

This module moves that write to Redis:

- :meth:`PnlCache.write` — called by the position monitor
  and the operator's manual Refresh handler. ``SET pnl:leg:{id}``
  with a 7-day TTL.
- :meth:`PnlCache.read` / :meth:`PnlCache.read_many` — called
  by :class:`~weather_forecast.services.position_enricher.PositionEnricher`
  at position-load time to merge live prices into the DB view.
- :meth:`PnlCache.clear` — called by the trading service when
  a leg is closed, so the next refresh doesn't show stale data.

All read and write operations swallow Redis errors at
WARNING level and return as if the key were missing. PnL is
best-effort: a missed write means the UI shows the DB's
last-known price (the entry price on a fresh position, or
the previous tick's price if the DB had been updated).
The lock path is stricter — see :mod:`weather_forecast.db.position_lock`.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from loguru import logger

if TYPE_CHECKING:
    from redis.asyncio import Redis


# Default TTL for a per-leg price key (7 days). Long enough to
# outlive the strategy's longest forecast horizon; short enough
# that a position left abandoned by a crashed process eventually
# cleans up automatically. The trading service also ``DEL``s the
# key explicitly on close, so TTL only matters for orphans.
DEFAULT_TTL_SECONDS: int = 7 * 24 * 60 * 60


def _key(leg_id: int) -> str:
    """The Redis key for a leg's cached midpoint price."""
    return f"pnl:leg:{leg_id}"


class PnlCache:
    """Read/write the per-leg midpoint price in Redis.

    All public methods are best-effort: Redis errors are
    logged at WARNING and the method returns a value that
    means "no live price" (``None`` for reads, silent no-op
    for writes/clears). The caller never sees an exception.

    Args:
        redis: An open :class:`redis.asyncio.Redis` client.
        ttl_seconds: TTL for each ``SET`` operation. Default
            :data:`DEFAULT_TTL_SECONDS` (7 days).
    """

    __slots__ = ("_redis", "_ttl")

    def __init__(self, redis: Redis, ttl_seconds: int = DEFAULT_TTL_SECONDS) -> None:
        self._redis = redis
        self._ttl = ttl_seconds

    @property
    def ttl_seconds(self) -> int:
        """The TTL applied to every ``write`` call."""
        return self._ttl

    async def write(self, leg_id: int, price: float) -> None:
        """Cache *price* for *leg_id*. Silent on any Redis error.

        The position monitor's WS handler calls this on every
        tick. The fire-and-forget semantics mean a write that
        is in flight when the bot shuts down is simply lost —
        no retry, no buffering.
        """
        try:
            await self._redis.set(_key(leg_id), f"{price:.10f}", ex=self._ttl)
        except Exception:  # noqa: BLE001
            logger.warning("PnlCache: write failed for leg {}", leg_id)

    async def read(self, leg_id: int) -> float | None:
        """Read the cached price for *leg_id*, or ``None`` if absent / on error.

        Single-leg helper. Prefer :meth:`read_many` for batches
        (one ``MGET`` vs N round-trips).
        """
        result = await self.read_many([leg_id])
        return result.get(leg_id)

    async def read_many(self, leg_ids: list[int]) -> dict[int, float]:
        """Bulk-read prices for *leg_ids*. Returns a sparse dict.

        A ``MGET`` is issued regardless of how many IDs are
        passed; callers should always prefer this over a loop
        of :meth:`read`. The returned dict contains only the
        IDs that had a cached value (missing or invalid
        entries are silently omitted). On any Redis error an
        empty dict is returned.
        """
        if not leg_ids:
            return {}
        try:
            keys = [_key(lid) for lid in leg_ids]
            values = await self._redis.mget(keys)
        except Exception:  # noqa: BLE001
            logger.warning("PnlCache: read_many failed for {} legs", len(leg_ids))
            return {}
        out: dict[int, float] = {}
        for lid, val in zip(leg_ids, values, strict=True):
            if val is None:
                continue
            try:
                out[lid] = float(val)
            except (TypeError, ValueError):
                # Defensive: a corrupt value (e.g. a string the
                # writer set with extra whitespace) shouldn't
                # take down the enricher. Skip it; the caller
                # will see the DB's stale price.
                logger.warning("PnlCache: invalid price {!r} for leg {}", val, lid)
        return out

    async def clear(self, leg_id: int) -> None:
        """Delete the cached price for *leg_id*. Silent on any Redis error.

        Called by the trading service when a leg is closed.
        After this call, :meth:`read` for the same id returns
        ``None`` and the enricher falls back to the DB's
        ``current_price`` (which is ``None`` for closed legs,
        so the leg's ``exit_price`` is the only PnL source).
        """
        try:
            await self._redis.delete(_key(leg_id))
        except Exception:  # noqa: BLE001
            logger.warning("PnlCache: clear failed for leg {}", leg_id)


__all__ = ["DEFAULT_TTL_SECONDS", "PnlCache"]
