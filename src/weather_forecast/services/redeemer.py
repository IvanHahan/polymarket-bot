"""Token redemption for resolved Polymarket positions (T-061 PR 5).

When the position resolver determines that one of our open legs won
a market resolution, the next step is to redeem the winning token
on-chain: 1 winning token = 1 USDC, transferred to the bot's
Polygon wallet via the CTF (Conditional Token Framework) exchange
contract (the ``UMX`` proxy on mainnet).

Why this module is a thin Protocol
-----------------------------------
``py-clob-client`` does not expose a ``redeem`` method (verified
at T-061 PR 5: the official SDK is order-focused). A real on-chain
redeem requires calling the CTF/UMX contract directly via ``web3.py``
with the contract ABI and a wallet key — a meaningful chunk of
separate work involving ABI sourcing, gas estimation, transaction
broadcasting, and receipt waiting.

This module ships the **interface** and a **mock implementation**
that records calls, so the resolver can ship its full flow (DB
write + redeem + retry + DRY_RUN gate + failure event) today. A
future PR will add the real ``web3.py`` implementation as a
drop-in replacement for :class:`MockRedeemer`.

Protocol contract
-----------------
The :class:`Redeemer` Protocol defines a single async method,
:meth:`Redeemer.redeem`. Implementations return :class:`RedeemResult`
indicating success (with the on-chain tx hash) or failure (with a
typed error). The resolver wraps the call in a retry loop with
exponential backoff (``ResolverConfig.redeem_retry_delays``); after
exhausting all retries, it emits :attr:`EventType.POSITION_REDEEM_FAILED`
and marks the leg as ``redeem_failed`` (a transient state visible
to the operator's status screen).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True)
class RedeemResult:
    """The outcome of one :meth:`Redeemer.redeem` call.

    Attributes:
        token_id: The Polymarket token id that was redeemed (echoed
            from the request for logging / operator display).
        shares: The number of shares redeemed (echoed for the same
            reason).
        tx_hash: The on-chain transaction hash on success (32-byte
            hex string, ``0x``-prefixed). ``None`` on failure.
        simulated: ``True`` if the redeem was simulated (DRY_RUN
            mode or mock backend); ``False`` if it was a real
            on-chain transaction. The DB persists this on the leg
            so the operator can tell simulated vs real outcomes
            apart in the status screen.
    """

    token_id: str
    shares: float
    tx_hash: str | None = None
    simulated: bool = False


class RedeemError(Exception):
    """Raised by :meth:`Redeemer.redeem` on a transient or permanent failure.

    Wraps the underlying error (RPC timeout, gas estimation failure,
    contract revert, etc.). The resolver's retry loop catches this
    and retries with exponential backoff per
    ``ResolverConfig.redeem_retry_delays``; after exhaustion, the
    leg is marked ``redeem_failed`` and
    :attr:`EventType.POSITION_REDEEM_FAILED` is emitted.
    """


class Redeemer(Protocol):
    """Abstract token-redemption backend.

    Two implementations are expected:
    - :class:`MockRedeemer` (this module) — for tests and
      ``DRY_RUN`` mode. Records calls in memory; never touches the
      chain. Configurable to fail on demand for retry tests.
    - The real ``web3.py``-based redeemer (future PR) — the
      production backend. Sends a ``redeemPositions`` call to the
      CTF/UMX contract and waits for the receipt.

    The resolver depends on the Protocol only; constructing it
    with any conformant implementation works.
    """

    async def redeem(self, token_id: str, shares: float) -> RedeemResult:
        """Redeem ``shares`` of the winning token ``token_id``.

        Args:
            token_id: The Polymarket token id (the YES or NO
                token of the resolved market, depending on which
                side won).
            shares: The number of shares to redeem. Equals
                ``PositionLeg.shares`` for winning legs (1 winning
                token = $1 USDC, so ``shares`` USDC is transferred
                to the wallet).

        Returns:
            A :class:`RedeemResult` describing the outcome.

        Raises:
            RedeemError: If the redeem could not be completed. The
                resolver will retry per
                ``ResolverConfig.redeem_retry_delays`` before giving
                up.
        """
        ...


class MockRedeemer:
    """In-memory :class:`Redeemer` for tests and ``DRY_RUN`` mode.

    Records every call in :attr:`calls` for assertions. Configurable
    to fail with a synthetic :class:`RedeemError` on the next
    ``fail_next`` call (via the ``fail_next_with`` constructor arg,
    or by appending to :attr:`fail_on_next_with`). Never touches
    the chain.

    Args:
        simulated: When ``True`` (the default), every returned
            :class:`RedeemResult` has ``simulated=True``. Set to
            ``False`` to simulate a real backend (e.g. for the
            future web3.py implementation's tests).
        tx_hash_prefix: Prefix for the synthetic tx hash (default
            ``"0xSIM"``). Useful to assert simulated vs real in
            tests.
        fail_on_next_with: Optional ``Exception`` to raise on the
            *next* :meth:`redeem` call, then clear. Tests can use
            this to simulate a transient failure followed by
            success on the retry.
    """

    def __init__(
        self,
        *,
        simulated: bool = True,
        tx_hash_prefix: str = "0xSIM",
        fail_on_next_with: Exception | None = None,
    ) -> None:
        self._simulated = simulated
        self._tx_hash_prefix = tx_hash_prefix
        self._fail_on_next_with: Exception | None = fail_on_next_with
        self.calls: list[tuple[str, float]] = []

    def queue_failure(self, exc: Exception) -> None:
        """Make the *next* :meth:`redeem` call raise ``exc``.

        The error is raised once and then cleared; subsequent calls
        succeed. Tests can call this multiple times to chain
        failures (one per retry attempt).
        """
        self._fail_on_next_with = exc

    def fail_forever(self, exc: Exception) -> None:
        """Make every :meth:`redeem` call raise ``exc`` until cleared.

        Use :meth:`clear_failures` to reset. Useful for testing the
        retry-exhausted path (POSITION_REDEEM_FAILED).
        """
        self._fail_on_next_with = exc
        self._fail_forever = True

    def clear_failures(self) -> None:
        """Stop raising on :meth:`redeem` calls."""
        self._fail_on_next_with = None
        self._fail_forever = False

    async def redeem(self, token_id: str, shares: float) -> RedeemResult:
        """Record the call and return a :class:`RedeemResult`.

        Raises:
            RedeemError: If a failure was queued (and not yet
                consumed) or if ``fail_forever`` is active.
        """
        if self._fail_on_next_with is not None:
            exc = self._fail_on_next_with
            if not getattr(self, "_fail_forever", False):
                self._fail_on_next_with = None
            raise exc

        self.calls.append((token_id, shares))
        # Generate a synthetic tx hash: prefix + token_id[:8] + counter
        tx_hash = f"{self._tx_hash_prefix}{token_id[:8]}{len(self.calls):04d}"
        return RedeemResult(
            token_id=token_id,
            shares=shares,
            tx_hash=tx_hash,
            simulated=self._simulated,
        )


__all__ = [
    "MockRedeemer",
    "RedeemError",
    "RedeemResult",
    "Redeemer",
]
