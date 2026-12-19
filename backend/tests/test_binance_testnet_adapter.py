"""
Binance Spot Testnet + Hybrid routing tests (httpx.MockTransport only; zero outbound network).
"""
from __future__ import annotations

import hashlib
import hmac
import json
import urllib.parse
from pathlib import Path

import httpx
import pytest

from app.adapters.brokers import (
    BinanceTestnetAdapter,
    BrokerOrderError,
    HybridBrokerAdapter,
    LiveQuotedPaperAdapter,
    MockBrokerAdapter,
)
from app.config import AssetClass, Bucket
from app.models import TradeInstruction

EXCHANGE_INFO = {
    "symbols": [
        {
            "symbol": "BTCUSDT",
            "filters": [
                {"filterType": "PRICE_FILTER", "tickSize": "0.01000000"},
                {"filterType": "LOT_SIZE", "stepSize": "0.00001000", "minQty": "0.00001000"},
                {"filterType": "NOTIONAL", "minNotional": "5.00000000"},
            ],
        }
    ]
}


class FakeBinance:
    def __init__(self, entry_status: str = "FILLED", oco_fails: bool = False, clock_skew_ms: int = 5000):
        self.entry_status = entry_status
        self.oco_fails = oco_fails
        self.clock_skew_ms = clock_skew_ms
        self.requests: list[tuple[str, str, dict[str, str]]] = []
        self.reject_first_timestamp = False
        self._rejected = False

    def __call__(self, request: httpx.Request) -> httpx.Response:
        params = dict(urllib.parse.parse_qsl(request.url.query.decode()))
        path = request.url.path
        self.requests.append((request.method, path, params))
        if path == "/api/v3/time":
            import time

            return httpx.Response(200, json={"serverTime": int(time.time() * 1000) + self.clock_skew_ms})
        if path == "/api/v3/exchangeInfo":
            return httpx.Response(200, json=EXCHANGE_INFO)
        if path == "/api/v3/ticker/bookTicker":
            return httpx.Response(200, json={"symbol": "BTCUSDT", "bidPrice": "84190.00", "askPrice": "84210.00"})
        if self.reject_first_timestamp and not self._rejected and "signature" in params:
            self._rejected = True
            return httpx.Response(400, json={"code": -1021, "msg": "Timestamp outside of recvWindow"})
        if path == "/api/v3/account":
            return httpx.Response(
                200,
                json={
                    "balances": [
                        {"asset": "USDT", "free": "9000.0", "locked": "1.0"},
                        {"asset": "BTC", "free": "0.5", "locked": "0"},
                        {"asset": "ETH", "free": "0", "locked": "0"},
                    ]
                },
            )
        if path == "/api/v3/order" and request.method == "POST":
            filled = self.entry_status == "FILLED"
            return httpx.Response(
                200,
                json={
                    "orderId": 111,
                    "clientOrderId": params["newClientOrderId"],
                    "status": self.entry_status,
                    "executedQty": params["quantity"] if filled else "0.00000000",
                    "cummulativeQuoteQty": f"{float(params['quantity']) * 84210.0:.2f}" if filled else "0.00",
                },
            )
        if path == "/api/v3/orderList/oco":
            if self.oco_fails:
                return httpx.Response(400, json={"code": -2010, "msg": "Order would trigger immediately."})
            return httpx.Response(
                200,
                json={
                    "orderListId": 777,
                    "orders": [{"orderId": 301}, {"orderId": 302}],
                    "orderReports": [
                        {"orderId": 301, "type": "STOP_LOSS_LIMIT"},
                        {"orderId": 302, "type": "LIMIT_MAKER"},
                    ],
                },
            )
        return httpx.Response(404, json={"code": -1, "msg": f"unhandled {path}"})


def _adapter(fake: FakeBinance, **kw) -> BinanceTestnetAdapter:
    client = httpx.Client(transport=httpx.MockTransport(fake))
    return BinanceTestnetAdapter(api_key="k", api_secret="s3cret", client=client, **kw)


def _btc_buy(order_type="MARKET", **kw) -> TradeInstruction:
    base = dict(
        action="BUY",
        asset=Bucket.CRYPTO.value,
        pluang_ticker="BTC",
        asset_class=AssetClass.CRYPTO,
        units=0.0123456,
        total_value=1040.0,
        mid_price=84200.0,
        order_type=order_type,
        order_class="SIMPLE",
        time_in_force="GTC",
        limit_price=84100.0 if order_type == "LIMIT" else None,
        stop_loss_price=82000.0,
        take_profit_price=88000.0,
        bracket_mode="SYNTHETIC_GUARDRAIL",
    )
    base.update(kw)
    return TradeInstruction(**base)


def test_hmac_signature_clock_offset_and_1021_retry():
    fake = FakeBinance(clock_skew_ms=5000)
    fake.reject_first_timestamp = True
    ad = _adapter(fake)
    qs = "symbol=BTCUSDT&timestamp=1&recvWindow=10000"
    assert ad.sign(qs) == hmac.new(b"s3cret", qs.encode(), hashlib.sha256).hexdigest()

    bal = ad.get_account_balances()
    assert bal["balances"] == {"USDT": 9001.0, "BTC": 0.5}
    time_calls = [r for r in fake.requests if r[1] == "/api/v3/time"]
    assert len(time_calls) == 2  # initial sync + resync after -1021
    signed = [r for r in fake.requests if r[1] == "/api/v3/account"]
    assert len(signed) == 2 and all(r[2]["recvWindow"] == "10000" for r in signed)
    body = urllib.parse.urlencode({k: v for k, v in signed[-1][2].items() if k != "signature"})
    assert signed[-1][2]["signature"] == hmac.new(b"s3cret", body.encode(), hashlib.sha256).hexdigest()
    assert abs(ad._time_offset_ms - 5000) < 500


def test_quantization_min_notional_and_client_id_sanitizer():
    ad = _adapter(FakeBinance())
    assert ad.quantize_qty("BTC", 0.0123456) == "0.01234"
    assert ad.quantize_price("BTC", 84123.456) == "84123.46"
    with pytest.raises(BrokerOrderError, match="minNotional"):
        ad.preview_order(_btc_buy(units=0.00005))  # 0.00005 * ~84k = ~$4.2 < $5
    with pytest.raises(BrokerOrderError, match="minQty"):
        ad.preview_order(_btc_buy(units=0.000001))

    cid = ad.client_order_id("idem_prop_1234567890abcdef" * 3, "BTC", "E")
    assert len(cid) <= 36 and ad._CID_RE.match(cid)
    assert cid == ad.client_order_id("idem_prop_1234567890abcdef" * 3, "BTC", "E")
    assert cid != ad.client_order_id("idem_prop_1234567890abcdef" * 3, "BTC", "O")


def test_refuses_real_binance_url():
    with pytest.raises(ValueError, match="testnet.binance.vision"):
        BinanceTestnetAdapter(api_key="k", api_secret="s", base_url="https://api.binance.com")


def test_market_buy_fill_attaches_native_oco():
    fake = FakeBinance(entry_status="FILLED")
    rec = _adapter(fake).place_order(_btc_buy("MARKET"), "idem_1")
    assert rec.execution_venue == "BINANCE_SPOT_TESTNET"
    assert rec.status == "FILLED" and rec.external_order_id == "111"
    assert rec.bracket_mode == "NATIVE_OCO" and rec.bracket_status == "ARMED"
    assert rec.external_order_list_id == "777"
    assert rec.child_take_profit_id == "302" and rec.child_stop_loss_id == "301"
    oco = next(r for r in fake.requests if r[1] == "/api/v3/orderList/oco")[2]
    assert oco["aboveType"] == "LIMIT_MAKER" and oco["belowType"] == "STOP_LOSS_LIMIT"
    assert oco["abovePrice"] == "88000.00" and oco["belowStopPrice"] == "82000.00"
    assert oco["belowPrice"] == "81590.00" and oco["quantity"] == "0.01234"
    assert len(oco["listClientOrderId"]) <= 36
    assert not any(r[1] == "/api/v3/order/oco" for r in fake.requests)


def test_resting_limit_and_failed_oco_degrade_to_synthetic():
    resting = _adapter(FakeBinance(entry_status="NEW")).place_order(_btc_buy("LIMIT"), "idem_2")
    assert resting.status == "OPEN"
    assert resting.bracket_mode == "SYNTHETIC_GUARDRAIL" and resting.bracket_status == "PENDING_ENTRY_FILL"
    assert resting.stop_loss_price == 82000.0 and "oco_fallback_reason" in resting.metadata

    failed = _adapter(FakeBinance(entry_status="FILLED", oco_fails=True)).place_order(_btc_buy("MARKET"), "idem_3")
    assert failed.status == "FILLED"
    assert failed.bracket_status == "FALLBACK_SYNTHETIC" and failed.bracket_mode == "SYNTHETIC_GUARDRAIL"
    assert "Order would trigger" in failed.metadata["oco_fallback_reason"]


def test_hybrid_routes_crypto_to_binance_and_etfs_to_paper(tmp_path: Path):
    fake = FakeBinance(entry_status="FILLED")
    binance = _adapter(fake)
    singleton = MockBrokerAdapter(price_cache_path=tmp_path / "prices.json")
    etf = LiveQuotedPaperAdapter(price_cache_path=tmp_path / "prices.json", drift_source=singleton)
    hybrid = HybridBrokerAdapter(binance, etf)

    btc = hybrid.place_order(_btc_buy("MARKET"), "idem_h")
    assert btc.execution_venue == "BINANCE_SPOT_TESTNET" and btc.broker_mode == "HYBRID_BINANCE_TESTNET"

    for sym, bucket, cls in (("SGOV", Bucket.HEDGE, AssetClass.US_EQUITY), ("GLD", Bucket.GOLD, AssetClass.US_EQUITY), ("FXY", Bucket.JPY_HEDGE, AssetClass.US_EQUITY)):
        ins = TradeInstruction(
            action="BUY", asset=bucket.value, pluang_ticker=sym, asset_class=cls,
            units=2.0, total_value=200.0, mid_price=100.0,
        )
        rec = hybrid.place_order(ins, "idem_h")
        assert rec.execution_venue == "LIVE_QUOTED_ETF_PAPER"
    binance_orders = [r for r in fake.requests if r[1] == "/api/v3/order" and r[0] == "POST"]
    assert len(binance_orders) == 1

    # Drift toggle on the shared singleton propagates to the ETF paper leg
    singleton.set_simulated_drift(True, 0.025)
    assert hybrid.get_quote("GLD")["simulated_drift_applied"] is True


def test_hybrid_degrades_cleanly_without_keys(tmp_path: Path):
    etf = LiveQuotedPaperAdapter(price_cache_path=tmp_path / "prices.json")
    hybrid = HybridBrokerAdapter(None, etf, degraded_reason="keys missing")
    rec = hybrid.place_order(_btc_buy("MARKET", stop_loss_price=None, take_profit_price=None, bracket_mode="NONE"), "idem_d")
    assert rec.execution_venue == "MOCK_SIMULATOR_FALLBACK"
