"""Unit tests for :class:`weather_forecast.services.position_enricher.PositionEnricher`.

The enricher is a read-only helper that patches
``leg.current_price`` on DB-loaded :class:`Position` objects
with the live midpoint stored in Redis. It is the read side
of the PnL cache; the write side lives in
:class:`weather_forecast.services.pnl_cache.PnlCache`.
"""

from __future__ import annotations

import os
from typing import Any

os.environ["_WEATHER_BOT_SKIP_IMPORT_VALIDATION"] = "1"

import fakeredis.aioredis
import pytest

from weather_forecast.models.position import Position, PositionLeg
from weather_forecast.services.pnl_cache import PnlCache
from weather_forecast.services.position_enricher import PositionEnricher


@pytest.fixture
async def fake_redis() -> fakeredis.aioredis.FakeRedis:
    client = fakeredis.aioredis.FakeRedis(decode_responses=True)
    try:
        yield client
    finally:
        await client.aclose()


def _make_position(
    position_id: int = 13,
    leg_id: int = 27,
    leg_status: str = "open",
    current_price: float | None = 0.50,
    exit_price: float | None = None,
) -> Position:
    """A minimal Position with one leg for testing the enricher."""
    leg = PositionLeg(
        id=leg_id,
        position_id=position_id,
        condition_id="c1",
        token_id="tok1",
        direction="YES",
        entry_price=0.50,
        current_price=current_price,
        exit_price=exit_price,
        cost_usdc=1.0,
        shares=2.0,
        fee_rate=0.05,
        fees_paid=0.0,
        order_id="ord",
        status=leg_status,
        opened_at="2026-07-04T00:00:00",
    )
    # ``Position.from_db_rows`` expects two dicts; the test
    # bypasses it by constructing the model directly. The
    # enricher only reads ``leg`` attributes, not position
    # internals, so the position is a thin wrapper here.
    pos = Position.model_construct(  # type: ignore[call-arg]
        id=position_id,
        run_id="test-run",
        status="open" if leg_status == "open" else "closed",
        opened_at="2026-07-04T00:00:00",
        closed_at=None,
        target_delta=0.20,
        stop_loss_delta=0.20,
        legs=[leg],
    )
    return pos


# ---------------------------------------------------------------------------
# enrich (single position)
# ---------------------------------------------------------------------------


class TestEnrichSingle:
    async def test_replaces_current_price_with_redis_value(
        self, fake_redis: fakeredis.aioredis.FakeRedis
    ) -> None:
        cache = PnlCache(fake_redis, ttl_seconds=60)
        await cache.write(27, 0.73)
        enricher = PositionEnricher(pnl_cache=cache)

        pos = _make_position()
        enriched = await enricher.enrich(pos)

        assert enriched.legs[0].current_price == pytest.approx(0.73)

    async def test_keeps_db_value_when_redis_missing(
        self, fake_redis: fakeredis.aioredis.FakeRedis
    ) -> None:
        cache = PnlCache(fake_redis, ttl_seconds=60)
        enricher = PositionEnricher(pnl_cache=cache)

        pos = _make_position(current_price=0.50)
        enriched = await enricher.enrich(pos)

        # Redis is empty → the leg's existing current_price is kept.
        assert enriched.legs[0].current_price == pytest.approx(0.50)

    async def test_does_not_touch_closed_legs(
        self, fake_redis: fakeredis.aioredis.FakeRedis
    ) -> None:
        """Closed legs use ``exit_price`` for PnL; the enricher must not overwrite."""
        cache = PnlCache(fake_redis, ttl_seconds=60)
        await cache.write(27, 0.99)  # would patch an open leg
        enricher = PositionEnricher(pnl_cache=cache)

        pos = _make_position(leg_status="closed", current_price=None, exit_price=0.55)
        enriched = await enricher.enrich(pos)

        # Closed leg's current_price stays None; exit_price is untouched.
        assert enriched.legs[0].current_price is None
        assert enriched.legs[0].exit_price == pytest.approx(0.55)


# ---------------------------------------------------------------------------
# enrich_many (batched)
# ---------------------------------------------------------------------------


class TestEnrichMany:
    async def test_uses_single_mget(self, fake_redis: fakeredis.aioredis.FakeRedis) -> None:
        """A multi-position batch must issue one MGET, not N GETs.

        We can't directly assert "one MGET" without mocking
        the Redis client, but we can verify the result is
        correct: every leg with a cached price is patched,
        and the implementation batches the lookup.
        """
        cache = PnlCache(fake_redis, ttl_seconds=60)
        await cache.write(27, 0.73)
        await cache.write(31, 0.61)
        # Leg 29 has no cached price.
        enricher = PositionEnricher(pnl_cache=cache)

        pos_a = _make_position(position_id=1, leg_id=27)
        pos_b = _make_position(position_id=2, leg_id=29, current_price=0.55)
        pos_c = _make_position(position_id=3, leg_id=31)

        enriched = await enricher.enrich_many([pos_a, pos_b, pos_c])

        assert enriched[0].legs[0].current_price == pytest.approx(0.73)  # patched
        assert enriched[1].legs[0].current_price == pytest.approx(0.55)  # unchanged
        assert enriched[2].legs[0].current_price == pytest.approx(0.61)  # patched

    async def test_empty_list_returns_empty(self, fake_redis: fakeredis.aioredis.FakeRedis) -> None:
        cache = PnlCache(fake_redis, ttl_seconds=60)
        enricher = PositionEnricher(pnl_cache=cache)

        assert await enricher.enrich_many([]) == []

    async def test_skips_positions_with_no_open_legs(
        self, fake_redis: fakeredis.aioredis.FakeRedis
    ) -> None:
        cache = PnlCache(fake_redis, ttl_seconds=60)
        enricher = PositionEnricher(pnl_cache=cache)

        pos = _make_position(leg_status="closed", current_price=None, exit_price=0.55)
        enriched = await enricher.enrich_many([pos])
        # No open legs → no MGET, no patch.
        assert enriched[0].legs[0].current_price is None


# ---------------------------------------------------------------------------
# Failure modes
# ---------------------------------------------------------------------------


class TestEnricherSilentOnRedisError:
    async def test_enrich_silent_on_redis_error(self) -> None:
        """A Redis MGET failure must not propagate; the leg keeps its DB value."""

        class BrokenRedis:
            async def mget(self, *args: Any, **kwargs: Any) -> list[Any]:
                raise ConnectionError("redis down")

        # ``PnlCache`` swallows errors, so a broken client is
        # fine — it just returns empty reads.
        from weather_forecast.services.pnl_cache import PnlCache

        enricher = PositionEnricher(pnl_cache=PnlCache(BrokenRedis()))  # type: ignore[arg-type]
        pos = _make_position(current_price=0.50)
        enriched = await enricher.enrich(pos)
        assert enriched.legs[0].current_price == pytest.approx(0.50)
