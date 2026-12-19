"""
Pluggable Broker Execution Adapters (`BrokerAdapter` Protocol).

Implementations:
1. ``MockBrokerAdapter`` (Default, ``EXECUTION_MODE=MOCK``):
   - Full working in-memory/JSON order simulator applying realistic ``friction.py``
     PMK 50/2025 taxes, spreads, and broker commissions.
   - Enforces idempotency keys and supports injectable simulated slippage drift
     (``set_simulated_drift``) so testers/judges can verify live ``ABORTED_DRIFT`` guardrails.
2. ``AlpacaPaperAdapter`` (``EXECUTION_MODE=ALPACA_PAPER``):
   - Clean REST implementation targeting ``https://paper-api.alpaca.markets``
     supporting ``SGOV``, ``SHY``, ``GLD``, ``UUP``, ``QQQ``, ``BTC/USD``, ``ETH/USD``.
3. ``IndodaxAdapter`` (``EXECUTION_MODE=INDODAX_LIVE``):
   - Clean HMAC-SHA512 Trade API V2 client (``POST https://indodax.com/tapi``).
   - Strictly read + spot-trade only: **no withdraw endpoint is implemented anywhere**,
     and any withdrawal method attempt raises ``PermissionError`` for non-custodial safety.
4. ``ManualTicketAdapter`` (``EXECUTION_MODE=MANUAL_TICKET``):
   - Generates structured, copyable Indonesian RDPU / SBN / Pluang execution tickets
     with IDR amounts, target instruments, and WIB NAV cut-off reminders.
"""
from __future__ import annotations

import hashlib
import hmac
import os
import threading
import time
import urllib.parse
import uuid
from pathlib import Path
from typing import Any, Optional, Protocol

from app.config import (
    ASSET_REGISTRY,
    DEFAULT_FALLBACK_USDIDR,
    HTTP_TIMEOUT_SEC,
    PRICE_CACHE_PATH,
    PRICES_FIXTURE_PATH,
    AssetClass,
    BrokerProfile,
    ExecutionMode,
    get_runtime_settings,
)
from app.friction import calculate_net_execution, resolve_fee_schedule
from app.models import BrokerOrderReceipt, ExecutionResult, TradeInstruction, utc_now_iso
from app.portfolio_manager import _load_json


class BrokerAdapter(Protocol):
    mode_name: str

    def get_account_balances(self) -> dict[str, Any]: ...
    def get_quote(self, symbol: str) -> dict[str, Any]: ...
    def preview_order(self, instruction: TradeInstruction) -> ExecutionResult: ...
    def place_order(self, instruction: TradeInstruction, idempotency_key: str) -> BrokerOrderReceipt: ...
    def get_order_status(self, order_id: str) -> Optional[BrokerOrderReceipt]: ...


def _lookup_cached_price(symbol: str, cache_path: Path = PRICE_CACHE_PATH) -> float:
    upper = symbol.upper()
    info = ASSET_REGISTRY.get(upper)
    yf_sym = info["yf_symbol"] if info else upper

    runtime_cache = _load_json(cache_path, {})
    fixture_cache = _load_json(PRICES_FIXTURE_PATH, {})
    merged = {**fixture_cache, **runtime_cache}

    for candidate in (upper, yf_sym):
        if candidate in merged:
            val = merged[candidate]
            px = val.get("price") if isinstance(val, dict) else val
            if px and float(px) > 0:
                return float(px)
    if upper in ("USDIDR", "IDR=X"):
        return DEFAULT_FALLBACK_USDIDR
    raise ValueError(f"No cached/fixture quote available for symbol '{symbol}'")


class MockBrokerAdapter:
    """
    Deterministic local broker simulator with PMK 50/2025 friction, idempotency cache,
    and injectable slippage drift for interactive HITL guardrail verification.
    """

    mode_name = "MOCK"

    def __init__(
        self,
        storage: Optional[Any] = None,
        price_cache_path: Path = PRICE_CACHE_PATH,
        fee_profile: BrokerProfile = BrokerProfile.MOCK,
    ):
        self.storage = storage
        self.price_cache_path = Path(price_cache_path)
        self.fee_profile = fee_profile
        self._simulated_drift_enabled: bool = False
        self._simulated_drift_pct: float = 0.025  # +2.5% (> 1.0% MAX_SLIPPAGE_PCT)
        self._lock = threading.RLock()
        self._orders_by_id: dict[str, BrokerOrderReceipt] = {}
        self._orders_by_idempotency: dict[str, BrokerOrderReceipt] = {}

    def set_simulated_drift(self, enabled: bool, drift_pct: float = 0.025) -> dict[str, Any]:
        with self._lock:
            self._simulated_drift_enabled = bool(enabled)
            self._simulated_drift_pct = float(drift_pct)
            return self.get_drift_state()

    def get_drift_state(self) -> dict[str, Any]:
        return {
            "enabled": self._simulated_drift_enabled,
            "drift_pct": self._simulated_drift_pct,
        }

    def get_account_balances(self) -> dict[str, Any]:
        if self.storage is not None:
            port = self.storage.load_portfolio()
            prof = self.storage.load_umkm_profile()
            return {
                "broker": "MOCK",
                "cash_usd": port.cash_usd,
                "cash_idr": prof.liquid_cash_idr,
                "holdings": {k: v.units for k, v in port.holdings.items()},
            }
        return {"broker": "MOCK", "cash_usd": 0.0, "cash_idr": 0.0, "holdings": {}}

    def get_quote(self, symbol: str) -> dict[str, Any]:
        sym = symbol.upper()
        base_px = _lookup_cached_price(sym, cache_path=self.price_cache_path)
        is_fx = sym in ("IDR=X", "USDIDR")
        mid_px = base_px
        if self._simulated_drift_enabled and not is_fx:
            mid_px = round(base_px * (1.0 + self._simulated_drift_pct), 6)
        ac_str = ASSET_REGISTRY.get(sym, {}).get("asset_class", AssetClass.US_EQUITY.value)
        _, sched = resolve_fee_schedule(ac_str, "BUY", self.fee_profile)
        sp = 0.0 if is_fx else sched.spread_pct
        return {
            "symbol": sym,
            "mid_price": mid_px,
            "bid": round(mid_px * (1.0 - sp), 6),
            "ask": round(mid_px * (1.0 + sp), 6),
            "simulated_drift_applied": bool(self._simulated_drift_enabled and not is_fx),
            "source": "mock_cache",
        }

    def preview_order(self, instruction: TradeInstruction) -> ExecutionResult:
        quote = self.get_quote(instruction.pluang_ticker)
        mid_px = float(quote["mid_price"])
        ac = instruction.asset_class or AssetClass(
            ASSET_REGISTRY.get(instruction.pluang_ticker.upper(), {}).get("asset_class", "US_EQUITY")
        )
        if instruction.action == "BUY":
            return calculate_net_execution(
                "BUY", ac, mid_px, gross_cash=instruction.total_value, broker_profile=self.fee_profile
            )
        return calculate_net_execution(
            "SELL", ac, mid_px, units=instruction.units, broker_profile=self.fee_profile
        )

    def place_order(self, instruction: TradeInstruction, idempotency_key: str) -> BrokerOrderReceipt:
        if instruction.action not in ("BUY", "SELL"):
            raise ValueError(f"Cannot place broker order for non-executable action '{instruction.action}'")
        composite_key = f"{idempotency_key}:{instruction.pluang_ticker.upper()}:{instruction.action}"
        with self._lock:
            if composite_key in self._orders_by_idempotency:
                return self._orders_by_idempotency[composite_key]

            exec_res = self.preview_order(instruction)
            order_id = f"mock_ord_{uuid.uuid4().hex[:10]}"
            has_exit_legs = (
                instruction.order_class == "BRACKET"
                or (
                    instruction.bracket_mode == "SYNTHETIC_GUARDRAIL"
                    and instruction.stop_loss_price is not None
                    and instruction.take_profit_price is not None
                )
            )
            child_sl_id = f"mock_sl_{uuid.uuid4().hex[:8]}" if has_exit_legs else None
            child_tp_id = f"mock_tp_{uuid.uuid4().hex[:8]}" if has_exit_legs else None
            fill_px = (
                round(instruction.limit_price, 6)
                if (instruction.order_type == "LIMIT" and instruction.limit_price)
                else round(exec_res.exec_price, 6)
            )
            receipt = BrokerOrderReceipt(
                order_id=order_id,
                idempotency_key=composite_key,
                broker_mode=self.mode_name,
                symbol=instruction.pluang_ticker.upper(),
                side=instruction.action,  # type: ignore[arg-type]
                order_type=instruction.order_type,
                order_class=instruction.order_class,
                bracket_mode=instruction.bracket_mode,
                limit_price=instruction.limit_price,
                stop_loss_price=instruction.stop_loss_price,
                take_profit_price=instruction.take_profit_price,
                child_stop_loss_id=child_sl_id,
                child_take_profit_id=child_tp_id,
                bracket_status="ARMED" if has_exit_legs else "NONE",
                requested_units=instruction.units,
                filled_units=round(instruction.units if instruction.order_class == "BRACKET" else exec_res.units, 8),
                mid_price_usd=exec_res.mid_price,
                fill_price_usd=fill_px,
                gross_usd=round(exec_res.gross_value, 4),
                net_usd=round(exec_res.net_value, 4),
                fee_usd=round(exec_res.fee_usd, 4),
                tax_ppn_usd=round(exec_res.tax_ppn_usd, 4),
                tax_pph_usd=round(exec_res.tax_pph_usd, 4),
                exchange_fee_usd=round(exec_res.exchange_fee_usd, 4),
                spread_cost_usd=round(exec_res.spread_cost_usd, 4),
                status="FILLED",
                executed_at=utc_now_iso(),
            )
            self._orders_by_id[order_id] = receipt
            self._orders_by_idempotency[composite_key] = receipt
            return receipt

    def get_order_status(self, order_id: str) -> Optional[BrokerOrderReceipt]:
        with self._lock:
            return self._orders_by_id.get(order_id)


class ManualTicketAdapter:
    """
    Produces structured, copyable Indonesian RDPU / SBN / Pluang manual execution tickets.
    Ideal for non-API retail instruments (Reksadana Pasar Uang, SBN Ritel, Pluang Digital Gold).
    """

    mode_name = "MANUAL_TICKET"

    def __init__(self, price_cache_path: Path = PRICE_CACHE_PATH):
        self.price_cache_path = Path(price_cache_path)
        self._tickets: dict[str, BrokerOrderReceipt] = {}
        self._by_idem: dict[str, BrokerOrderReceipt] = {}

    def get_account_balances(self) -> dict[str, Any]:
        return {"broker": "MANUAL_TICKET", "note": "Non-custodial manual execution ticket generator"}

    def get_quote(self, symbol: str) -> dict[str, Any]:
        px = _lookup_cached_price(symbol, cache_path=self.price_cache_path)
        return {"symbol": symbol.upper(), "mid_price": px, "bid": px, "ask": px, "source": "reference_nav"}

    def preview_order(self, instruction: TradeInstruction) -> ExecutionResult:
        px = float(self.get_quote(instruction.pluang_ticker)["mid_price"])
        ac = instruction.asset_class or AssetClass.MUTUAL_FUND
        if instruction.action == "BUY":
            return calculate_net_execution(
                "BUY", ac, px, gross_cash=instruction.total_value, broker_profile=BrokerProfile.MANUAL_TICKET
            )
        return calculate_net_execution(
            "SELL", ac, px, units=instruction.units, broker_profile=BrokerProfile.MANUAL_TICKET
        )

    def place_order(self, instruction: TradeInstruction, idempotency_key: str) -> BrokerOrderReceipt:
        composite_key = f"{idempotency_key}:{instruction.pluang_ticker.upper()}:{instruction.action}"
        if composite_key in self._by_idem:
            return self._by_idem[composite_key]

        exec_res = self.preview_order(instruction)
        fx = _lookup_cached_price("IDR=X", cache_path=self.price_cache_path)
        amount_idr = round(exec_res.gross_value * fx, 0)
        order_id = f"ticket_{uuid.uuid4().hex[:10]}"
        target_instrument = instruction.pluang_alt if instruction.pluang_alt != "-" else instruction.pluang_ticker
        ticket_payload = {
            "ticket_id": order_id,
            "action": instruction.action,
            "reference_ticker": instruction.pluang_ticker,
            "indonesian_instrument": target_instrument,
            "amount_idr": amount_idr,
            "amount_usd_equiv": round(exec_res.gross_value, 2),
            "fx_reference_usdidr": fx,
            "cutoff_reminder_wib": "Submit before 13:00 WIB on Bursa Efek Indonesia business days for T+0 RDPU NAV.",
            "tax_treatment": exec_res.tax_regime_note,
        }
        receipt = BrokerOrderReceipt(
            order_id=order_id,
            idempotency_key=composite_key,
            broker_mode=self.mode_name,
            symbol=instruction.pluang_ticker.upper(),
            side=instruction.action,  # type: ignore[arg-type]
            requested_units=instruction.units,
            filled_units=round(exec_res.units, 8),
            mid_price_usd=exec_res.mid_price,
            fill_price_usd=round(exec_res.exec_price, 6),
            gross_usd=round(exec_res.gross_value, 4),
            net_usd=round(exec_res.net_value, 4),
            fee_usd=round(exec_res.fee_usd, 4),
            tax_ppn_usd=round(exec_res.tax_ppn_usd, 4),
            tax_pph_usd=round(exec_res.tax_pph_usd, 4),
            exchange_fee_usd=round(exec_res.exchange_fee_usd, 4),
            spread_cost_usd=round(exec_res.spread_cost_usd, 4),
            status="TICKET_READY",
            executed_at=utc_now_iso(),
            manual_ticket=ticket_payload,
        )
        self._tickets[order_id] = receipt
        self._by_idem[composite_key] = receipt
        return receipt

    def get_order_status(self, order_id: str) -> Optional[BrokerOrderReceipt]:
        return self._tickets.get(order_id)


class AlpacaPaperAdapter:
    """
    Alpaca Paper Trading REST Adapter (paper-api.alpaca.markets).
    Supports SGOV, SHY, GLD, UUP, QQQ, BTC/USD, ETH/USD.
    """

    mode_name = "ALPACA_PAPER"
    SUPPORTED_SYMBOLS = {
        "SGOV": "SGOV",
        "STIP": "STIP",
        "SHY": "SHY",
        "GLD": "GLD",
        "UUP": "UUP",
        "FXY": "FXY",
        "FXF": "FXF",
        "IGOV": "IGOV",
        "QQQ": "QQQ",
        "BTC": "BTC/USD",
        "ETH": "ETH/USD",
    }

    def __init__(
        self,
        api_key: Optional[str] = None,
        secret_key: Optional[str] = None,
        base_url: Optional[str] = None,
    ):
        self.api_key = (api_key or os.getenv("ALPACA_API_KEY") or "").strip()
        self.secret_key = (secret_key or os.getenv("ALPACA_SECRET_KEY") or "").strip()
        self.base_url = (base_url or os.getenv("ALPACA_BASE_URL") or "https://paper-api.alpaca.markets").rstrip("/")
        if "paper-api.alpaca.markets" not in self.base_url:
            raise ValueError(
                f"AlpacaPaperAdapter strictly targets paper-api.alpaca.markets; refused URL '{self.base_url}'."
            )
        if not self.api_key or not self.secret_key:
            raise RuntimeError(
                "EXECUTION_MODE=ALPACA_PAPER requires ALPACA_API_KEY and ALPACA_SECRET_KEY in .env. "
                "Use EXECUTION_MODE=MOCK for offline zero-key execution."
            )

    def _ensure_online(self) -> None:
        if get_runtime_settings().offline_mode:
            raise RuntimeError("Cannot call Alpaca Paper REST API while OFFLINE_MODE=true.")

    def _headers(self) -> dict[str, str]:
        return {
            "APCA-API-KEY-ID": self.api_key,
            "APCA-API-SECRET-KEY": self.secret_key,
            "Accept": "application/json",
        }

    def get_account_balances(self) -> dict[str, Any]:
        self._ensure_online()
        import requests

        resp = requests.get(f"{self.base_url}/v2/account", headers=self._headers(), timeout=HTTP_TIMEOUT_SEC)
        resp.raise_for_status()
        acc = resp.json()
        return {
            "broker": "ALPACA_PAPER",
            "cash_usd": float(acc.get("cash", 0.0)),
            "buying_power_usd": float(acc.get("buying_power", 0.0)),
            "status": acc.get("status"),
        }

    def get_quote(self, symbol: str) -> dict[str, Any]:
        if get_runtime_settings().offline_mode:
            px = _lookup_cached_price(symbol)
            return {"symbol": symbol.upper(), "mid_price": px, "bid": px, "ask": px, "source": "offline_cache"}
        import requests

        alpaca_sym = self.SUPPORTED_SYMBOLS.get(symbol.upper(), symbol.upper())
        data_url = "https://data.alpaca.markets"
        if "/" in alpaca_sym:
            resp = requests.get(
                f"{data_url}/v1beta3/crypto/us/latest/quotes",
                params={"symbols": alpaca_sym},
                headers=self._headers(),
                timeout=HTTP_TIMEOUT_SEC,
            )
            resp.raise_for_status()
            q = resp.json()["quotes"][alpaca_sym]
            bid, ask = float(q["bp"]), float(q["ap"])
        else:
            resp = requests.get(
                f"{data_url}/v2/stocks/{alpaca_sym}/quotes/latest",
                headers=self._headers(),
                timeout=HTTP_TIMEOUT_SEC,
            )
            resp.raise_for_status()
            q = resp.json()["quote"]
            bid, ask = float(q["bp"]), float(q["ap"])
        mid = (bid + ask) / 2.0 if (bid and ask) else (ask or bid)
        return {"symbol": symbol.upper(), "mid_price": mid, "bid": bid, "ask": ask, "source": "alpaca_live"}

    def preview_order(self, instruction: TradeInstruction) -> ExecutionResult:
        mid_px = float(self.get_quote(instruction.pluang_ticker)["mid_price"])
        ac = instruction.asset_class or AssetClass.US_EQUITY
        if instruction.action == "BUY":
            return calculate_net_execution(
                "BUY", ac, mid_px, gross_cash=instruction.total_value, broker_profile=BrokerProfile.ALPACA_PAPER
            )
        return calculate_net_execution(
            "SELL", ac, mid_px, units=instruction.units, broker_profile=BrokerProfile.ALPACA_PAPER
        )

    def build_order_request(
        self, instruction: TradeInstruction, idempotency_key: str
    ) -> tuple[Optional[Any], dict[str, Any]]:
        """
        Build both an optional ``alpaca.trading.requests`` SDK object (when ``alpaca-py`` is installed)
        and the canonical Alpaca v2 REST JSON payload supporting Limit + OCO Bracket Orders.
        """
        sym = instruction.pluang_ticker.upper()
        if sym not in self.SUPPORTED_SYMBOLS:
            raise ValueError(f"Symbol '{sym}' is not supported by AlpacaPaperAdapter.")
        alpaca_sym = self.SUPPORTED_SYMBOLS[sym]
        client_oid = f"{idempotency_key}-{sym}-{instruction.action}"[:48]
        sdk_req: Optional[Any] = None

        if instruction.order_class == "BRACKET":
            if (
                instruction.limit_price is None
                or instruction.take_profit_price is None
                or instruction.stop_loss_price is None
            ):
                raise ValueError(f"BRACKET order on {sym} requires limit_price, take_profit_price, and stop_loss_price")
            whole_qty = int(round(instruction.units))
            payload: dict[str, Any] = {
                "symbol": alpaca_sym,
                "qty": str(whole_qty),
                "side": instruction.action.lower(),
                "type": "limit",
                "time_in_force": "gtc",
                "order_class": "bracket",
                "extended_hours": False,
                "limit_price": str(round(instruction.limit_price, 2)),
                "take_profit": {"limit_price": str(round(instruction.take_profit_price, 2))},
                "stop_loss": {"stop_price": str(round(instruction.stop_loss_price, 2))},
                "client_order_id": client_oid,
            }
            try:
                from alpaca.trading.enums import OrderClass, OrderSide, TimeInForce  # type: ignore[import-not-found]
                from alpaca.trading.requests import (  # type: ignore[import-not-found]
                    LimitOrderRequest,
                    StopLossRequest,
                    TakeProfitRequest,
                )

                sdk_req = LimitOrderRequest(
                    symbol=alpaca_sym,
                    qty=whole_qty,
                    side=OrderSide.BUY if instruction.action == "BUY" else OrderSide.SELL,
                    time_in_force=TimeInForce.GTC,
                    order_class=OrderClass.BRACKET,
                    limit_price=round(instruction.limit_price, 2),
                    take_profit=TakeProfitRequest(limit_price=round(instruction.take_profit_price, 2)),
                    stop_loss=StopLossRequest(stop_price=round(instruction.stop_loss_price, 2)),
                    extended_hours=False,
                    client_order_id=client_oid,
                )
            except ImportError:
                sdk_req = None
            return sdk_req, payload

        if instruction.order_type == "LIMIT" and instruction.limit_price is not None:
            tif = instruction.time_in_force.lower() if "/" not in alpaca_sym else "gtc"
            payload = {
                "symbol": alpaca_sym,
                "qty": str(instruction.units),
                "side": instruction.action.lower(),
                "type": "limit",
                "time_in_force": tif,
                "order_class": "simple",
                "extended_hours": False,
                "limit_price": str(round(instruction.limit_price, 2)),
                "client_order_id": client_oid,
            }
            return None, payload

        # Market Simple order (e.g., EMERGENCY_RECALL)
        payload = {
            "symbol": alpaca_sym,
            "side": instruction.action.lower(),
            "type": "market",
            "time_in_force": "gtc" if "/" in alpaca_sym else "day",
            "client_order_id": client_oid,
        }
        if instruction.action == "BUY":
            payload["notional"] = str(round(instruction.total_value, 2))
        else:
            payload["qty"] = str(instruction.units)
        return None, payload

    def place_order(self, instruction: TradeInstruction, idempotency_key: str) -> BrokerOrderReceipt:
        self._ensure_online()
        import requests

        sym = instruction.pluang_ticker.upper()
        _, payload = self.build_order_request(instruction, idempotency_key)
        client_oid = payload["client_order_id"]

        resp = requests.post(
            f"{self.base_url}/v2/orders",
            json=payload,
            headers=self._headers(),
            timeout=HTTP_TIMEOUT_SEC,
        )
        resp.raise_for_status()
        data = resp.json()
        preview = self.preview_order(instruction)
        filled_px = float(data.get("filled_avg_price") or instruction.limit_price or preview.exec_price)
        filled_qty = float(data.get("filled_qty") or instruction.units or preview.units)
        legs = data.get("legs") or []
        tp_leg_id = next((str(l["id"]) for l in legs if "limit" in str(l.get("type", ""))), None)
        sl_leg_id = next((str(l["id"]) for l in legs if "stop" in str(l.get("type", ""))), None)
        return BrokerOrderReceipt(
            order_id=str(data["id"]),
            idempotency_key=client_oid,
            broker_mode=self.mode_name,
            symbol=sym,
            side=instruction.action,  # type: ignore[arg-type]
            order_type=instruction.order_type,
            order_class=instruction.order_class,
            bracket_mode=instruction.bracket_mode,
            limit_price=instruction.limit_price,
            stop_loss_price=instruction.stop_loss_price,
            take_profit_price=instruction.take_profit_price,
            child_stop_loss_id=sl_leg_id,
            child_take_profit_id=tp_leg_id,
            bracket_status="ARMED" if instruction.order_class == "BRACKET" else "NONE",
            requested_units=instruction.units,
            filled_units=filled_qty,
            mid_price_usd=preview.mid_price,
            fill_price_usd=filled_px,
            gross_usd=preview.gross_value,
            net_usd=preview.net_value,
            fee_usd=preview.fee_usd,
            exchange_fee_usd=preview.exchange_fee_usd,
            spread_cost_usd=preview.spread_cost_usd,
            status="FILLED",
            executed_at=utc_now_iso(),
        )

    def get_order_status(self, order_id: str) -> Optional[BrokerOrderReceipt]:
        self._ensure_online()
        import requests

        resp = requests.get(
            f"{self.base_url}/v2/orders/{order_id}", headers=self._headers(), timeout=HTTP_TIMEOUT_SEC
        )
        if resp.status_code == 404:
            return None
        resp.raise_for_status()
        d = resp.json()
        return BrokerOrderReceipt(
            order_id=str(d["id"]),
            idempotency_key=str(d.get("client_order_id", "")),
            broker_mode=self.mode_name,
            symbol=str(d["symbol"]),
            side=str(d["side"]).upper(),  # type: ignore[arg-type]
            requested_units=float(d.get("qty") or 0.0),
            filled_units=float(d.get("filled_qty") or 0.0),
            mid_price_usd=float(d.get("filled_avg_price") or 0.0),
            fill_price_usd=float(d.get("filled_avg_price") or 0.0),
            gross_usd=float(d.get("notional") or 0.0),
            net_usd=float(d.get("notional") or 0.0),
            fee_usd=0.0,
            status="FILLED" if d.get("status") == "filled" else "TICKET_READY",
            executed_at=str(d.get("updated_at") or utc_now_iso()),
        )


class IndodaxAdapter:
    """
    Indodax Trade API V2 Client (HMAC-SHA512 over POST https://indodax.com/tapi).

    NON-CUSTODIAL SECURITY INVARIANT:
    - Assumes trade-only + read-only API keys.
    - Withdrawal methods (``withdrawCoin``, ``withdrawIdr``) are strictly prohibited and
      never implemented; any attempt to invoke a withdrawal raises ``PermissionError``.
    """

    mode_name = "INDODAX_LIVE"
    TAPI_URL = "https://indodax.com/tapi"
    PUBLIC_TICKER_URL = "https://indodax.com/api/ticker"
    ALLOWED_TAPI_METHODS = frozenset({"getInfo", "trade", "getOrder", "openOrders", "tradeHistory"})
    PROHIBITED_METHODS = frozenset({"withdrawCoin", "withdrawIdr", "withdraw"})
    PAIR_MAP = {"BTC": "btcidr", "ETH": "ethidr", "USDT": "usdtidr"}

    def __init__(self, api_key: Optional[str] = None, secret_key: Optional[str] = None):
        self.api_key = (api_key or os.getenv("INDODAX_API_KEY") or "").strip()
        self.secret_key = (secret_key or os.getenv("INDODAX_SECRET_KEY") or "").strip()
        if not self.api_key or not self.secret_key:
            raise RuntimeError(
                "EXECUTION_MODE=INDODAX_LIVE requires INDODAX_API_KEY and INDODAX_SECRET_KEY "
                "(read+trade permission ONLY; never grant withdraw permission)."
            )

    def withdraw(self, *args: Any, **kwargs: Any) -> None:
        raise PermissionError(
            "NON_CUSTODIAL_VIOLATION: Withdrawal capability is permanently omitted and prohibited in IndodaxAdapter."
        )

    def sign_payload(self, params: dict[str, Any]) -> tuple[str, str]:
        """Compute URL-encoded body and HMAC-SHA512 hex signature for Indodax Trade API V2."""
        method = str(params.get("method", ""))
        if method in self.PROHIBITED_METHODS or "withdraw" in method.lower():
            raise PermissionError(
                f"NON_CUSTODIAL_VIOLATION: Method '{method}' is prohibited. IndodaxAdapter is strictly read+trade only."
            )
        if method not in self.ALLOWED_TAPI_METHODS:
            raise ValueError(f"Unsupported Indodax TAPI method '{method}'. Allowed: {sorted(self.ALLOWED_TAPI_METHODS)}")
        encoded = urllib.parse.urlencode(params)
        signature = hmac.new(
            self.secret_key.encode("utf-8"),
            encoded.encode("utf-8"),
            hashlib.sha512,
        ).hexdigest()
        return encoded, signature

    def _call_tapi(self, method: str, extra_params: Optional[dict[str, Any]] = None) -> dict[str, Any]:
        if method in self.PROHIBITED_METHODS or "withdraw" in method.lower():
            raise PermissionError(
                f"NON_CUSTODIAL_VIOLATION: Method '{method}' is prohibited in IndodaxAdapter."
            )
        if get_runtime_settings().offline_mode:
            raise RuntimeError("Cannot call Indodax live API while OFFLINE_MODE=true.")
        import requests

        params: dict[str, Any] = {"method": method, "timestamp": int(time.time() * 1000), "recvWindow": 5000}
        if extra_params:
            params.update(extra_params)
        body, sig = self.sign_payload(params)
        headers = {
            "Key": self.api_key,
            "Sign": sig,
            "Content-Type": "application/x-www-form-urlencoded",
        }
        resp = requests.post(self.TAPI_URL, data=body, headers=headers, timeout=HTTP_TIMEOUT_SEC)
        resp.raise_for_status()
        payload = resp.json()
        if int(payload.get("success", 0)) != 1:
            raise RuntimeError(f"Indodax TAPI error: {payload.get('error', 'unknown error')}")
        return payload.get("return", {})

    def get_account_balances(self) -> dict[str, Any]:
        info = self._call_tapi("getInfo")
        bal = info.get("balance", {})
        return {
            "broker": "INDODAX_LIVE",
            "cash_idr": float(bal.get("idr", 0.0)),
            "holdings": {
                "BTC": float(bal.get("btc", 0.0)),
                "ETH": float(bal.get("eth", 0.0)),
                "USDT": float(bal.get("usdt", 0.0)),
            },
        }

    def get_quote(self, symbol: str) -> dict[str, Any]:
        sym = symbol.upper()
        if get_runtime_settings().offline_mode:
            px = _lookup_cached_price(sym)
            return {"symbol": sym, "mid_price": px, "bid": px, "ask": px, "source": "offline_cache"}
        import requests

        pair = self.PAIR_MAP.get(sym)
        if not pair:
            raise ValueError(f"IndodaxAdapter supports {list(self.PAIR_MAP.keys())}, got '{sym}'")
        fx = _lookup_cached_price("IDR=X")
        resp = requests.get(f"{self.PUBLIC_TICKER_URL}/{pair}", timeout=HTTP_TIMEOUT_SEC)
        resp.raise_for_status()
        t = resp.json()["ticker"]
        bid_usd = float(t["buy"]) / fx
        ask_usd = float(t["sell"]) / fx
        mid_usd = (bid_usd + ask_usd) / 2.0
        return {"symbol": sym, "mid_price": mid_usd, "bid": bid_usd, "ask": ask_usd, "source": "indodax_live"}

    def preview_order(self, instruction: TradeInstruction) -> ExecutionResult:
        mid_px = float(self.get_quote(instruction.pluang_ticker)["mid_price"])
        if instruction.action == "BUY":
            return calculate_net_execution(
                "BUY", AssetClass.CRYPTO, mid_px, gross_cash=instruction.total_value, broker_profile=BrokerProfile.INDODAX
            )
        return calculate_net_execution(
            "SELL", AssetClass.CRYPTO, mid_px, units=instruction.units, broker_profile=BrokerProfile.INDODAX
        )

    def place_order(self, instruction: TradeInstruction, idempotency_key: str) -> BrokerOrderReceipt:
        sym = instruction.pluang_ticker.upper()
        pair = self.PAIR_MAP.get(sym)
        if not pair:
            raise ValueError(f"Symbol '{sym}' cannot be executed on Indodax (supported: {list(self.PAIR_MAP)})")
        preview = self.preview_order(instruction)
        fx = _lookup_cached_price("IDR=X")
        price_idr = int(round(preview.exec_price * fx))
        trade_params: dict[str, Any] = {
            "pair": pair,
            "type": instruction.action.lower(),
            "price": price_idr,
            "client_order_id": f"{idempotency_key}-{sym}"[:36],
        }
        if instruction.action == "BUY":
            trade_params["idr"] = int(round(instruction.total_value * fx))
        else:
            trade_params[sym.lower()] = instruction.units

        res = self._call_tapi("trade", trade_params)
        return BrokerOrderReceipt(
            order_id=str(res.get("order_id", f"idx_{uuid.uuid4().hex[:8]}")),
            idempotency_key=trade_params["client_order_id"],
            broker_mode=self.mode_name,
            symbol=sym,
            side=instruction.action,  # type: ignore[arg-type]
            requested_units=instruction.units,
            filled_units=preview.units,
            mid_price_usd=preview.mid_price,
            fill_price_usd=preview.exec_price,
            gross_usd=preview.gross_value,
            net_usd=preview.net_value,
            fee_usd=preview.fee_usd,
            tax_ppn_usd=preview.tax_ppn_usd,
            tax_pph_usd=preview.tax_pph_usd,
            exchange_fee_usd=preview.exchange_fee_usd,
            spread_cost_usd=preview.spread_cost_usd,
            status="FILLED",
            executed_at=utc_now_iso(),
        )

    def get_order_status(self, order_id: str) -> Optional[BrokerOrderReceipt]:
        res = self._call_tapi("getOrder", {"pair": "btcidr", "order_id": order_id})
        order = res.get("order")
        if not order:
            return None
        return BrokerOrderReceipt(
            order_id=str(order_id),
            idempotency_key=str(order.get("client_order_id", "")),
            broker_mode=self.mode_name,
            symbol="BTC",
            side=str(order.get("type", "BUY")).upper(),  # type: ignore[arg-type]
            requested_units=0.0,
            filled_units=0.0,
            mid_price_usd=0.0,
            fill_price_usd=0.0,
            gross_usd=0.0,
            net_usd=0.0,
            fee_usd=0.0,
            status="FILLED" if order.get("status") == "filled" else "TICKET_READY",
            executed_at=utc_now_iso(),
        )


def build_broker_adapter(
    storage: Optional[Any] = None,
    mock_singleton: Optional[MockBrokerAdapter] = None,
) -> BrokerAdapter:
    cfg = get_runtime_settings()
    if cfg.execution_mode is ExecutionMode.MOCK:
        return mock_singleton or MockBrokerAdapter(storage=storage, fee_profile=cfg.broker_fee_profile)
    if cfg.execution_mode is ExecutionMode.MANUAL_TICKET:
        return ManualTicketAdapter()
    if cfg.execution_mode is ExecutionMode.ALPACA_PAPER:
        return AlpacaPaperAdapter()
    if cfg.execution_mode is ExecutionMode.INDODAX_LIVE:
        return IndodaxAdapter()
    return mock_singleton or MockBrokerAdapter(storage=storage)
