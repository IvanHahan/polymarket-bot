"""PostgresService — owns the shared async Postgres connection pool's lifecycle.

Wraps :func:`weather_forecast.db.postgres_async_backend.build_pool` so
the one shared :class:`psycopg_pool.AsyncConnectionPool` is opened,
schema-bootstrapped exactly once, and closed by the
:class:`~weather_forecast.services.registry.ServiceRegistry`, the same
way :class:`~weather_forecast.services.redis_service.RedisService`
owns the shared Redis connection.

Fixes a systemic deadlock: previously every call to
``get_async_connection()`` opened its own connection and re-ran the
full schema bootstrap DDL on it. Under normal concurrency — several
services opening connections independently — that DDL could run
concurrently against itself or against ordinary DML on the same
tables, and Postgres would occasionally resolve the resulting lock
cycle with ``DeadlockDetected``. Bootstrapping once here and pooling
connections after that removes DDL from the hot path entirely.

Unlike ``RedisService`` (whose ``.client`` is read once in
``main._build_services`` and passed around), this instance itself is
passed to every DB-touching service's constructor — ``TradingService``,
``PositionMonitorService``, ``PositionResolverService``,
``OperatorService``, ``TelegramNotifier`` — the same
constructor-injection convention already used for the shared Redis
client. Callers reach a pooled connection via
:meth:`connection` (typically through
:func:`weather_forecast.db.async_connection.db_connection`, which each
of those services calls with ``self._postgres``). There is
deliberately no module-level singleton here: passing the instance
explicitly means nothing needs to guess whether a pool is installed —
``None`` unambiguously means "no pool for this service" (sqlite
dev/test, or a unit test that didn't wire one up).

Registered only when ``Settings.database_url`` is a Postgres URL
(``main._build_services`` skips this service entirely, and passes
``postgres=None`` everywhere, for the sqlite dev/test path). Like
``RedisService``, it is registered early — right after ``RedisService``
/ ``EventBusService`` — so it starts before any DB-consuming service
and, since ``ServiceRegistry.stop_all()`` runs in reverse registration
order, closes only after those consumers have shut down.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from weather_forecast.services.service import Service, ServiceStatus

if TYPE_CHECKING:
    from contextlib import AbstractAsyncContextManager

    from psycopg import AsyncConnection
    from psycopg_pool import AsyncConnectionPool


class PostgresService(Service):
    """Owns the shared :class:`psycopg_pool.AsyncConnectionPool`'s lifecycle.

    Not a loop-owner — overrides :meth:`start` / :meth:`stop` directly
    (same shape as ``RedisService``) since opening/closing a pool is a
    point-in-time action, not a long-running task to own.
    """

    def __init__(self, database_url: str) -> None:
        """Initialize the service and build the (unopened) pool.

        Args:
            database_url: A ``postgresql://`` or ``postgres://`` URL.
                Building the pool object itself is synchronous and
                does no I/O (``open=False``) — the pool is actually
                opened, and the schema bootstrapped exactly once, in
                :meth:`start`.
        """
        super().__init__(service_id="postgres", name="Postgres")
        self._database_url = database_url
        self._pool: AsyncConnectionPool | None = None

    @property
    def pool(self) -> AsyncConnectionPool:
        """The shared connection pool.

        Raises:
            RuntimeError: If accessed before :meth:`start` has opened
                the pool, or after :meth:`stop` has closed it.
        """
        if self._pool is None:
            raise RuntimeError("PostgresService.pool accessed while stopped")
        return self._pool

    def connection(
        self, timeout: float | None = None
    ) -> AbstractAsyncContextManager[AsyncConnection]:
        """Async context manager borrowing one connection from the pool.

        Thin delegate to :meth:`psycopg_pool.AsyncConnectionPool.connection`
        so callers (via :func:`weather_forecast.db.async_connection.db_connection`)
        don't need to reach through ``.pool`` themselves. On exit, the
        transaction is committed (success) or rolled back (exception)
        and the connection is returned to the pool — see
        :meth:`psycopg_pool.AsyncConnectionPool.connection`.

        Raises:
            RuntimeError: If accessed before :meth:`start` has opened
                the pool, or after :meth:`stop` has closed it (via the
                :attr:`pool` property).
        """
        return self.pool.connection(timeout=timeout)

    async def _run(self) -> None:
        """Unused — PostgresService uses start/stop overrides (no task to own)."""
        raise NotImplementedError("PostgresService uses start/stop overrides")

    async def start(self) -> None:
        """Open the pool and bootstrap the schema once.

        Idempotent. The bootstrap runs inside the pool's own
        ``connection()`` context, which commits on clean exit — so a
        successful ``start()`` guarantees the schema exists before
        :attr:`pool` / :meth:`connection` become usable for every
        service holding a reference to this instance. If the
        bootstrap raises, the exception propagates: the registry
        catches it and marks this service ``FAILED`` — every service
        holding this (now half-initialized) instance will get a
        ``RuntimeError`` from :attr:`pool` on its next DB call, which
        its own broad ``except Exception`` handling logs and recovers
        from per the "one failure doesn't crash the service"
        convention (see e.g. ``PositionMonitorService._load_and_rebuild``).
        """
        if self.status == ServiceStatus.RUNNING:
            return
        self._mark_starting()
        from weather_forecast.db.postgres_async_backend import build_pool
        from weather_forecast.db.postgres_backend import ensure_schema_sql

        pool = self._pool or build_pool(self._database_url)
        await pool.open(wait=True)
        async with pool.connection() as conn:
            await conn.execute(ensure_schema_sql())
        self._pool = pool
        self._mark_running()

    async def stop(self) -> None:
        """Close the pool. Idempotent."""
        if self._pool is None:
            self._mark_stopped()
            return
        pool, self._pool = self._pool, None
        await pool.close()
        self._mark_stopped()


__all__ = ["PostgresService"]
