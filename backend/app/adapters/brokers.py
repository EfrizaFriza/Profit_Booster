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
import logging
import math
import os
import re
import threading
import time
import urllib.parse
import uuid
from decimal import ROUND_FLOOR, ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Any, Optional, Protocol

from app.config import (
    ASSET_REGISTRY,
    BINANCE_TESTNET_URL_PREFIX,
    binance_testnet_configured,
    get_binance_symbol_map,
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
from app.portfolio_manager import YFinancePriceProvider, _load_json

log = logging.getLogger(__name__)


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
    venue_label = "MOCK_SIMULATOR"

    def _base_price(self, sym: str) -> float:
        return _lookup_cached_price(sym, cache_path=self.price_cache_path)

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
        base_px = self._base_price(sym)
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
                execution_venue=self.venue_label,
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
    Produces structured, copyable OJK-compliant Pluang manual execution tickets.
    Supports any spot Pluang holding (US ETF/Stock, IDX Stock, Crypto, Digital Gold, RDPU)
    and integrates with the pre-commit drift simulator for live guardrail testing.
    """

    mode_name = "MANUAL_TICKET"

    def __init__(
        self,
        price_cache_path: Path = PRICE_CACHE_PATH,
        storage: Optional[Any] = None,
        drift_source: Optional[MockBrokerAdapter] = None,
    ):
        self.price_cache_path = Path(price_cache_path)
        self.storage = storage
        self._drift_source = drift_source
        self._tickets: dict[str, BrokerOrderReceipt] = {}
        self._by_idem: dict[str, BrokerOrderReceipt] = {}

    def get_account_balances(self) -> dict[str, Any]:
        return {"broker": "MANUAL_TICKET", "note": "Non-custodial OJK Pluang manual ticket generator"}

    def get_quote(self, symbol: str) -> dict[str, Any]:
        sym = symbol.upper()
        is_fx = sym in ("IDR=X", "USDIDR")
        px: Optional[float] = None
        src = "reference_nav"

        try:
            px = _lookup_cached_price(sym, cache_path=self.price_cache_path)
        except ValueError:
            px = None

        if px is None and not get_runtime_settings().offline_mode and not is_fx:
            try:
                from app.pluang_catalog import TROY_OZ_TO_GRAMS, get_catalog_asset, resolve_yf_symbol

                cat = get_catalog_asset(sym)
                ac = cat.asset_class if cat else "US_EQUITY"
                if self.storage is not None:
                    h = self.storage.load_portfolio().holdings.get(sym)
                    if h and h.asset_class:
                        ac = h.asset_class.value
                yf_sym = resolve_yf_symbol(sym, ac)
                provider = YFinancePriceProvider(cache_path=self.price_cache_path, offline=False)
                q = provider([yf_sym]).get(yf_sym)
                if q:
                    raw_px, src = q
                    if ac == "IDX_EQUITY" or yf_sym.endswith(".JK"):
                        fx = _lookup_cached_price("IDR=X", cache_path=self.price_cache_path)
                        px = round(raw_px / fx, 6)
                    elif ac == "DIGITAL_GOLD" or yf_sym == "GC=F":
                        px = round(raw_px / TROY_OZ_TO_GRAMS, 4)
                    else:
                        px = float(raw_px)
            except Exception:
                px = None

        if px is None and self.storage is not None:
            h = self.storage.load_portfolio().holdings.get(sym)
            if h and h.avg_cost > 0:
                px = float(h.avg_cost)
                src = "portfolio_cost"

        if px is None:
            from app.pluang_catalog import get_catalog_asset

            cat = get_catalog_asset(sym)
            if cat and cat.fallback_price_usd:
                px = float(cat.fallback_price_usd)
                src = "catalog_fallback"

        if px is None:
            raise ValueError(f"No quote available for symbol '{symbol}'")

        if self._drift_source is not None and not is_fx:
            drift_state = self._drift_source.get_drift_state()
            if drift_state.get("enabled"):
                px = round(px * (1.0 + float(drift_state.get("drift_pct", 0.025))), 6)

        return {"symbol": sym, "mid_price": px, "bid": px, "ask": px, "source": src}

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
        fx = float(self.get_quote("IDR=X")["mid_price"])
        amount_idr = round(exec_res.gross_value * fx, 0)
        order_id = f"ticket_{uuid.uuid4().hex[:10]}"
        target_instrument = instruction.pluang_alt if instruction.pluang_alt != "-" else instruction.pluang_ticker
        ticket_payload = {
            "ticket_id": order_id,
            "platform": "Pluang (OJK / Bappebti Regulated — Manual Execution)",
            "action": instruction.action,
            "order_type": instruction.order_type,
            "ticker": instruction.pluang_ticker,
            "asset_class": (instruction.asset_class.value if instruction.asset_class else "US_EQUITY"),
            "indonesian_instrument": target_instrument,
            "units": round(exec_res.units, 6),
            "limit_price_usd": instruction.limit_price,
            "stop_loss_usd": instruction.stop_loss_price,
            "take_profit_usd": instruction.take_profit_price,
            "amount_idr": amount_idr,
            "amount_usd_equiv": round(exec_res.gross_value, 2),
            "fx_reference_usdidr": fx,
            "est_fee_usd": round(exec_res.fee_usd, 4),
            "tax_treatment": exec_res.tax_regime_note,
            "reminder": "Verify live quote, spread & FX rate inside the Pluang app before confirming.",
            "cutoff_reminder_wib": "Submit before 13:00 WIB on Bursa Efek Indonesia business days for T+0 RDPU NAV.",
        }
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
            execution_venue="PLUANG_OJK_MANUAL_TICKET",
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


class BrokerOrderError(RuntimeError):
    """Clean descriptive broker-side or pre-flight order rejection."""

    def __init__(self, message: str, code: Optional[int] = None):
        super().__init__(message)
        self.code = code


class BinanceTestnetAdapter:
    """
    Binance Spot **Testnet** adapter (pure ``httpx`` + HMAC-SHA256; no third-party SDK).

    Safety: refuses any base URL that is not ``https://testnet.binance.vision`` (never real money).
    Supports MARKET/LIMIT entries and attaches a native OCO (``POST /api/v3/orderList/oco``)
    take-profit / stop-loss pair once a BUY is filled, degrading gracefully to a synthetic
    guardrail when the entry is resting or the OCO leg is rejected.
    """

    mode_name = "BINANCE_TESTNET"
    venue = "BINANCE_SPOT_TESTNET"
    RECV_WINDOW_MS = 10000
    _CID_RE = re.compile(r"^[.A-Z:/a-z0-9_-]{1,36}$")

    def __init__(
        self,
        api_key: Optional[str] = None,
        api_secret: Optional[str] = None,
        base_url: Optional[str] = None,
        symbol_map: Optional[dict[str, str]] = None,
        client: Optional[Any] = None,
        fee_profile: BrokerProfile = BrokerProfile.MOCK,
    ):
        self.api_key = (api_key if api_key is not None else os.getenv("BINANCE_TESTNET_API_KEY", "")).strip()
        self.api_secret = (
            api_secret if api_secret is not None else os.getenv("BINANCE_TESTNET_API_SECRET", "")
        ).strip()
        self.base_url = (
            base_url or os.getenv("BINANCE_TESTNET_BASE_URL") or BINANCE_TESTNET_URL_PREFIX
        ).strip().rstrip("/")
        if not self.base_url.startswith(BINANCE_TESTNET_URL_PREFIX):
            raise ValueError(
                f"BinanceTestnetAdapter strictly targets {BINANCE_TESTNET_URL_PREFIX}; refused URL '{self.base_url}'."
            )
        self.symbol_map = {k.upper(): v.upper() for k, v in (symbol_map or get_binance_symbol_map()).items()}
        self.fee_profile = fee_profile
        self._injected_client = client is not None
        self._client = client
        self._time_offset_ms: Optional[int] = None
        self._filters: dict[str, dict[str, Decimal]] = {}

    # ------------------------------ plumbing ------------------------------ #
    @property
    def configured(self) -> bool:
        return bool(self.api_key and self.api_secret)

    def _http(self) -> Any:
        if self._client is None:
            import httpx

            self._client = httpx.Client(timeout=10.0)
        return self._client

    def _ensure_online(self) -> None:
        if not self._injected_client and get_runtime_settings().offline_mode:
            raise RuntimeError("Cannot call Binance Testnet API while OFFLINE_MODE=true.")

    def sign(self, query_string: str) -> str:
        return hmac.new(self.api_secret.encode("utf-8"), query_string.encode("utf-8"), hashlib.sha256).hexdigest()

    def _sync_time(self) -> int:
        local_ms = int(time.time() * 1000)
        data = self._request("GET", "/api/v3/time")
        self._time_offset_ms = int(data["serverTime"]) - local_ms
        return self._time_offset_ms

    def _request(
        self,
        method: str,
        path: str,
        params: Optional[dict[str, Any]] = None,
        signed: bool = False,
        _retried: bool = False,
    ) -> Any:
        self._ensure_online()
        params = {k: str(v) for k, v in (params or {}).items() if v is not None}
        headers: dict[str, str] = {}
        if signed:
            if not self.configured:
                raise BrokerOrderError("BINANCE_TESTNET_API_KEY / BINANCE_TESTNET_API_SECRET are not configured.")
            if self._time_offset_ms is None:
                self._sync_time()
            params["timestamp"] = str(int(time.time() * 1000) + int(self._time_offset_ms or 0))
            params["recvWindow"] = str(self.RECV_WINDOW_MS)
            query = urllib.parse.urlencode(params)
            query += "&signature=" + self.sign(query)
            headers["X-MBX-APIKEY"] = self.api_key
        else:
            query = urllib.parse.urlencode(params)
        url = f"{self.base_url}{path}" + (f"?{query}" if query else "")
        try:
            resp = self._http().request(method, url, headers=headers)
        except Exception as exc:  # network / timeout
            raise BrokerOrderError(f"Binance Testnet request failed: {type(exc).__name__}: {exc}") from exc
        try:
            data = resp.json()
        except ValueError:
            data = {"code": -1, "msg": resp.text[:200]}
        if isinstance(data, dict) and isinstance(data.get("code"), int) and data["code"] < 0:
            if data["code"] == -1021 and signed and not _retried:
                self._sync_time()
                return self._request(method, path, {k: v for k, v in params.items() if k not in ("timestamp", "recvWindow", "signature")}, signed=True, _retried=True)
            raise BrokerOrderError(f"Binance {data['code']}: {data.get('msg', 'error')}", code=data["code"])
        if resp.status_code >= 400:
            raise BrokerOrderError(f"Binance HTTP {resp.status_code}: {str(data)[:200]}")
        return data

    def ping(self) -> dict[str, Any]:
        data = self._request("GET", "/api/v3/time")
        return {"server_time": data.get("serverTime")}

    # ----------------------- filters & quantization ------------------------ #
    def resolve_pair(self, symbol: str) -> str:
        s = symbol.upper()
        return self.symbol_map.get(s, s if s.endswith("USDT") else "")

    def supports(self, symbol: str) -> bool:
        return bool(self.resolve_pair(symbol))

    def symbol_filters(self, symbol: str) -> dict[str, Decimal]:
        pair = self.resolve_pair(symbol)
        if not pair:
            raise BrokerOrderError(f"Symbol '{symbol}' is not mapped to a Binance Testnet pair.")
        if pair in self._filters:
            return self._filters[pair]
        data = self._request("GET", "/api/v3/exchangeInfo", {"symbol": pair})
        syms = data.get("symbols") or []
        if not syms:
            raise BrokerOrderError(f"Binance exchangeInfo returned no symbol for {pair}.")
        out = {"tickSize": Decimal("0.01"), "stepSize": Decimal("0.00001"), "minQty": Decimal("0"), "minNotional": Decimal("0")}
        for f in syms[0].get("filters", []):
            ft = f.get("filterType")
            if ft == "PRICE_FILTER":
                out["tickSize"] = Decimal(str(f["tickSize"]))
            elif ft == "LOT_SIZE":
                out["stepSize"] = Decimal(str(f["stepSize"]))
                out["minQty"] = Decimal(str(f["minQty"]))
            elif ft in ("NOTIONAL", "MIN_NOTIONAL"):
                out["minNotional"] = Decimal(str(f.get("minNotional", "0")))
        self._filters[pair] = out
        return out

    @staticmethod
    def _fmt(value: Decimal, step: Decimal) -> str:
        exp = min(0, step.normalize().as_tuple().exponent)  # type: ignore[operator]
        return format(value.quantize(Decimal(1).scaleb(exp)), "f")

    def quantize_qty(self, symbol: str, qty: float | str | Decimal) -> str:
        step = self.symbol_filters(symbol)["stepSize"]
        q = (Decimal(str(qty)) / step).to_integral_value(rounding=ROUND_FLOOR) * step
        return self._fmt(q, step)

    def quantize_price(self, symbol: str, price: float | str | Decimal) -> str:
        tick = self.symbol_filters(symbol)["tickSize"]
        p = (Decimal(str(price)) / tick).to_integral_value(rounding=ROUND_HALF_UP) * tick
        return self._fmt(p, tick)

    def client_order_id(self, idempotency_key: str, symbol: str, leg: str = "E") -> str:
        digest = hashlib.sha256(f"{idempotency_key}|{symbol.upper()}|{leg}".encode("utf-8")).hexdigest()[:16]
        cid = f"tc_{digest}_{re.sub(r'[^A-Za-z0-9]', '', symbol)[:6]}_{leg}"[:36]
        assert self._CID_RE.match(cid), cid
        return cid

    # ------------------------------- reads --------------------------------- #
    def get_account_balances(self) -> dict[str, Any]:
        acc = self._request("GET", "/api/v3/account", signed=True)
        balances: dict[str, float] = {}
        for b in acc.get("balances", []):
            total = float(b.get("free", 0) or 0) + float(b.get("locked", 0) or 0)
            if total > 0:
                balances[str(b["asset"])] = total
        return {"broker": "BINANCE_TESTNET", "balances": balances, "cash_usd": balances.get("USDT", 0.0)}

    def get_quote(self, symbol: str) -> dict[str, Any]:
        sym = symbol.upper()
        pair = self.resolve_pair(sym)
        if not pair:
            px = _lookup_cached_price(sym)
            return {"symbol": sym, "mid_price": px, "bid": px, "ask": px, "spread_bps": 0.0, "source": "reference_cache"}
        t = self._request("GET", "/api/v3/ticker/bookTicker", {"symbol": pair})
        bid, ask = float(t["bidPrice"]), float(t["askPrice"])
        mid = (bid + ask) / 2.0
        return {
            "symbol": sym,
            "pair": pair,
            "mid_price": mid,
            "bid": bid,
            "ask": ask,
            "spread_bps": round((ask - bid) / mid * 10000.0, 4) if mid else 0.0,
            "source": "BINANCE_TESTNET",
        }

    def _prepare(self, ins: TradeInstruction) -> dict[str, Any]:
        sym = ins.pluang_ticker.upper()
        pair = self.resolve_pair(sym)
        if not pair:
            raise BrokerOrderError(f"Symbol '{sym}' cannot be executed on Binance Testnet (mapped: {list(self.symbol_map)}).")
        f = self.symbol_filters(sym)
        qty_str = self.quantize_qty(sym, ins.units)
        qty = Decimal(qty_str)
        if qty <= 0 or qty < f["minQty"]:
            raise BrokerOrderError(f"{pair}: quantized qty {qty_str} is below minQty {f['minQty']}.")
        price_str: Optional[str] = None
        if ins.order_type == "LIMIT" and ins.limit_price:
            price_str = self.quantize_price(sym, ins.limit_price)
            ref = Decimal(price_str)
        else:
            ref = Decimal(str(self.get_quote(sym)["ask"]))
        if qty * ref < f["minNotional"]:
            raise BrokerOrderError(f"{pair}: notional {qty * ref:.4f} is below minNotional {f['minNotional']}.")
        return {"sym": sym, "pair": pair, "qty": qty_str, "price": price_str, "ref": ref}

    def preview_order(self, instruction: TradeInstruction) -> ExecutionResult:
        prep = self._prepare(instruction)
        mid_px = float(self.get_quote(prep["sym"])["mid_price"])
        if instruction.action == "BUY":
            return calculate_net_execution(
                "BUY", AssetClass.CRYPTO, mid_px, gross_cash=instruction.total_value, broker_profile=self.fee_profile
            )
        return calculate_net_execution(
            "SELL", AssetClass.CRYPTO, mid_px, units=float(prep["qty"]), broker_profile=self.fee_profile
        )

    # ------------------------------- writes -------------------------------- #
    def _attach_oco(self, ins: TradeInstruction, sym: str, pair: str, filled_qty: str, cid: str) -> dict[str, Optional[str]]:
        last = Decimal(str(self.get_quote(sym)["mid_price"]))
        tp = Decimal(self.quantize_price(sym, ins.take_profit_price or 0))
        sl_stop = Decimal(self.quantize_price(sym, ins.stop_loss_price or 0))
        sl_limit = Decimal(self.quantize_price(sym, (ins.stop_loss_price or 0) * 0.995))
        if tp <= last:
            raise BrokerOrderError(f"take-profit {tp} is not above last price {last}.")
        if sl_stop >= last:
            raise BrokerOrderError(f"stop-loss {sl_stop} is not below last price {last}.")
        res = self._request(
            "POST",
            "/api/v3/orderList/oco",
            {
                "symbol": pair,
                "side": "SELL",
                "quantity": filled_qty,
                "listClientOrderId": self.client_order_id(cid, sym, "O"),
                "aboveType": "LIMIT_MAKER",
                "abovePrice": self.quantize_price(sym, tp),
                "belowType": "STOP_LOSS_LIMIT",
                "belowStopPrice": self.quantize_price(sym, sl_stop),
                "belowPrice": self.quantize_price(sym, sl_limit),
                "belowTimeInForce": "GTC",
            },
            signed=True,
        )
        tp_id = sl_id = None
        for rep in res.get("orderReports", []):
            if rep.get("type") == "LIMIT_MAKER":
                tp_id = str(rep.get("orderId"))
            elif rep.get("type") == "STOP_LOSS_LIMIT":
                sl_id = str(rep.get("orderId"))
        orders = res.get("orders", [])
        if tp_id is None and len(orders) >= 1:
            tp_id = str(orders[0].get("orderId"))
        if sl_id is None and len(orders) >= 2:
            sl_id = str(orders[1].get("orderId"))
        return {"list_id": str(res.get("orderListId")), "tp_id": tp_id, "sl_id": sl_id}

    def place_order(self, instruction: TradeInstruction, idempotency_key: str) -> BrokerOrderReceipt:
        if instruction.action not in ("BUY", "SELL"):
            raise BrokerOrderError(f"Cannot place broker order for non-executable action '{instruction.action}'.")
        prep = self._prepare(instruction)
        sym, pair = prep["sym"], prep["pair"]
        cid = self.client_order_id(idempotency_key, sym, "E")
        preview = self.preview_order(instruction)

        params: dict[str, Any] = {
            "symbol": pair,
            "side": instruction.action,
            "quantity": prep["qty"],
            "newClientOrderId": cid,
            "newOrderRespType": "FULL",
        }
        if prep["price"] is not None:
            params.update({"type": "LIMIT", "timeInForce": "GTC", "price": prep["price"]})
        else:
            params["type"] = "MARKET"
        try:
            res = self._request("POST", "/api/v3/order", params, signed=True)
        except BrokerOrderError as exc:
            if exc.code == -2010 and "duplicate" in str(exc).lower():
                res = self._request(
                    "GET", "/api/v3/order", {"symbol": pair, "origClientOrderId": cid}, signed=True
                )
            else:
                raise

        status = str(res.get("status", "NEW"))
        exec_qty = Decimal(str(res.get("executedQty", "0") or "0"))
        quote_qty = Decimal(str(res.get("cummulativeQuoteQty", "0") or "0"))
        avg_px = float(quote_qty / exec_qty) if exec_qty > 0 else float(prep["price"] or prep["ref"])

        meta: dict[str, Any] = {"binance_status": status, "symbol_pair": pair}
        bracket_mode = instruction.bracket_mode
        bracket_status = "NONE"
        tp_id = sl_id = list_id = None
        wants_bracket = (
            instruction.action == "BUY"
            and instruction.stop_loss_price is not None
            and instruction.take_profit_price is not None
        )
        if wants_bracket:
            if status == "FILLED":
                try:
                    filled_qty = self.quantize_qty(sym, exec_qty)
                    oco = self._attach_oco(instruction, sym, pair, filled_qty, idempotency_key)
                    tp_id, sl_id, list_id = oco["tp_id"], oco["sl_id"], oco["list_id"]
                    bracket_mode, bracket_status = "NATIVE_OCO", "ARMED"
                except BrokerOrderError as exc:
                    bracket_mode, bracket_status = "SYNTHETIC_GUARDRAIL", "FALLBACK_SYNTHETIC"
                    meta["oco_fallback_reason"] = str(exc)
            else:
                bracket_mode, bracket_status = "SYNTHETIC_GUARDRAIL", "PENDING_ENTRY_FILL"
                meta["oco_fallback_reason"] = f"Entry order is {status}; OCO exits are armed only after a fill."

        return BrokerOrderReceipt(
            order_id=str(res.get("orderId")),
            idempotency_key=cid,
            broker_mode=self.mode_name,
            symbol=sym,
            side=instruction.action,  # type: ignore[arg-type]
            order_type=instruction.order_type,
            order_class=instruction.order_class,
            bracket_mode=bracket_mode,  # type: ignore[arg-type]
            limit_price=instruction.limit_price,
            stop_loss_price=instruction.stop_loss_price,
            take_profit_price=instruction.take_profit_price,
            child_stop_loss_id=sl_id,
            child_take_profit_id=tp_id,
            bracket_status=bracket_status,  # type: ignore[arg-type]
            execution_venue=self.venue,
            external_order_id=str(res.get("orderId")),
            external_order_list_id=list_id,
            client_order_id=str(res.get("clientOrderId", cid)),
            metadata=meta,
            requested_units=instruction.units,
            filled_units=float(exec_qty),
            mid_price_usd=preview.mid_price,
            fill_price_usd=round(avg_px, 6),
            gross_usd=round(float(quote_qty) if quote_qty > 0 else preview.gross_value, 4),
            net_usd=round(preview.net_value, 4),
            fee_usd=round(preview.fee_usd, 4),
            tax_ppn_usd=round(preview.tax_ppn_usd, 4),
            tax_pph_usd=round(preview.tax_pph_usd, 4),
            exchange_fee_usd=round(preview.exchange_fee_usd, 4),
            spread_cost_usd=round(preview.spread_cost_usd, 4),
            status="FILLED" if status == "FILLED" else "OPEN",
            executed_at=utc_now_iso(),
        )

    def get_order_status(self, order_id: str, symbol: Optional[str] = None) -> Optional[BrokerOrderReceipt]:
        pairs = [self.resolve_pair(symbol)] if symbol else sorted(set(self.symbol_map.values()))
        for pair in pairs:
            try:
                d = self._request("GET", "/api/v3/order", {"symbol": pair, "orderId": order_id}, signed=True)
            except BrokerOrderError as exc:
                if exc.code == -2013:  # order does not exist on this pair
                    continue
                raise
            qty = float(d.get("executedQty", 0) or 0)
            cq = float(d.get("cummulativeQuoteQty", 0) or 0)
            px = cq / qty if qty else float(d.get("price", 0) or 0)
            return BrokerOrderReceipt(
                order_id=str(d.get("orderId")),
                idempotency_key=str(d.get("clientOrderId", "")),
                broker_mode=self.mode_name,
                symbol=pair.replace("USDT", ""),
                side=str(d.get("side", "BUY")).upper(),  # type: ignore[arg-type]
                requested_units=float(d.get("origQty", 0) or 0),
                filled_units=qty,
                mid_price_usd=px,
                fill_price_usd=px,
                gross_usd=cq,
                net_usd=cq,
                fee_usd=0.0,
                execution_venue=self.venue,
                external_order_id=str(d.get("orderId")),
                client_order_id=str(d.get("clientOrderId", "")),
                status="FILLED" if d.get("status") == "FILLED" else "OPEN",
                executed_at=utc_now_iso(),
            )
        return None


class LiveQuotedPaperAdapter(MockBrokerAdapter):
    """
    Paper-fills global ETFs at live yfinance quotes (cache fallback flagged ``stale``) when
    ``OFFLINE_MODE=false``; static fixture quotes otherwise. Shares order/idempotency state and
    the drift-simulator toggle with the ``MockBrokerAdapter`` singleton so the UI keeps working.
    """

    mode_name = "LIVE_QUOTED_ETF_PAPER"
    venue_label = "LIVE_QUOTED_ETF_PAPER"

    def __init__(self, *args: Any, drift_source: Optional[MockBrokerAdapter] = None, **kwargs: Any):
        super().__init__(*args, **kwargs)
        self._drift_source = drift_source
        if drift_source is not None:
            self._orders_by_id = drift_source._orders_by_id
            self._orders_by_idempotency = drift_source._orders_by_idempotency
            self._lock = drift_source._lock
        self._last_stale = False

    def _sync_drift(self) -> None:
        if self._drift_source is not None:
            self._simulated_drift_enabled = self._drift_source._simulated_drift_enabled
            self._simulated_drift_pct = self._drift_source._simulated_drift_pct

    def _base_price(self, sym: str) -> float:
        self._last_stale = False
        if get_runtime_settings().offline_mode or sym in ("IDR=X", "USDIDR"):
            return super()._base_price(sym)
        info = ASSET_REGISTRY.get(sym)
        yf_sym = info["yf_symbol"] if info else sym
        try:
            provider = YFinancePriceProvider(cache_path=self.price_cache_path, offline=False)
            px, src = provider([yf_sym])[yf_sym]
            self._last_stale = src != "live"
            return float(px)
        except Exception as exc:
            log.warning("Live quote failed for %s (%s); using cached price.", sym, exc)
            self._last_stale = True
            return super()._base_price(sym)

    def get_quote(self, symbol: str) -> dict[str, Any]:
        self._sync_drift()
        q = super().get_quote(symbol)
        q["stale"] = self._last_stale
        q["source"] = "live_yfinance" if not self._last_stale and not get_runtime_settings().offline_mode else q["source"]
        return q

    def get_drift_state(self) -> dict[str, Any]:
        self._sync_drift()
        return super().get_drift_state()


class HybridBrokerAdapter:
    """Routes BINANCE_SYMBOL_MAP assets (BTC/ETH) to Binance Spot Testnet and all ETFs to the paper engine."""

    mode_name = "HYBRID_BINANCE_TESTNET"

    def __init__(
        self,
        binance_adapter: Optional[BinanceTestnetAdapter],
        etf_paper_adapter: LiveQuotedPaperAdapter,
        degraded_reason: Optional[str] = None,
    ):
        self.binance_adapter = binance_adapter
        self.etf_paper_adapter = etf_paper_adapter
        self.degraded_reason = degraded_reason
        self._crypto_symbols = set((binance_adapter.symbol_map if binance_adapter else get_binance_symbol_map()))

    def _is_crypto(self, symbol: str) -> bool:
        return symbol.upper() in self._crypto_symbols

    def _route(self, symbol: str) -> Any:
        if self._is_crypto(symbol) and self.binance_adapter is not None and self.degraded_reason is None:
            return self.binance_adapter
        return self.etf_paper_adapter

    def get_account_balances(self) -> dict[str, Any]:
        out: dict[str, Any] = {"broker": self.mode_name, "etf_paper": self.etf_paper_adapter.get_account_balances()}
        if self.binance_adapter is not None and self.degraded_reason is None:
            try:
                out["binance_testnet"] = self.binance_adapter.get_account_balances()
            except Exception as exc:
                out["binance_testnet"] = {"error": str(exc)}
        else:
            out["binance_testnet"] = {"degraded": self.degraded_reason}
        return out

    def get_quote(self, symbol: str) -> dict[str, Any]:
        return self._route(symbol).get_quote(symbol)

    def preview_order(self, instruction: TradeInstruction) -> ExecutionResult:
        return self._route(instruction.pluang_ticker).preview_order(instruction)

    def place_order(self, instruction: TradeInstruction, idempotency_key: str) -> BrokerOrderReceipt:
        adapter = self._route(instruction.pluang_ticker)
        receipt = adapter.place_order(instruction, idempotency_key)
        if adapter is self.etf_paper_adapter and self._is_crypto(instruction.pluang_ticker):
            receipt = receipt.model_copy(update={"execution_venue": "MOCK_SIMULATOR_FALLBACK"})
        return receipt.model_copy(update={"broker_mode": self.mode_name})

    def get_order_status(self, order_id: str, symbol: Optional[str] = None) -> Optional[BrokerOrderReceipt]:
        if str(order_id).startswith("mock_") or self.binance_adapter is None or self.degraded_reason:
            return self.etf_paper_adapter.get_order_status(order_id)
        return self.binance_adapter.get_order_status(order_id, symbol)


def broker_label_for_mode(mode: ExecutionMode, degraded: Optional[str] = None) -> str:
    if mode is ExecutionMode.HYBRID_BINANCE_TESTNET:
        base = "HYBRID: BINANCE TESTNET + LIVE ETF PAPER"
        return f"{base} (DEGRADED: MOCK CRYPTO)" if degraded else base
    if mode is ExecutionMode.BINANCE_TESTNET:
        return "BINANCE SPOT TESTNET"
    return mode.value


def binance_degraded_reason() -> Optional[str]:
    if get_runtime_settings().offline_mode:
        return "OFFLINE_MODE=true blocks Binance Testnet calls"
    if not binance_testnet_configured():
        return "BINANCE_TESTNET_API_KEY / BINANCE_TESTNET_API_SECRET missing"
    return None


def build_broker_adapter(
    storage: Optional[Any] = None,
    mock_singleton: Optional[MockBrokerAdapter] = None,
) -> BrokerAdapter:
    cfg = get_runtime_settings()
    if cfg.execution_mode is ExecutionMode.MOCK:
        return mock_singleton or MockBrokerAdapter(storage=storage, fee_profile=cfg.broker_fee_profile)
    if cfg.execution_mode is ExecutionMode.MANUAL_TICKET:
        return ManualTicketAdapter(
            price_cache_path=mock_singleton.price_cache_path if mock_singleton else PRICE_CACHE_PATH,
            storage=storage,
            drift_source=mock_singleton,
        )
    if cfg.execution_mode is ExecutionMode.ALPACA_PAPER:
        return AlpacaPaperAdapter()
    if cfg.execution_mode is ExecutionMode.INDODAX_LIVE:
        return IndodaxAdapter()
    if cfg.execution_mode is ExecutionMode.BINANCE_TESTNET:
        reason = binance_degraded_reason()
        if reason:
            log.warning("BINANCE_TESTNET requested but %s; falling back to MOCK.", reason)
            return mock_singleton or MockBrokerAdapter(storage=storage, fee_profile=cfg.broker_fee_profile)
        return BinanceTestnetAdapter()
    if cfg.execution_mode is ExecutionMode.HYBRID_BINANCE_TESTNET:
        etf = LiveQuotedPaperAdapter(
            storage=storage,
            price_cache_path=mock_singleton.price_cache_path if mock_singleton else PRICE_CACHE_PATH,
            fee_profile=cfg.broker_fee_profile,
            drift_source=mock_singleton,
        )
        reason = binance_degraded_reason()
        if reason:
            log.warning("HYBRID_BINANCE_TESTNET degraded (%s); crypto legs use the mock simulator.", reason)
        return HybridBrokerAdapter(BinanceTestnetAdapter() if not reason else None, etf, degraded_reason=reason)
    return mock_singleton or MockBrokerAdapter(storage=storage)
