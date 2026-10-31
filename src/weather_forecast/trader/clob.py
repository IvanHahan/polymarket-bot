"""Polymarket CLOB API client wrapper.

Uses ``py-clob-client`` for authenticated operations (order signing and
submission) and ``httpx`` for read-only REST endpoints (midpoint, order-book
depth).  All trading is gated by the ``DRY_RUN`` setting.
"""

from __future__ import annotations

import time
from collections import deque

import httpx
from loguru import logger
from py_clob_client.client import ClobClient
from py_clob_client.clob_types import MarketOrderArgs, OrderType
from py_clob_client.constants import POLYGON
from py_clob_client.order_builder.constants import BUY, SELL
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

from weather_forecast.engine.fees import compute_taker_fee
from weather_forecast.engine.pricing import (
    best_ask_from_book_side_levels,
    buy_vwap_for_usdc,
    mark_from_book_side_levels,
    recent_buy_usdc,
)
from weather_forecast.models.trade import OrderResult, TradeSignal

# CLOB REST endpoints (read-only, no auth required)
_CLOB_HOST = "https://clob.polymarket.com"
_MIDPOINT_URL = f"{_CLOB_HOST}/midpoint"
_ORDER_BOOK_URL = f"{_CLOB_HOST}/book"
_DATA_TRADES_URL = "https://data-api.polymarket.com/trades"

# Rate-limiting: 60 requests / minute = 1 request / second average.
# We keep a rolling window of the last 60 request timestamps.
_MAX_REQUESTS_PER_MINUTE = 60
_REQUEST_WINDOW_SECONDS = 60

# Order parameter bounds (Polymarket constraints)
_MIN_PRICE = 0.01
_MAX_PRICE = 0.99


class OrderValidationError(Exception):
    """Raised when order parameters fail pre-submission validation."""


class WalletNotConfiguredError(Exception):
    """Raised when a live-mode operation requires a wallet key that is unset.

    The Polymarket private key is only required when ``DRY_RUN=false``.
    In dry-run mode the bot reads public CLOB data and never signs orders,
    so the key is intentionally optional.
    """


class ClobClientConfig(BaseSettings):
    """Configuration for :class:`ClobClientWrapper`.

    The dedicated config for the CLOB wrapper. The wrapper, the
    strategy, the trading service, and ``main.py`` all consume this
    class directly — no other module's config duplicates any of
    these fields.

    Subclass of :class:`BaseSettings` with an empty
    ``env_prefix`` so the standard Polymarket env vars
    (``POLYMARKET_PRIVATE_KEY``, ``POLYGON_RPC_URL``, ``DRY_RUN``,
    ``CLOB_DEFAULT_TYPE``, ``CLOB_TYPES_ALLOWED``) populate the
    config directly. The same values can also live under a ``clob:``
    section of ``config/default.yaml`` — env vars take precedence.

    Attributes:
        dry_run: When ``True`` the wrapper never signs orders; the SDK
            is not even initialised.
        polymarket_private_key: Wallet key for the live mode. Optional
            when ``dry_run`` is ``True``.
        polygon_rpc_url: RPC endpoint for the CLOB SDK.
        default_type: Polymarket order type used by default
            (e.g. ``"FOK"``).
        types_allowed: Whitelist of order types the bot may submit. An
            empty list means "use the wrapper's built-in default set".
    """

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        env_nested_delimiter="__",
        extra="ignore",
    )

    dry_run: bool = Field(default=True)
    polymarket_private_key: str | None = Field(default=None)
    polygon_rpc_url: str = Field(default="https://polygon-rpc.com")
    default_type: str = Field(default="FOK", min_length=1)
    types_allowed: list[str] = Field(default_factory=list)


class ClobClientWrapper:
    """Wraps Polymarket's CLOB SDK and lightweight ``httpx`` calls.

    Responsibilities:
        - Initialise ``py_clob_client.ClobClient`` with the wallet key
          (live mode only; skipped entirely in dry-run).
        - Read midpoint prices and order-book depth via ``httpx`` (no auth).
        - Validate orders before submission.
        - Place market orders (FOK) via the official SDK (or log in dry-run mode).
        - Enforce a 60 req/min rate limit across REST calls.

    Secrets handling:
        - The private key is passed to ``ClobClient`` but is **never** logged.
    """

    def __init__(self, config: ClobClientConfig) -> None:
        """Initialise the wrapper with its config.

        Args:
            config: Wrapper configuration (mode flag, credentials,
                order-type policy).

        Raises:
            WalletNotConfiguredError: If ``dry_run`` is ``False`` and
                ``polymarket_private_key`` is ``None``.
        """
        self._config = config
        self._dry_run = config.dry_run

        # Rolling window of REST request timestamps for rate limiting.
        self._request_timestamps: deque[float] = deque()

        if self._dry_run:
            # Paper-trading mode: read endpoints are public (raw httpx),
            # write endpoints are short-circuited, so the SDK is never used.
            self._client = None
            logger.info(
                "ClobClientWrapper initialised in DRY-RUN mode (wallet key not required)",
            )
            return

        if not config.polymarket_private_key:
            raise WalletNotConfiguredError(
                "polymarket_private_key is required when DRY_RUN=false",
            )

        # Initialise the official SDK client.
        # We truncate the wallet address (first/last 4 chars) for safe logging.
        self._client = ClobClient(
            host=_CLOB_HOST,
            key=config.polymarket_private_key,
            chain_id=POLYGON,
            funder=config.polygon_rpc_url,
        )

        # Derive API credentials (L2 key) — one-time operation per wallet.
        try:
            self._client.set_api_creds(self._client.create_or_derive_api_creds())
        except Exception as exc:  # noqa: BLE001
            logger.warning("Failed to derive API credentials: {}", exc)

        wallet_addr = getattr(self._client, "get_address", lambda: "unknown")()
        safe_addr = self._truncate_address(wallet_addr)
        logger.info(
            "ClobClientWrapper initialised (wallet={}, dry_run={})",
            safe_addr,
            self._dry_run,
        )

    @property
    def dry_run(self) -> bool:
        """Whether the wrapper short-circuits order submission."""
        return self._dry_run

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def get_midpoint_price(self, token_id: str) -> float:
        """Fetch the best midpoint price for a token from the CLOB API.

        Args:
            token_id: Polymarket token ID.

        Returns:
            Midpoint price in the range [0.01, 0.99].

        Raises:
            httpx.HTTPStatusError: On non-2xx response.
            httpx.RequestError: On network failure.
        """
        self._enforce_rate_limit()
        params = {"token_id": token_id}

        with httpx.Client(timeout=10.0) as client:
            response = client.get(_MIDPOINT_URL, params=params)
            response.raise_for_status()
            data = response.json()

        mid = float(data.get("mid", 0.0))
        logger.debug(
            "Midpoint price fetched: token_id={}... price={:.4f}",
            token_id[:8],
            mid,
        )
        return mid

    def get_mark_price(self, token_id: str) -> float | None:
        """Fetch a book-derived mark price, hardened against empty books.

        Unlike :meth:`get_midpoint_price` (REST ``/midpoint``), this scans
        the live ``/book`` bid/ask levels with the same degenerate-book
        guards as the WebSocket price monitor — avoiding bogus ``0.5``
        marks on illiquid penny tokens that inflated closed P&L when
        :class:`~weather_forecast.services.trading_service.TradingService`
        recorded take-profit exits.

        Args:
            token_id: Polymarket token ID.

        Returns:
            Mark price in ``[0.01, 0.99]``, or ``None`` when the book
            does not yield a trustworthy price.

        Raises:
            httpx.HTTPStatusError: On non-2xx response.
            httpx.RequestError: On network failure.
        """
        self._enforce_rate_limit()
        params = {"token_id": token_id}

        with httpx.Client(timeout=10.0) as client:
            response = client.get(_ORDER_BOOK_URL, params=params)
            response.raise_for_status()
            data = response.json()

        bids = data.get("bids", [])
        asks = data.get("asks", [])
        mark = mark_from_book_side_levels(bids, asks)
        if mark is None or not (_MIN_PRICE <= mark <= _MAX_PRICE):
            logger.debug(
                "Book mark unavailable: token_id={}... bids={} asks={}",
                token_id[:8],
                len(bids),
                len(asks),
            )
            return None

        logger.debug(
            "Book mark fetched: token_id={}... price={:.4f}",
            token_id[:8],
            mark,
        )
        return mark

    def get_best_ask(self, token_id: str) -> float | None:
        """Fetch the best (lowest) ask for a token from the live book.

        Used by the strategy to size edge against the price a FOK BUY
        would actually pay, not the midpoint.

        Args:
            token_id: Polymarket token ID.

        Returns:
            Best ask in ``(0, 1)``, or ``None`` when the book has no
            usable ask.

        Raises:
            httpx.HTTPStatusError: On non-2xx response.
            httpx.RequestError: On network failure.
        """
        self._enforce_rate_limit()
        params = {"token_id": token_id}

        with httpx.Client(timeout=10.0) as client:
            response = client.get(_ORDER_BOOK_URL, params=params)
            response.raise_for_status()
            data = response.json()

        ask = best_ask_from_book_side_levels(data.get("asks", []))
        if ask is None:
            logger.debug("Best ask unavailable: token_id={}...", token_id[:8])
            return None
        logger.debug("Best ask fetched: token_id={}... price={:.4f}", token_id[:8], ask)
        return ask

    def get_buy_fill_price(self, token_id: str, usdc: float) -> float | None:
        """Average price a FOK BUY of ``usdc`` would pay against the live asks.

        Args:
            token_id: Polymarket token ID.
            usdc: USDC amount to spend.

        Returns:
            Volume-weighted fill price in ``(0, 1)``, or ``None`` when the
            book's asks cannot fill ``usdc`` (including ask-less books).

        Raises:
            httpx.HTTPStatusError: On non-2xx response.
            httpx.RequestError: On network failure.
        """
        self._enforce_rate_limit()
        params = {"token_id": token_id}

        with httpx.Client(timeout=10.0) as client:
            response = client.get(_ORDER_BOOK_URL, params=params)
            response.raise_for_status()
            data = response.json()

        price = buy_vwap_for_usdc(data.get("asks", []), usdc)
        logger.debug(
            "Buy fill price: token_id={}... usdc={:.2f} price={}",
            token_id[:8],
            usdc,
            price,
        )
        return price

    def get_recent_buy_usdc(
        self,
        condition_id: str,
        outcome: str,
        *,
        near_price: float,
        window_seconds: float,
        price_band: float,
    ) -> float:
        """USDC recently bought on ``outcome`` near ``near_price``.

        Uses the public data-API trade tape, not the resting book. A book
        can show $20 of asks that nobody hits.

        Args:
            condition_id: Market condition id.
            outcome: ``"YES"`` or ``"NO"``.
            near_price: Price the bot would pay.
            window_seconds: How far back a print still counts.
            price_band: Maximum absolute distance from ``near_price``.

        Returns:
            USDC bought inside the window and band. ``0`` when the tape
            has no such prints.

        Raises:
            httpx.HTTPStatusError: On non-2xx response.
            httpx.RequestError: On network failure.
        """
        self._enforce_rate_limit()
        params = {"market": condition_id, "limit": 500}

        with httpx.Client(timeout=10.0) as client:
            response = client.get(_DATA_TRADES_URL, params=params)
            response.raise_for_status()
            data = response.json()

        trades = data if isinstance(data, list) else []
        bought = recent_buy_usdc(
            trades,
            outcome=outcome,
            now_ts=time.time(),
            window_seconds=window_seconds,
            near_price=near_price,
            price_band=price_band,
        )
        logger.debug(
            "Recent buys: condition_id={}... outcome={} near={:.3f} usdc={:.2f}",
            condition_id[:8],
            outcome,
            near_price,
            bought,
        )
        return bought

    def get_order_book_depth(self, token_id: str) -> float:
        """Check available liquidity on the order book for a token.

        Liquidity is approximated as the sum of YES + NO size at the best
        bid and ask levels.

        Args:
            token_id: Polymarket token ID.

        Returns:
            Approximate liquidity in USD (share-dollars).

        Raises:
            httpx.HTTPStatusError: On non-2xx response.
            httpx.RequestError: On network failure.
        """
        self._enforce_rate_limit()
        params = {"token_id": token_id}

        with httpx.Client(timeout=10.0) as client:
            response = client.get(_ORDER_BOOK_URL, params=params)
            response.raise_for_status()
            data = response.json()

        # The CLOB /book endpoint returns {"bids": [...], "asks": [...]}.
        # Each entry is typically [price, size].
        bids = data.get("bids", [])
        asks = data.get("asks", [])

        liquidity = 0.0
        if bids:
            liquidity += float(bids[0][1]) if len(bids[0]) > 1 else 0.0
        if asks:
            liquidity += float(asks[0][1]) if len(asks[0]) > 1 else 0.0

        logger.debug(
            "Order book depth fetched: token_id={}... liquidity={:.2f}",
            token_id[:8],
            liquidity,
        )
        return liquidity

    def place_limit_order(
        self,
        token_id: str,
        price: float,
        size: float,
        side: str,
        order_type: str = "GTC",
        *,
        fee_rate: float | None = None,
    ) -> OrderResult:
        """Place a limit order after validating parameters.

        If ``dry_run`` is enabled the order is logged but **not** submitted.

        Args:
            token_id: Polymarket token ID.
            price: Limit price (must be in [0.01, 0.99]).
            size: Number of shares (must be > 0).
            side: ``BUY_YES`` or ``BUY_NO``.
            order_type: CLOB order type — ``GTC``, ``GTD``, ``FOK``, ``IOC``.
                Defaults to ``GTC``.
            fee_rate: Polymarket taker fee rate to apply to this
                fill (e.g. ``0.05`` for a weather market). When
                provided, the conservative fee model
                ``fee = size * fee_rate * price * (1 - price)`` is
                attached to the returned :class:`OrderResult` and the
                caller can persist it on the trade row. ``None``
                (default) means "do not track fees" — useful for
                legacy callers and tests that do not care about fee
                accounting. The CLOB itself does not return fee
                amounts in the order response, so this is a
                client-side estimate.

        Returns:
            ``OrderResult`` with the exchange response or dry-run metadata.

        Raises:
            OrderValidationError: If parameters are out of bounds.
            httpx.HTTPStatusError: On non-2xx response from the CLOB API.
            httpx.RequestError: On network failure.
        """
        self._validate_order_params(token_id, price, size, side, order_type)

        # Map our side strings to py-clob-client constants.
        clob_side = BUY if side in ("BUY_YES", "BUY_NO") else SELL

        # Estimate the fee up-front (conservative: full size as taker).
        # The real CLOB only charges fees on taker matches, so this
        # overstates fees on orders that end up resting as makers.
        fee_amount = compute_taker_fee(size, price, fee_rate) if fee_rate is not None else 0.0

        if self._dry_run:
            logger.info(
                "[DRY RUN] Would place {} order: token_id={}... price={:.2f} size={:.2f} type={} fee={:.4f}",
                side,
                token_id[:8],
                price,
                size,
                order_type,
                fee_amount,
            )
            return OrderResult(
                order_id="",
                status="dry_run",
                filled_amount=0.0,
                price=price,
                size=size,
                fee_rate=fee_rate,
                fee_amount=fee_amount,
            )

        # Live order placement via the official SDK.
        logger.info(
            "Placing {} order: token_id={}... price={:.2f} size={:.2f} type={} fee={:.4f}",
            side,
            token_id[:8],
            price,
            size,
            order_type,
            fee_amount,
        )

        # In live mode ``__init__`` guarantees ``_client`` is a real SDK client.
        assert self._client is not None
        try:
            order = self._client.create_order(
                token_id=token_id,
                price=price,
                size=size,
                side=clob_side,
                order_type=order_type,
            )
            resp = self._client.post_order(order)
        except Exception as exc:  # noqa: BLE001
            logger.error("Order placement failed: {}", exc)
            return OrderResult(
                order_id="",
                status=f"failed: {exc!s}",
                filled_amount=0.0,
                price=price,
                size=size,
                fee_rate=fee_rate,
                fee_amount=0.0,
            )

        # Parse the SDK response into our model.
        order_id = resp.get("orderID", "") if isinstance(resp, dict) else ""
        status = resp.get("status", "unknown") if isinstance(resp, dict) else "unknown"
        filled = float(resp.get("takingAmount", 0.0)) if isinstance(resp, dict) else 0.0

        logger.info(
            "Order placed: order_id={} status={} filled={:.2f}",
            order_id[:16] if order_id else "n/a",
            status,
            filled,
        )
        return OrderResult(
            order_id=order_id,
            status=status,
            filled_amount=filled,
            price=price,
            size=size,
            fee_rate=fee_rate,
            fee_amount=fee_amount,
        )

    def place_market_order(
        self,
        token_id: str,
        amount: float,
        side: str,
        order_type: str = "FOK",
        *,
        fee_rate: float | None = None,
        price: float | None = None,
    ) -> OrderResult:
        """Place a market order (FOK by default).

        Market orders fill immediately at the best available price.

        **Amount semantics (Polymarket CLOB):**
            - BUY_YES / BUY_NO: ``amount`` is USDC to spend.
            - SELL: ``amount`` is the number of shares to sell.

        If ``dry_run`` is enabled the order is logged but **not** submitted.

        Args:
            token_id: Polymarket token ID.
            amount: USDC for BUY, shares for SELL.
            side: ``BUY_YES`` or ``BUY_NO`` (both map to a CLOB ``BUY``;
                ``amount`` is USDC to spend) or ``SELL`` (close an existing
                long; ``amount`` is the number of shares to sell).
            order_type: Market order type — ``FOK`` or ``FAK``.
                Defaults to ``FOK``.
            fee_rate: Polymarket taker fee rate. When provided the
                result carries a client-side fee estimate.
            price: Estimated execution price (used for dry-run fee
                computation and entry-price recording). If ``None``
                the fee is computed with a zero price estimate.

        Returns:
            ``OrderResult`` with the exchange response or dry-run metadata.

        Raises:
            OrderValidationError: If parameters are out of bounds.
            httpx.HTTPStatusError: On non-2xx response from the CLOB API.
            httpx.RequestError: On network failure.
        """
        # ``SELL`` closes an existing long: ``amount`` is the number of shares
        # to sell (see docstring). ``BUY_YES`` / ``BUY_NO`` both map to a CLOB
        # ``BUY`` (``amount`` is USDC to spend).
        if side not in {"BUY_YES", "BUY_NO", "SELL"}:
            raise OrderValidationError(f"side must be BUY_YES, BUY_NO, or SELL, got {side}")
        if amount <= 0:
            raise OrderValidationError(f"amount must be > 0, got {amount}")
        if not token_id or not isinstance(token_id, str):
            raise OrderValidationError("token_id must be a non-empty string")

        clob_side = BUY if side in ("BUY_YES", "BUY_NO") else SELL
        est_price = price if price is not None else 0.0

        # Fee estimate: BUY amount is USDC, SELL amount is shares.
        if fee_rate is not None and fee_rate > 0 and est_price > 0:
            if clob_side == BUY:
                fee_amount = amount * fee_rate * (1.0 - est_price)
            else:
                fee_amount = compute_taker_fee(amount, est_price, fee_rate)
        else:
            fee_amount = 0.0

        if self._dry_run:
            logger.info(
                "[DRY RUN] Would place {} market order: token_id={}... amount={:.2f} type={} fee={:.4f}",
                side,
                token_id[:8],
                amount,
                order_type,
                fee_amount,
            )
            return OrderResult(
                order_id="",
                status="dry_run",
                filled_amount=0.0,
                price=est_price,
                size=amount,
                fee_rate=fee_rate,
                fee_amount=fee_amount,
            )

        logger.info(
            "Placing {} market order: token_id={}... amount={:.2f} type={} fee={:.4f}",
            side,
            token_id[:8],
            amount,
            order_type,
            fee_amount,
        )

        assert self._client is not None
        try:
            mkt_args = MarketOrderArgs(
                token_id=token_id,
                amount=amount,
                side=clob_side,
                price=0,  # auto-calculate market price
                order_type=OrderType(order_type),
            )
            signed = self._client.create_market_order(mkt_args)
            # After create_market_order, mkt_args.price holds the auto-calculated
            # market price (worst-case limit for slippage protection).
            resp = self._client.post_order(signed, orderType=OrderType(order_type))
        except Exception as exc:
            logger.error("Market order placement failed: {}", exc)
            return OrderResult(
                order_id="",
                status=f"failed: {exc!s}",
                filled_amount=0.0,
                price=est_price,
                size=amount,
                fee_rate=fee_rate,
                fee_amount=0.0,
            )

        order_id = resp.get("orderID", "") if isinstance(resp, dict) else ""
        status = resp.get("status", "unknown") if isinstance(resp, dict) else "unknown"
        filled = float(resp.get("takingAmount", 0.0)) if isinstance(resp, dict) else 0.0

        # Extract fill price from response amounts if available.
        # BUY:  makerAmount = USDC, takerAmount = shares  → price = maker/taker
        # SELL: makerAmount = shares, takerAmount = USDC → price = taker/maker
        exec_price = 0.0
        if isinstance(resp, dict):
            maker_str = resp.get("makingAmount")
            taker_str = resp.get("takingAmount")
            if maker_str and taker_str:
                try:
                    m = float(maker_str)
                    t = float(taker_str)
                    if m > 0 and t > 0:
                        exec_price = m / t if clob_side == BUY else t / m
                except (ValueError, ZeroDivisionError):
                    pass
        if exec_price <= 0:
            exec_price = float(mkt_args.price)
        if exec_price <= 0:
            exec_price = est_price

        logger.info(
            "Market order placed: order_id={} status={} filled={:.2f} price={:.4f}",
            order_id[:16] if order_id else "n/a",
            status,
            filled,
            exec_price,
        )
        return OrderResult(
            order_id=order_id,
            status=status,
            filled_amount=filled,
            price=exec_price,
            size=amount,
            fee_rate=fee_rate,
            fee_amount=fee_amount,
        )

    def place_order_from_signal(self, signal: TradeSignal) -> OrderResult:
        """Convenience wrapper that places an order from a ``TradeSignal``.

        Args:
            signal: Validated trade signal from the engine layer.

        Returns:
            ``OrderResult`` from the placement attempt.
        """
        return self.place_market_order(
            token_id=signal.token_id,
            amount=signal.size,
            side=signal.side,
            order_type=self._config.default_type,
            price=signal.price,
        )

    # ------------------------------------------------------------------
    # Validation
    # ------------------------------------------------------------------

    def _validate_order_params(
        self,
        token_id: str,
        price: float,
        size: float,
        side: str,
        order_type: str,
    ) -> None:
        """Validate order parameters before submission.

        Args:
            token_id: Token ID string.
            price: Limit price.
            size: Share quantity.
            side: Trade side string.
            order_type: CLOB order type.

        Raises:
            OrderValidationError: If any parameter is invalid.
        """
        errors: list[str] = []

        if not token_id or not isinstance(token_id, str):
            errors.append("token_id must be a non-empty string")

        if not (_MIN_PRICE <= price <= _MAX_PRICE):
            errors.append(f"price must be in [{_MIN_PRICE}, {_MAX_PRICE}], got {price}")

        if size <= 0:
            errors.append(f"size must be > 0, got {size}")

        if side not in {"BUY_YES", "BUY_NO"}:
            errors.append(f"side must be BUY_YES or BUY_NO, got {side}")

        allowed_types = self._config.types_allowed or ["GTC", "GTD", "FOK", "IOC"]
        if order_type not in allowed_types:
            errors.append(f"order_type must be one of {allowed_types}, got {order_type}")

        if errors:
            raise OrderValidationError("; ".join(errors))

    # ------------------------------------------------------------------
    # Rate limiting
    # ------------------------------------------------------------------

    def _enforce_rate_limit(self) -> None:
        """Block until we are under the 60 req/min ceiling.

        Tracks timestamps in a rolling window and sleeps if necessary.
        """
        now = time.monotonic()

        # Evict timestamps older than the window.
        cutoff = now - _REQUEST_WINDOW_SECONDS
        while self._request_timestamps and self._request_timestamps[0] < cutoff:
            self._request_timestamps.popleft()

        if len(self._request_timestamps) >= _MAX_REQUESTS_PER_MINUTE:
            oldest = self._request_timestamps[0]
            sleep_seconds = _REQUEST_WINDOW_SECONDS - (now - oldest)
            if sleep_seconds > 0:
                logger.debug(
                    "Rate limit reached ({}/{} req). Sleeping {:.2f}s",
                    len(self._request_timestamps),
                    _MAX_REQUESTS_PER_MINUTE,
                    sleep_seconds,
                )
                time.sleep(sleep_seconds)

        self._request_timestamps.append(time.monotonic())

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _truncate_address(address: str) -> str:
        """Truncate a wallet address for safe logging.

        Args:
            address: Full wallet address.

        Returns:
            Truncated form ``0x1234...abcd``.
        """
        if len(address) <= 10:
            return address
        return f"{address[:6]}...{address[-4:]}"
