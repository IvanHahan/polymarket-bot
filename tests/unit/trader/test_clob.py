"""Unit tests for the Polymarket CLOB client wrapper."""

from __future__ import annotations

import time
from unittest.mock import MagicMock, patch

import httpx
import pytest

from weather_forecast.models.trade import TradeSignal
from weather_forecast.trader.clob import (
    ClobClientConfig,
    ClobClientWrapper,
    OrderValidationError,
    WalletNotConfiguredError,
)

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def mock_config() -> ClobClientConfig:
    """Dry-run config with a fake private key for tests that don't connect."""
    return ClobClientConfig(
        dry_run=True,
        polymarket_private_key="0x" + "ab" * 32,
    )


@pytest.fixture
def live_config() -> ClobClientConfig:
    """Live-mode config (dry_run=False) with a wallet key."""
    return ClobClientConfig(
        dry_run=False,
        polymarket_private_key="0x" + "ab" * 32,
    )


@pytest.fixture
def dry_run_no_key_config() -> ClobClientConfig:
    """Dry-run config with no wallet key."""
    return ClobClientConfig(
        dry_run=True,
        polymarket_private_key=None,
    )


@pytest.fixture
def live_no_key_config() -> ClobClientConfig:
    """Live-mode config with no wallet key (invalid — must raise)."""
    return ClobClientConfig(
        dry_run=False,
        polymarket_private_key=None,
    )


@pytest.fixture
def wrapper(mock_config: ClobClientConfig) -> ClobClientWrapper:
    """Return a ClobClientWrapper initialised with dry-run config."""
    with patch("weather_forecast.trader.clob.ClobClient") as MockClob:
        MockClob.return_value = MagicMock()
        return ClobClientWrapper(mock_config)


# ---------------------------------------------------------------------------
# ClobClientConfig
# ---------------------------------------------------------------------------


class TestClobClientConfig:
    def test_defaults(self) -> None:
        cfg = ClobClientConfig()
        assert cfg.dry_run is True
        assert cfg.polymarket_private_key is None
        assert cfg.polygon_rpc_url == "https://polygon-rpc.com"
        assert cfg.default_type == "FOK"
        assert cfg.types_allowed == []

    def test_default_type_required(self) -> None:
        with pytest.raises(Exception):
            ClobClientConfig(default_type="")


# ---------------------------------------------------------------------------
# Initialisation
# ---------------------------------------------------------------------------


def test_init_creates_clob_client_in_live_mode(live_config: ClobClientConfig) -> None:
    """In live mode ClobClientWrapper should instantiate py_clob_client.ClobClient."""
    with patch("weather_forecast.trader.clob.ClobClient") as MockClob:
        MockClob.return_value = MagicMock()
        wrapper = ClobClientWrapper(live_config)
        MockClob.assert_called_once()
        assert wrapper._dry_run is False


def test_init_skips_sdk_in_dry_run(dry_run_no_key_config: ClobClientConfig) -> None:
    """In dry-run the SDK must not be constructed and no key is required."""
    with patch("weather_forecast.trader.clob.ClobClient") as MockClob:
        wrapper = ClobClientWrapper(dry_run_no_key_config)
    MockClob.assert_not_called()
    assert wrapper._client is None
    assert wrapper._dry_run is True


def test_init_raises_wallet_not_configured_in_live_mode(
    live_no_key_config: ClobClientConfig,
) -> None:
    """Live mode without a key must raise WalletNotConfiguredError."""
    with patch("weather_forecast.trader.clob.ClobClient") as MockClob:
        with pytest.raises(WalletNotConfiguredError) as exc_info:
            ClobClientWrapper(live_no_key_config)
    MockClob.assert_not_called()
    assert "polymarket_private_key" in str(exc_info.value)


def test_init_never_logs_private_key(
    mock_config: ClobClientConfig, caplog: pytest.LogCaptureFixture
) -> None:
    """The private key must never appear in logs."""
    with patch("weather_forecast.trader.clob.ClobClient") as MockClob:
        MockClob.return_value = MagicMock()
        with caplog.at_level("DEBUG"):
            ClobClientWrapper(mock_config)
    logs = caplog.text
    assert mock_config.polymarket_private_key not in logs


# ---------------------------------------------------------------------------
# get_midpoint_price
# ---------------------------------------------------------------------------


def test_get_midpoint_price_returns_expected_value(wrapper: ClobClientWrapper) -> None:
    """Midpoint price should be extracted from the CLOB API response."""
    mock_response = MagicMock()
    mock_response.json.return_value = {"mid": "0.42"}
    mock_response.raise_for_status = MagicMock()

    with patch("httpx.Client.get", return_value=mock_response):
        price = wrapper.get_midpoint_price("token-123")

    assert price == pytest.approx(0.42)


def test_get_midpoint_price_raises_on_http_error(wrapper: ClobClientWrapper) -> None:
    """HTTP errors should propagate as httpx.HTTPStatusError."""
    mock_response = MagicMock()
    mock_response.raise_for_status.side_effect = httpx.HTTPStatusError(
        "500", request=MagicMock(), response=MagicMock(status_code=500)
    )

    with patch("httpx.Client.get", return_value=mock_response):
        with pytest.raises(httpx.HTTPStatusError):
            wrapper.get_midpoint_price("token-123")


def test_get_midpoint_price_raises_on_timeout(wrapper: ClobClientWrapper) -> None:
    """Network timeouts should propagate as httpx.RequestError."""
    with patch("httpx.Client.get", side_effect=httpx.ConnectTimeout("timeout")):
        with pytest.raises(httpx.RequestError):
            wrapper.get_midpoint_price("token-123")


# ---------------------------------------------------------------------------
# get_order_book_depth
# ---------------------------------------------------------------------------


def test_get_order_book_depth_returns_liquidity(wrapper: ClobClientWrapper) -> None:
    """Liquidity should be the sum of best bid + best ask sizes."""
    mock_response = MagicMock()
    mock_response.json.return_value = {
        "bids": [["0.40", "150.0"]],
        "asks": [["0.44", "200.0"]],
    }
    mock_response.raise_for_status = MagicMock()

    with patch("httpx.Client.get", return_value=mock_response):
        depth = wrapper.get_order_book_depth("token-123")

    assert depth == pytest.approx(350.0)


def test_get_order_book_depth_empty_book(wrapper: ClobClientWrapper) -> None:
    """An empty order book should report zero liquidity."""
    mock_response = MagicMock()
    mock_response.json.return_value = {"bids": [], "asks": []}
    mock_response.raise_for_status = MagicMock()

    with patch("httpx.Client.get", return_value=mock_response):
        depth = wrapper.get_order_book_depth("token-123")

    assert depth == 0.0


def test_get_mark_price_scans_book_levels(wrapper: ClobClientWrapper) -> None:
    """Book mark must not trust REST /midpoint on illiquid penny tokens."""
    mock_response = MagicMock()
    mock_response.json.return_value = {
        "bids": [["0.001", "10"], ["0.002", "5"]],
        "asks": [["0.999", "10"], ["0.026", "5"]],
    }
    mock_response.raise_for_status = MagicMock()

    with patch("httpx.Client.get", return_value=mock_response):
        mark = wrapper.get_mark_price("token-123")

    assert mark == pytest.approx(0.014)


def test_get_mark_price_returns_none_for_degenerate_book(wrapper: ClobClientWrapper) -> None:
    mock_response = MagicMock()
    mock_response.json.return_value = {
        "bids": [],
        "asks": [["1.0", "1"]],
    }
    mock_response.raise_for_status = MagicMock()

    with patch("httpx.Client.get", return_value=mock_response):
        mark = wrapper.get_mark_price("token-123")

    assert mark is None


# ---------------------------------------------------------------------------
# Order validation
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("token_id", "price", "size", "side", "order_type", "expected_msg"),
    [
        ("", 0.50, 1.0, "BUY_YES", "GTC", "token_id"),
        ("tk", 0.005, 1.0, "BUY_YES", "GTC", "price"),
        ("tk", 0.99, 1.0, "BUY_YES", "GTC", None),  # boundary: valid
        ("tk", 1.00, 1.0, "BUY_YES", "GTC", "price"),
        ("tk", 0.50, 0.0, "BUY_YES", "GTC", "size"),
        ("tk", 0.50, -1.0, "BUY_YES", "GTC", "size"),
        ("tk", 0.50, 1.0, "BUY_MAYBE", "GTC", "side"),
        ("tk", 0.50, 1.0, "BUY_YES", "INVALID", "order_type"),
    ],
)
def test_place_limit_order_validation_errors(
    wrapper: ClobClientWrapper,
    token_id: str,
    price: float,
    size: float,
    side: str,
    order_type: str,
    expected_msg: str | None,
) -> None:
    """Invalid parameters should raise OrderValidationError with clear messages."""
    if expected_msg is None:
        # Valid case — should not raise when in dry-run.
        result = wrapper.place_limit_order(token_id, price, size, side, order_type)
        assert result.status == "dry_run"
        return

    with pytest.raises(OrderValidationError) as exc_info:
        wrapper.place_limit_order(token_id, price, size, side, order_type)
    assert expected_msg in str(exc_info.value).lower()


def test_validation_price_boundary_valid(wrapper: ClobClientWrapper) -> None:
    """Prices exactly at 0.01 and 0.99 should be accepted."""
    for price in (0.01, 0.99):
        result = wrapper.place_limit_order("tk", price, 1.0, "BUY_YES", "GTC")
        assert result.status == "dry_run"


# ---------------------------------------------------------------------------
# Dry-run mode
# ---------------------------------------------------------------------------


def test_dry_run_does_not_instantiate_sdk(mock_config: ClobClientConfig) -> None:
    """In dry-run mode the SDK client is never instantiated and orders are never posted."""
    with patch("weather_forecast.trader.clob.ClobClient") as MockClob:
        wrapper = ClobClientWrapper(mock_config)
        result = wrapper.place_limit_order("tk", 0.25, 2.0, "BUY_YES")

    MockClob.assert_not_called()
    assert wrapper._client is None
    assert result.status == "dry_run"
    assert result.order_id == ""


# ---------------------------------------------------------------------------
# Fee accounting (Polymarket taker fees)
# ---------------------------------------------------------------------------


def test_place_limit_order_no_fee_when_fee_rate_not_provided(
    mock_config: ClobClientConfig,
) -> None:
    """Default behavior: ``fee_rate=None`` -> ``fee_amount=0`` and ``fee_rate=None``."""
    with patch("weather_forecast.trader.clob.ClobClient"):
        wrapper = ClobClientWrapper(mock_config)
        result = wrapper.place_limit_order("tk", 0.25, 2.0, "BUY_YES")
    assert result.fee_rate is None
    assert result.fee_amount == 0.0


def test_place_limit_order_weather_fee_in_dry_run(mock_config: ClobClientConfig) -> None:
    """Weather fee rate (0.05) -> ``fee = size * 0.05 * price * (1-price)``."""
    with patch("weather_forecast.trader.clob.ClobClient"):
        wrapper = ClobClientWrapper(mock_config)
        result = wrapper.place_limit_order("tk", 0.50, 100.0, "BUY_YES", fee_rate=0.05)
    # 100 * 0.05 * 0.5 * 0.5 = 1.25
    assert result.fee_rate == pytest.approx(0.05)
    assert result.fee_amount == pytest.approx(1.25)


def test_place_limit_order_crypto_fee_in_dry_run(mock_config: ClobClientConfig) -> None:
    """Crypto fee rate (0.07) -> higher fee at the same size/price."""
    with patch("weather_forecast.trader.clob.ClobClient"):
        wrapper = ClobClientWrapper(mock_config)
        result = wrapper.place_limit_order("tk", 0.50, 100.0, "BUY_YES", fee_rate=0.07)
    # 100 * 0.07 * 0.5 * 0.5 = 1.75
    assert result.fee_rate == pytest.approx(0.07)
    assert result.fee_amount == pytest.approx(1.75)


def test_place_limit_order_geopolitics_fee_is_zero(mock_config: ClobClientConfig) -> None:
    """Geopolitics markets charge no taker fee (rate 0)."""
    with patch("weather_forecast.trader.clob.ClobClient"):
        wrapper = ClobClientWrapper(mock_config)
        result = wrapper.place_limit_order("tk", 0.50, 100.0, "BUY_YES", fee_rate=0.0)
    assert result.fee_rate == 0.0
    assert result.fee_amount == 0.0


def test_place_limit_order_live_mode_attaches_fee(
    live_config: ClobClientConfig,
) -> None:
    """Live mode: the conservative fee estimate is attached to the result."""
    with patch("weather_forecast.trader.clob.ClobClient") as mock_clob_cls:
        mock_client = MagicMock()
        mock_client.create_or_derive_api_creds.return_value = {"api_key": "k"}
        mock_client.create_order.return_value = {"signedOrder": "so"}
        mock_client.post_order.return_value = {
            "orderID": "ord-42",
            "status": "filled",
            "takingAmount": "2.0",
        }
        mock_clob_cls.return_value = mock_client

        wrapper = ClobClientWrapper(live_config)
        result = wrapper.place_limit_order("tk", 0.50, 2.0, "BUY_YES", fee_rate=0.05)
    # 2.0 * 0.05 * 0.5 * 0.5 = 0.025
    assert result.status == "filled"
    assert result.fee_rate == pytest.approx(0.05)
    assert result.fee_amount == pytest.approx(0.025)


def test_place_limit_order_failure_has_zero_fee(live_config: ClobClientConfig) -> None:
    """A failed order still carries the fee_rate but the fee is zeroed out."""
    with patch("weather_forecast.trader.clob.ClobClient") as mock_clob_cls:
        mock_client = MagicMock()
        mock_client.create_or_derive_api_creds.return_value = {"api_key": "k"}
        mock_client.create_order.side_effect = RuntimeError("boom")
        mock_clob_cls.return_value = mock_client

        wrapper = ClobClientWrapper(live_config)
        result = wrapper.place_limit_order("tk", 0.50, 2.0, "BUY_YES", fee_rate=0.05)
    assert result.status.startswith("failed:")
    # The fee rate is still recorded (so the operator can see what
    # rate was configured) but the fee is 0 because no fill happened.
    assert result.fee_rate == pytest.approx(0.05)
    assert result.fee_amount == 0.0


def test_live_mode_calls_post_order(live_config: ClobClientConfig) -> None:
    """When dry_run=False the SDK should create and post the order."""
    with patch("weather_forecast.trader.clob.ClobClient") as MockClob:
        mock_client = MagicMock()
        mock_client.create_or_derive_api_creds.return_value = {"api_key": "k"}
        mock_client.create_order.return_value = {"signedOrder": "so"}
        mock_client.post_order.return_value = {
            "orderID": "ord-42",
            "status": "open",
            "takingAmount": "1.5",
        }
        MockClob.return_value = mock_client

        wrapper = ClobClientWrapper(live_config)
        result = wrapper.place_limit_order("tk", 0.25, 2.0, "BUY_YES")

    assert result.status == "open"
    assert result.order_id == "ord-42"
    assert result.filled_amount == pytest.approx(1.5)
    mock_client.create_order.assert_called_once()
    mock_client.post_order.assert_called_once()


def test_live_mode_returns_failure_on_exception(live_config: ClobClientConfig) -> None:
    """If the SDK raises, the wrapper should return a failed OrderResult."""
    with patch("weather_forecast.trader.clob.ClobClient") as MockClob:
        mock_client = MagicMock()
        mock_client.create_or_derive_api_creds.return_value = {"api_key": "k"}
        mock_client.create_order.side_effect = RuntimeError("signing failed")
        MockClob.return_value = mock_client

        wrapper = ClobClientWrapper(live_config)
        result = wrapper.place_limit_order("tk", 0.25, 2.0, "BUY_YES")

    assert result.status.startswith("failed:")
    assert "signing failed" in result.status


# ---------------------------------------------------------------------------
# Rate limiting
# ---------------------------------------------------------------------------


def test_rate_limit_enforced(wrapper: ClobClientWrapper) -> None:
    """After 60 requests in one minute the 61st should be delayed."""
    # Pre-fill the timestamp deque with 60 recent entries.
    now = time.monotonic()
    for _ in range(60):
        wrapper._request_timestamps.append(now)

    mock_response = MagicMock()
    mock_response.json.return_value = {"mid": "0.42"}
    mock_response.raise_for_status = MagicMock()

    with patch("httpx.Client.get", return_value=mock_response):
        with patch("time.sleep") as mock_sleep:
            wrapper.get_midpoint_price("tk")

    mock_sleep.assert_called_once()
    assert mock_sleep.call_args[0][0] > 0


def test_rate_limit_window_rolls_off(wrapper: ClobClientWrapper) -> None:
    """Old timestamps outside the 60-second window should be evicted."""
    wrapper._request_timestamps.clear()
    now = time.monotonic()
    # Add 1 very old timestamp first (so it's at the left of the deque),
    # then 58 current timestamps. After eviction of the old one,
    # 58 remain which is under the 60 req/min limit.
    wrapper._request_timestamps.append(now - 120)
    for _ in range(58):
        wrapper._request_timestamps.append(now)

    mock_response = MagicMock()
    mock_response.json.return_value = {"mid": "0.42"}
    mock_response.raise_for_status = MagicMock()

    with patch("httpx.Client.get", return_value=mock_response):
        with patch("time.sleep") as mock_sleep:
            wrapper.get_midpoint_price("tk")

    # Should not sleep because the old timestamp was evicted.
    mock_sleep.assert_not_called()


# ---------------------------------------------------------------------------
# place_order_from_signal
# ---------------------------------------------------------------------------


def test_place_market_order_accepts_sell_in_dry_run(wrapper: ClobClientWrapper) -> None:
    """SELL (closing an open long) must be accepted, not rejected.

    Regression: ``place_market_order`` used to reject any side not in
    {BUY_YES, BUY_NO}, which silently broke every position exit
    (the WS monitor emits ``position_exit`` -> TradingService calls
    ``place_market_order(..., "SELL", ...)``). With SELL accepted, a
    dry-run close returns a normal dry-run result instead of raising
    ``OrderValidationError``.
    """
    result = wrapper.place_market_order(
        token_id="tk",
        amount=10.0,  # shares to sell
        side="SELL",
        price=0.40,
    )
    assert result.status == "dry_run"
    assert result.size == 10.0


def test_place_market_order_sell_fee_uses_share_formula(
    wrapper: ClobClientWrapper,
) -> None:
    """SELL fee uses the share-based formula (C * rate * p * (1-p))."""
    result = wrapper.place_market_order(
        token_id="tk",
        amount=100.0,  # shares
        side="SELL",
        price=0.40,
        fee_rate=0.05,
    )
    # compute_taker_fee(100, 0.40, 0.05) = 100 * 0.05 * 0.4 * 0.6 = 1.2
    assert result.fee_amount == pytest.approx(1.2)


def test_place_market_order_rejects_unknown_side(wrapper: ClobClientWrapper) -> None:
    """Genuinely invalid sides are still rejected."""
    with pytest.raises(OrderValidationError):
        wrapper.place_market_order(token_id="tk", amount=1.0, side="HOLD", price=0.40)


def test_place_order_from_signal(wrapper: ClobClientWrapper) -> None:
    """Convenience method should delegate to place_limit_order."""
    signal = TradeSignal(
        token_id="tk-abc",
        side="BUY_NO",
        price=0.75,
        size=3.0,
        confidence=0.85,
    )
    result = wrapper.place_order_from_signal(signal)
    assert result.status == "dry_run"
    assert result.price == pytest.approx(0.75)
    assert result.size == pytest.approx(3.0)


# ---------------------------------------------------------------------------
# Address truncation helper
# ---------------------------------------------------------------------------


def test_truncate_address() -> None:
    """Long addresses should be truncated for safe logging."""
    addr = "0x1234567890abcdef1234567890abcdef12345678"
    truncated = ClobClientWrapper._truncate_address(addr)
    assert truncated == "0x1234...5678"


def test_truncate_address_short() -> None:
    """Short addresses should be returned unchanged."""
    addr = "0xabc"
    assert ClobClientWrapper._truncate_address(addr) == addr
