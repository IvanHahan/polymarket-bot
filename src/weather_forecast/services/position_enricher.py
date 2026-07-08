"""Read-only helper that merges live PnL prices from Redis into positions.

The DB stores ``current_price`` only at the time of the
last write. The position monitor writes live midpoints to
Redis on every WS tick (see
:class:`~weather_forecast.services.pnl_cache.PnlCache`).
The enricher pulls those values at read time and patches
each open leg's ``current_price`` so the operator UI sees
up-to-the-second PnL.

This module is a thin layer over :class:`PnlCache`; it
exists so the batching logic (``enrich_many`` does a
single ``MGET`` for any number of positions) is reused by
every caller. :class:`PositionCrud` is deliberately kept
DB-only — the enricher is applied at the service boundary
(the operator service) so the trading service, resolver,
and monitor can keep their DB-only view.

Read-only by design: the enricher never writes to Redis
and never raises. A missing or failed Redis read leaves
the leg's ``current_price`` at its DB value (the entry
price on a fresh position, or the last persisted tick).
"""

from __future__ import annotations

import dataclasses
from typing import TYPE_CHECKING

from loguru import logger

if TYPE_CHECKING:
    from weather_forecast.models.position import Position, PositionLeg
    from weather_forecast.services.pnl_cache import PnlCache


@dataclasses.dataclass(frozen=True, slots=True)
class PositionEnricher:
    """Read-only helper: merges Redis PnL prices into DB-loaded positions.

    A frozen dataclass wrapping a single
    :class:`PnlCache`. Construction is cheap; the enricher
    is meant to be built once in
    :func:`weather_forecast.main._build_services` and
    reused for every read in the operator service.

    Example:
        >>> enricher = PositionEnricher(pnl_cache=cache)
        >>> positions = await crud.get_open_positions()
        >>> enriched = await enricher.enrich_many(positions)
        >>> for pos in enriched:
        ...     for leg in pos.open_legs:
        ...         print(leg.id, leg.current_price)
    """

    pnl_cache: PnlCache

    async def enrich(self, position: Position) -> Position:
        """Patch *position*'s open legs' ``current_price`` from Redis.

        Closed legs are untouched (their ``current_price``
        is ``None`` and ``exit_price`` is the source of
        truth, already in the DB). A Redis error or missing
        key leaves the leg unchanged; the method never
        raises.

        Args:
            position: A :class:`Position` as returned by
                :class:`PositionCrud`. May be modified in
                place (its open legs are Pydantic frozen
                models, mutated via ``object.__setattr__``).

        Returns:
            The same :class:`Position`, with each open
            leg's ``current_price`` replaced by the Redis
            value where present.
        """
        enriched = await self.enrich_many([position])
        return enriched[0]

    async def enrich_many(self, positions: list[Position]) -> list[Position]:
        """Batch-enrich *positions* with a single ``MGET``.

        Collects every open-leg id across the input list,
        issues one :meth:`PnlCache.read_many` (single
        Redis round-trip), then patches each leg in
        place. Single RTT for any batch size.

        Args:
            positions: A list of :class:`Position` objects
                as returned by :class:`PositionCrud`. The
                list is mutated in place; the same list is
                returned for chaining.

        Returns:
            The same list of positions, with every open
            leg's ``current_price`` replaced by the Redis
            value where present.
        """
        leg_to_leg: dict[int, PositionLeg] = {}
        for pos in positions:
            for leg in pos.legs:
                if leg.status == "open":
                    leg_to_leg[leg.id] = leg
        if not leg_to_leg:
            return positions

        prices = await self.pnl_cache.read_many(list(leg_to_leg.keys()))
        for leg_id, leg in leg_to_leg.items():
            live = prices.get(leg_id)
            if live is None:
                continue
            # Pydantic frozen model — use object.__setattr__
            # (the canonical Pydantic idiom for in-place
            # mutation of a frozen model; safe because the
            # model is local to this service). The same
            # trick is used in PositionMonitorService._apply_tick.
            object.__setattr__(leg, "current_price", live)
        if prices:
            logger.debug(
                "PositionEnricher: patched {} of {} leg(s) from Redis",
                len(prices),
                len(leg_to_leg),
            )
        return positions


__all__ = ["PositionEnricher"]
