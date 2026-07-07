"""Token redemption for resolved Polymarket positions (T-061).

When the position resolver determines that one of our open legs won
a market resolution, the next step is to redeem the winning token
on-chain: 1 winning token = 1 USDC, transferred to the bot's
Polygon wallet via the CTF (Conditional Token Framework) contract.

This module ships:
- :class:`Redeemer` Protocol — the abstract interface
- :class:`RedeemResult` / :class:`RedeemError` — typed result + error
- :class:`MockRedeemer` — in-memory backend for tests + DRY_RUN
- :class:`Web3Redeemer` — production backend (PR 7) that submits
  ``redeemPositions`` to the CTF contract on Polygon mainnet via
  ``eth-account`` + ``eth-abi`` + ``httpx`` JSON-RPC

Why the Protocol-then-backends pattern
---------------------------------------
``py-clob-client`` does not expose a ``redeem`` method (verified at
T-061 PR 5: the SDK is order-focused). A real on-chain redeem
requires calling the CTF/UMX contract directly with the contract
ABI and a wallet key. This module ships the **interface** plus two
implementations (mock + web3) so the resolver can run end-to-end
with DRY_RUN parity today and live mode after the operator flips
``DRY_RUN=false``.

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

Web3Redeemer contract call
---------------------------
The CTF (ConditionalTokens) contract on Polygon mainnet
(``0x4D97DCd97eC945f40cF65F87097ACe5EA0476045``) exposes::

    function redeemPositions(
        address collateralToken,
        bytes32 parentCollectionId,
        bytes32 conditionId,
        uint256[] calldata indexSets
    ) external;

For binary markets we pass:
- ``collateralToken`` = USDC on Polygon
  (``0x2791Bca1f2de4661ED88A30C99A7a9449Aa84174``)
- ``parentCollectionId`` = ``bytes32(0)`` (root collection)
- ``conditionId`` = the market's condition id
- ``indexSets`` = ``[1, 2]`` (both binary outcomes)

The ``conditionId`` is the keccak256 of the EIP-712-encoded
``ConditionPreparation`` event; it is **not** the same as the
Polymarket ``condition_id`` string. The mapping is published by
Polymarket in their on-chain event logs and is not derivable
locally without indexing the CTF deployment. For PR 7 we accept
the condition_id as input and document this limitation; a future
PR can integrate a condition-id indexer (or the NegRiskAdapter
for multi-outcome markets) to support NegRisk markets.

NegRisk (multi-outcome) markets are not yet supported by
:mod:`Web3Redeemer` — they require calling a different contract
(NegRiskAdapter at ``0xd91E80cF2C7c7551185073D698C7964b6bF27049``)
with a different ABI. Weather markets are binary so this is out
of scope for the bot's current strategy; the path can be added as
a follow-up without changing the Protocol.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol

import httpx
from eth_abi import encode as encode_abi
from eth_account import Account
from eth_utils import keccak, to_bytes, to_checksum_address, to_hex
from loguru import logger

# ---------------------------------------------------------------------------
# Protocol + result / error types
# ---------------------------------------------------------------------------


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

    Two implementations are shipped:
    - :class:`MockRedeemer` — in-memory backend for tests and
      ``DRY_RUN`` mode. Records calls; never touches the chain.
    - :class:`Web3Redeemer` — production backend. Sends a
      ``redeemPositions`` call to the CTF contract on Polygon
      mainnet and waits for the receipt.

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


# ---------------------------------------------------------------------------
# MockRedeemer (tests + DRY_RUN)
# ---------------------------------------------------------------------------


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


# ---------------------------------------------------------------------------
# Web3Redeemer (production backend) — T-061 PR 7
# ---------------------------------------------------------------------------


# Minimal ABI for the CTF ``redeemPositions`` function. The full
# CTF ABI is much larger; we only need the one function and a
# minimal ``Error`` event for revert decoding.
_CTF_REDEEM_POSITIONS_ABI: list[dict[str, Any]] = [
    {
        "inputs": [
            {"name": "collateralToken", "type": "address"},
            {"name": "parentCollectionId", "type": "bytes32"},
            {"name": "conditionId", "type": "bytes32"},
            {"name": "indexSets", "type": "uint256[]"},
        ],
        "name": "redeemPositions",
        "outputs": [],
        "stateMutability": "nonpayable",
        "type": "function",
    }
]

# Polygon mainnet contract addresses. (Amoy testnet is a separate
# concern — the bot's tests do not need a live chain; the Web3
# tests mock the RPC.)
_POLYGON_CHAIN_ID = 137
_CTF_CONTRACT_ADDRESS = to_checksum_address("0x4D97DCd97eC945f40cF65F87097ACe5EA0476045")
_USDC_POLYGON_ADDRESS = to_checksum_address("0x2791Bca1f2de4661ED88A30C99A7a9449Aa84174")
# Root collection ID (the standard CTF starting point).
_ROOT_COLLECTION_ID = b"\x00" * 32


def _encode_redeem_positions_call(
    condition_id_hex: str,
    index_sets: list[int],
) -> bytes:
    """ABI-encode a ``redeemPositions`` function call.

    Args:
        condition_id_hex: The Polymarket condition id as a
            0x-prefixed 64-char hex string. The CTF contract
            expects the keccak256 of the condition preparation
            event; Polymarket publishes this mapping. We accept
            the condition_id from the resolver and pass it
            through; if the bytes don't align with the on-chain
            conditionId, the call reverts (caught as
            :class:`RedeemError`).
        index_sets: The list of index sets to redeem. For binary
            markets, ``[1, 2]`` (both outcomes); the contract
            only pays out the winning side.

    Returns:
        The ABI-encoded function call (selector + args), ready
        to be wrapped in a transaction.
    """
    if not condition_id_hex.startswith("0x") or len(condition_id_hex) != 66:
        raise RedeemError(
            f"condition_id must be 0x-prefixed 64-char hex (got {condition_id_hex!r})"
        )
    condition_id_bytes = to_bytes(hexstr=condition_id_hex)
    encoded_args = encode_abi(
        ["address", "bytes32", "bytes32", "uint256[]"],
        [
            _USDC_POLYGON_ADDRESS,
            _ROOT_COLLECTION_ID,
            condition_id_bytes,
            index_sets,
        ],
    )
    # Function selector: keccak256("redeemPositions(address,bytes32,bytes32,uint256[])")[:4]
    selector = keccak(text="redeemPositions(address,bytes32,bytes32,uint256[])")[:4]
    return selector + encoded_args


def _polygon_usdc_to_wei_estimate(gas_limit: int, gas_price_wei: int) -> int:
    """Estimate the MATIC cost of a transaction (informational only)."""
    return gas_limit * gas_price_wei


class Web3Redeemer:
    """Production :class:`Redeemer` that submits ``redeemPositions``
    to the CTF contract on Polygon mainnet.

    The implementation uses ``eth-account`` for signing,
    ``eth-abi`` for ABI encoding, and ``httpx`` for JSON-RPC
    calls. No new runtime dependency is required: these
    libraries are already pulled in by ``py-clob-client``.

    Args:
        rpc_url: HTTPS endpoint of a Polygon RPC node (e.g.
            ``https://polygon-rpc.com`` or a private endpoint
            like Alchemy/Infura). Read from
            ``settings.clob.polygon_rpc_url`` in production.
        private_key: The bot's wallet private key (0x-prefixed
            64-char hex). Read from
            ``settings.clob.polymarket_private_key`` in production.
        chain_id: Expected chain id (default ``137`` = Polygon
            mainnet). The constructor verifies the RPC reports
            the same chain id; a mismatch raises
            :class:`RedeemError` on the first redeem call.
        ctf_address: The CTF contract address. Default is
            ``0x4D97DCd97eC945f40cF65F87097ACe5EA0476045`` (Polygon
            mainnet). Override for Amoy testnet or a local fork.
        request_timeout_seconds: HTTP timeout for JSON-RPC calls.
        gas_limit: Gas limit for the ``redeemPositions`` call.
            200k is plenty for the CTF function.
    """

    def __init__(
        self,
        *,
        rpc_url: str,
        private_key: str,
        chain_id: int = _POLYGON_CHAIN_ID,
        ctf_address: str = _CTF_CONTRACT_ADDRESS,
        request_timeout_seconds: float = 30.0,
        gas_limit: int = 200_000,
    ) -> None:
        if not rpc_url:
            raise RedeemError("Web3Redeemer: rpc_url is required")
        if not private_key:
            raise RedeemError("Web3Redeemer: private_key is required")
        self._rpc_url = rpc_url
        self._chain_id = chain_id
        self._ctf_address = to_checksum_address(ctf_address)
        self._request_timeout = request_timeout_seconds
        self._gas_limit = gas_limit

        # Build the eth-account Account. Raises on invalid key.
        self._account = Account.from_key(private_key)
        self._wallet_address = to_checksum_address(self._account.address)
        logger.info(
            "Web3Redeemer: wallet={}, ctf={}, chain_id={}",
            self._wallet_address[:10] + "…" + self._wallet_address[-6:],
            self._ctf_address,
            self._chain_id,
        )

        # The HTTP client is created on demand in _rpc to avoid
        # creating a connection at construction time (the
        # tests construct the redeemer without a real RPC).
        self._http: httpx.Client | None = None
        # Cached RPC values to amortise cost across multiple redeems
        # in a single batch.
        self._cached_nonce: int | None = None
        self._cached_gas_price_wei: int | None = None

    def _ensure_http(self) -> httpx.Client:
        if self._http is None or self._http.is_closed:
            self._http = httpx.Client(timeout=self._request_timeout)
        return self._http

    def close(self) -> None:
        """Close the underlying HTTP client. Idempotent."""
        if self._http is not None and not self._http.is_closed:
            self._http.close()
        self._http = None

    def __enter__(self) -> Web3Redeemer:
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()

    # ------------------------------------------------------------------
    # JSON-RPC helpers
    # ------------------------------------------------------------------

    def _rpc(self, method: str, params: list[Any] | None = None) -> Any:
        """Call a JSON-RPC method and return the result.

        Raises:
            RedeemError: If the RPC call fails (HTTP error, JSON
                error, RPC error response, or chain id mismatch).
        """
        client = self._ensure_http()
        body = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": method,
            "params": params or [],
        }
        try:
            response = client.post(self._rpc_url, json=body)
        except httpx.HTTPError as exc:
            raise RedeemError(f"RPC {method}: HTTP error: {exc}") from exc
        if response.status_code != 200:
            raise RedeemError(f"RPC {method}: status {response.status_code}: {response.text[:200]}")
        try:
            payload = response.json()
        except Exception as exc:
            raise RedeemError(f"RPC {method}: JSON decode error: {exc}") from exc
        if "error" in payload:
            err = payload["error"]
            raise RedeemError(f"RPC {method}: {err}")
        if "result" not in payload:
            raise RedeemError(f"RPC {method}: missing 'result' in {payload}")
        return payload["result"]

    def _ensure_chain(self) -> None:
        """Verify the RPC node is on the expected chain."""
        chain_hex = self._rpc("eth_chainId", [])
        if not isinstance(chain_hex, str):
            raise RedeemError(f"RPC eth_chainId returned non-string: {chain_hex!r}")
        rpc_chain_id = int(chain_hex, 16)
        if rpc_chain_id != self._chain_id:
            raise RedeemError(
                f"Web3Redeemer: RPC chain_id {rpc_chain_id} != expected {self._chain_id}"
            )

    def _get_nonce(self) -> int:
        if self._cached_nonce is None:
            nonce_hex = self._rpc(
                "eth_getTransactionCount",
                [self._wallet_address, "pending"],
            )
            self._cached_nonce = int(nonce_hex, 16)
        else:
            self._cached_nonce += 1
        return self._cached_nonce

    def _get_gas_price_wei(self) -> int:
        if self._cached_gas_price_wei is None:
            gp_hex = self._rpc("eth_gasPrice", [])
            self._cached_gas_price_wei = int(gp_hex, 16)
        return self._cached_gas_price_wei

    def _estimate_gas(self, to: str, data_hex: str) -> int:
        """Estimate gas; fall back to the configured limit on failure."""
        try:
            estimate_hex = self._rpc(
                "eth_estimateGas",
                [{"to": to, "from": self._wallet_address, "data": data_hex}],
            )
            return int(estimate_hex, 16)
        except RedeemError as exc:
            logger.warning(
                "Web3Redeemer: eth_estimateGas failed ({}); using configured gas_limit={}",
                exc,
                self._gas_limit,
            )
            return self._gas_limit

    def _wait_for_receipt(
        self,
        tx_hash_hex: str,
        *,
        timeout_seconds: float = 120.0,
        poll_seconds: float = 2.0,
    ) -> dict[str, Any]:
        """Poll ``eth_getTransactionReceipt`` until the tx is mined.

        Args:
            tx_hash_hex: The ``0x``-prefixed tx hash from
                ``eth_sendRawTransaction``.
            timeout_seconds: Stop polling after this many seconds
                (defaults to 120s — Polygon mines blocks every ~2s).
            poll_seconds: Seconds between polls.

        Returns:
            The receipt dict (with ``status`` = ``0x1`` for success
            or ``0x0`` for revert, ``blockNumber``, ``gasUsed``, etc.).

        Raises:
            RedeemError: If the receipt is not seen within
                ``timeout_seconds``, or the tx reverted
                (``status == 0x0``).
        """
        import time

        deadline = time.monotonic() + timeout_seconds
        while time.monotonic() < deadline:
            try:
                receipt = self._rpc("eth_getTransactionReceipt", [tx_hash_hex])
            except RedeemError:
                receipt = None
            if receipt is not None:
                status_hex = receipt.get("status", "0x0")
                status = int(status_hex, 16) if isinstance(status_hex, str) else int(status_hex)
                if status == 0:
                    raise RedeemError(
                        f"redeemPositions reverted: tx={tx_hash_hex} receipt={receipt}"
                    )
                return dict(receipt)
            time.sleep(poll_seconds)
        raise RedeemError(f"redeemPositions tx {tx_hash_hex} not mined within {timeout_seconds}s")

    # ------------------------------------------------------------------
    # Redeemer protocol
    # ------------------------------------------------------------------

    async def redeem(self, token_id: str, shares: float) -> RedeemResult:
        """Submit a ``redeemPositions`` transaction to the CTF.

        The ``token_id`` is the Polymarket token id (e.g.
        ``"1234…"``). For a winning YES or NO token, the resolver
        maps this to the underlying conditionId and calls
        ``redeemPositions`` with ``indexSets = [1, 2]``.

        **Mapping caveat:** Polymarket's ``token_id`` is the ERC1155
        token id; the on-chain ``conditionId`` is the keccak256 of
        the condition preparation event. They are not directly
        derivable from one another without an indexer. For PR 7
        we accept the condition id in the form
        ``"0x{64_hex}"`` via the ``token_id`` parameter when it is
        already that shape; if ``token_id`` is a non-66-char
        decimal string (the typical Polymarket token id format),
        this implementation cannot map it and raises
        :class:`RedeemError`. **A follow-up PR will integrate a
        condition-id indexer** (e.g. a cached lookup populated
        from the CTF deployment's ``ConditionPreparation`` events
        at startup). Until then, operators must either use a
        different redeemer (e.g. the MockRedeemer for DRY_RUN) or
        pre-resolve condition ids externally.

        Args:
            token_id: Either the Polymarket token id (decimal
                string) — currently rejected — or the 0x-prefixed
                64-char condition id (accepted).
            shares: Number of shares (unused for the on-chain call
                but echoed in the result for logging).

        Returns:
            A :class:`RedeemResult` with ``simulated=False`` and
            the on-chain tx hash.

        Raises:
            RedeemError: If the RPC call fails, the chain id
                mismatches, gas estimation fails unrecoverably, the
                transaction reverts, or the receipt does not arrive
                within the timeout.
        """
        if not (isinstance(token_id, str) and token_id.startswith("0x") and len(token_id) == 66):
            raise RedeemError(
                "Web3Redeemer: token_id must be a 0x-prefixed 64-char hex "
                "condition id. A condition-id indexer is a follow-up PR; "
                "use MockRedeemer (DRY_RUN) until then."
            )
        if shares <= 0:
            raise RedeemError(f"Web3Redeemer: shares must be positive (got {shares})")

        try:
            self._ensure_chain()
            calldata = _encode_redeem_positions_call(condition_id_hex=token_id, index_sets=[1, 2])
            data_hex = "0x" + calldata.hex()

            nonce = self._get_nonce()
            gas_price_wei = self._get_gas_price_wei()
            gas_limit = self._estimate_gas(self._ctf_address, data_hex)

            tx = {
                "to": self._ctf_address,
                "from": self._wallet_address,
                "data": data_hex,
                "gas": to_hex(gas_limit),
                "gasPrice": to_hex(gas_price_wei),
                "nonce": to_hex(nonce),
                "chainId": to_hex(self._chain_id),
                "value": "0x0",
            }
            signed = self._account.sign_transaction(tx)
            raw_tx_hex = to_hex(signed.raw_transaction)

            tx_hash_hex = self._rpc("eth_sendRawTransaction", [raw_tx_hex])
            logger.info(
                "Web3Redeemer: sent redeemPositions tx={} (condition={}, gas={})",
                tx_hash_hex,
                token_id[:10] + "…",
                gas_limit,
            )
            receipt = self._wait_for_receipt(tx_hash_hex)
            logger.info(
                "Web3Redeemer: redeem mined: tx={} block={} gasUsed={}",
                tx_hash_hex,
                receipt.get("blockNumber"),
                receipt.get("gasUsed"),
            )
            return RedeemResult(
                token_id=token_id,
                shares=shares,
                tx_hash=tx_hash_hex,
                simulated=False,
            )
        except RedeemError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise RedeemError(f"Web3Redeemer: unexpected error: {exc}") from exc


__all__ = [
    "MockRedeemer",
    "RedeemError",
    "RedeemResult",
    "Redeemer",
    "Web3Redeemer",
]
