"""
State Manager & Portfolio Tracking (Refactored from Profit Booster v1.0).

Key Upgrades & Bug Fixes
------------------------
1. Fixes the v1.0 ``--offline`` network leak: ``offline`` flag now defaults to
   ``get_runtime_settings().offline_mode`` (True) and propagates directly into
   ``YFinancePriceProvider`` so zero network calls occur when offline.
2. Replaces personal ``portfolio.json`` root usage with synthetic fixtures from
   ``fixtures/scenarios.json`` and ``fixtures/prices_snapshot.json``.
3. Supports optional ``StorageAdapter`` injection for clean persistence swapping
   between local thread-safe JSON and Google Cloud Firestore.
"""
from __future__ import annotations

import json
import logging
import os
import shutil
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Iterable, Optional

from app.config import (
    ASSET_REGISTRY,
    CACHE_DIR,
    DEFAULT_FALLBACK_USDIDR,
    FX_SYMBOL_USDIDR,
    PORTFOLIO_PATH,
    PRICE_CACHE_PATH,
    PRICES_FIXTURE_PATH,
    SCENARIOS_FIXTURE_PATH,
    USER_ASSETS_PATH,
    AssetClass,
    get_runtime_settings,
)
from app.models import (
    Holding,
    Portfolio,
    PositionValuation,
    TradeInstruction,
    TradeRecord,
    Valuation,
    utc_now_iso,
)
from app.pluang_catalog import (
    DEFAULT_GOLD_USD_PER_GRAM,
    TROY_OZ_TO_GRAMS,
    get_catalog_asset,
    resolve_yf_symbol,
)

log = logging.getLogger(__name__)

EPS = 1e-9

# PriceQuote: (price, source) where source in {"live", "cache", "mock"}
PriceQuote = tuple[float, str]
PriceProvider = Callable[[list[str]], dict[str, PriceQuote]]


def _load_json(path: Path, default: Any) -> Any:
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return default


def _atomic_write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2, ensure_ascii=False)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)


def load_default_synthetic_portfolio() -> dict[str, Any]:
    """Load Preset 1 synthetic UMKM portfolio from fixtures/scenarios.json."""
    raw = _load_json(SCENARIOS_FIXTURE_PATH, {})
    scenarios = raw.get("scenarios", [])
    if scenarios:
        return dict(scenarios[0]["portfolio"])
    return {
        "cash_usd": 400.0,
        "cash_idr": 0.0,
        "holdings": {
            "QQQ": {"units": 1.8, "avg_cost": 495.0},
            "BTC": {"units": 0.012, "avg_cost": 74000.0},
            "SGOV": {"units": 3.0, "avg_cost": 100.2},
            "GLD": {"units": 0.8, "avg_cost": 355.0},
        },
        "trade_history": [],
    }


class YFinancePriceProvider:
    """
    Fetches market prices from yfinance ONLY when ``offline=False``;
    otherwise reads strictly from local runtime cache + ``fixtures/prices_snapshot.json``
    with zero outbound HTTP calls.
    """

    def __init__(
        self,
        cache_path: Path = PRICE_CACHE_PATH,
        fixture_path: Path = PRICES_FIXTURE_PATH,
        offline: Optional[bool] = None,
    ):
        self.cache_path = Path(cache_path)
        self.fixture_path = Path(fixture_path)
        self.offline = get_runtime_settings().offline_mode if offline is None else bool(offline)

    def __call__(self, symbols: list[str]) -> dict[str, PriceQuote]:
        symbols = sorted(set(symbols))
        fixture_cache: dict = _load_json(self.fixture_path, {})
        runtime_cache: dict = _load_json(self.cache_path, {})
        merged_cache = {**fixture_cache, **runtime_cache}
        result: dict[str, PriceQuote] = {}

        live: dict[str, float] = {}
        if not self.offline and symbols:
            try:
                live = self._fetch_live(symbols)
            except Exception as exc:
                log.warning("yfinance price fetch failed: %s", exc)

        now = utc_now_iso()
        for sym in symbols:
            if sym in live:
                result[sym] = (live[sym], "live")
                runtime_cache[sym] = {"price": live[sym], "fetched_at": now}
            elif sym in runtime_cache and isinstance(runtime_cache[sym], dict) and runtime_cache[sym].get("price"):
                src = "mock" if runtime_cache[sym].get("source") == "mock" else "cache"
                result[sym] = (float(runtime_cache[sym]["price"]), src)
            elif sym in merged_cache:
                entry = merged_cache[sym]
                px = entry.get("price") if isinstance(entry, dict) else entry
                if px:
                    result[sym] = (float(px), "mock" if self.offline else "cache")

        if live:
            try:
                _atomic_write_json(self.cache_path, runtime_cache)
            except OSError as exc:
                log.warning("Could not write price cache: %s", exc)
        return result

    @staticmethod
    def _fetch_live(symbols: list[str]) -> dict[str, float]:
        import pandas as pd
        import yfinance as yf

        # Local virtual symbols RDPU / SBN have fixed $1.00 unit NAV parity
        yf_symbols = [s for s in symbols if s not in ("RDPU", "RDPT", "SBN")]
        out: dict[str, float] = {}
        for local_nav in ("RDPU", "RDPT", "SBN"):
            if local_nav in symbols:
                out[local_nav] = 1.0

        if not yf_symbols:
            return out

        df = yf.download(
            yf_symbols, period="7d", interval="1d", progress=False, auto_adjust=False, threads=True
        )
        if df is None or df.empty:
            return out
        close = df["Close"]
        if isinstance(close, pd.Series):
            close = close.to_frame(name=yf_symbols[0])
        for sym in yf_symbols:
            if sym in close.columns:
                series = close[sym].dropna()
                if not series.empty and float(series.iloc[-1]) > 0:
                    out[sym] = float(series.iloc[-1])
        return out


class PortfolioManager:
    def __init__(
        self,
        path: Path = PORTFOLIO_PATH,
        price_provider: Optional[PriceProvider] = None,
        user_assets_path: Path = USER_ASSETS_PATH,
        offline: Optional[bool] = None,
        storage: Optional[Any] = None,
    ):
        self.path = Path(path)
        self.user_assets_path = Path(user_assets_path)
        self.offline = get_runtime_settings().offline_mode if offline is None else bool(offline)
        self.storage = storage
        self.price_provider: PriceProvider = price_provider or YFinancePriceProvider(offline=self.offline)
        self.portfolio: Portfolio = self.load()

    # ----------------------------- persistence ----------------------------- #
    def load(self) -> Portfolio:
        if self.storage is not None:
            self.portfolio = self.storage.load_portfolio()
            return self.portfolio
        if not self.path.exists():
            log.info("Runtime portfolio not found — seeding synthetic UMKM fixture at %s", self.path)
            portfolio = Portfolio.model_validate(load_default_synthetic_portfolio())
            self._write(portfolio)
            return portfolio
        with open(self.path, "r", encoding="utf-8") as fh:
            raw = json.load(fh)
        return Portfolio.model_validate(raw)

    def save(self) -> None:
        if self.storage is not None:
            self.storage.save_portfolio(self.portfolio)
            return
        if self.path.exists():
            shutil.copy2(self.path, self.path.with_suffix(self.path.suffix + ".bak"))
        self._write(self.portfolio)

    def _write(self, portfolio: Portfolio) -> None:
        _atomic_write_json(self.path, portfolio.model_dump(mode="json", exclude_none=True))

    # ----------------------------- asset registry -------------------------- #
    @property
    def registry(self) -> dict[str, dict[str, str]]:
        merged = dict(ASSET_REGISTRY)
        merged.update(_load_json(self.user_assets_path, {}))
        return merged

    def asset_info(self, ticker: str) -> Optional[dict[str, Any]]:
        tk = ticker.upper()
        info = self.registry.get(tk)
        if info:
            return info
        cat = get_catalog_asset(tk)
        if cat is not None:
            return {
                "yf_symbol": resolve_yf_symbol(cat.symbol, cat.asset_class),
                "asset_class": cat.asset_class,
                "native_currency": cat.native_currency,
                "supports_bracket": cat.supports_bracket,
                "mock_price_usd": cat.fallback_price_usd,
            }
        h = self.portfolio.holdings.get(tk)
        if h is not None and h.asset_class is not None:
            ac_val = h.asset_class.value
            return {
                "yf_symbol": resolve_yf_symbol(tk, ac_val),
                "asset_class": ac_val,
                "native_currency": "IDR" if ac_val in ("IDX_EQUITY", "DIGITAL_GOLD", "MUTUAL_FUND") else "USD",
                "supports_bracket": False,
                "mock_price_usd": h.avg_cost if h.avg_cost > 0 else None,
            }
        return None

    def asset_class_of(self, ticker: str) -> Optional[AssetClass]:
        info = self.asset_info(ticker)
        return AssetClass(info["asset_class"]) if info else None

    def register_asset(self, ticker: str, yf_symbol: str, asset_class: AssetClass | str) -> None:
        user_assets = _load_json(self.user_assets_path, {})
        user_assets[ticker.upper()] = {
            "yf_symbol": yf_symbol,
            "asset_class": AssetClass(asset_class).value,
        }
        _atomic_write_json(self.user_assets_path, user_assets)

    # ----------------------------- cash flows ------------------------------ #
    def record_cash_flow(self, amount: float, currency: str, kind: str) -> None:
        currency, kind = currency.upper(), kind.upper()
        if amount <= 0:
            raise ValueError("Amount must be positive")
        if currency not in ("USD", "IDR"):
            raise ValueError("Currency must be USD or IDR")
        if kind not in ("DEPOSIT", "WITHDRAWAL"):
            raise ValueError("Kind must be DEPOSIT or WITHDRAWAL")
        attr = "cash_usd" if currency == "USD" else "cash_idr"
        balance = getattr(self.portfolio, attr)
        if kind == "WITHDRAWAL" and amount > balance + EPS:
            raise ValueError(f"Insufficient {currency} cash: balance {balance:,.2f}, requested {amount:,.2f}")
        new_balance = balance + amount if kind == "DEPOSIT" else max(0.0, balance - amount)
        setattr(self.portfolio, attr, new_balance)
        self.portfolio.trade_history.append(
            TradeRecord(type=kind, gross_value=amount, net_value=amount, currency=currency)  # type: ignore[arg-type]
        )
        self.save()

    # ----------------------------- holdings -------------------------------- #
    def adjust_holding(self, ticker: str, units: float, avg_cost: float, note: str = "manual adjustment") -> None:
        ticker = ticker.upper()
        if units < 0 or avg_cost < 0:
            raise ValueError("units and avg_cost must be >= 0")
        if units <= EPS:
            self.portfolio.holdings.pop(ticker, None)
        else:
            self.portfolio.holdings[ticker] = Holding(units=units, avg_cost=avg_cost)
        self.portfolio.trade_history.append(
            TradeRecord(type="ADJUST", ticker=ticker, units=units, price=avg_cost, note=note)
        )
        self.save()

    # ----------------------------- pricing --------------------------------- #
    def fetch_prices(self, tickers: Iterable[str]) -> tuple[dict[str, PriceQuote], Optional[PriceQuote]]:
        """Return ({ticker: (price_in_usd, source)}, usdidr_quote) with automatic IDX & Gold normalization."""
        ticker_meta: dict[str, tuple[str, str]] = {}
        for t in tickers:
            tk = t.upper()
            info = self.asset_info(tk)
            if info:
                ac = str(info.get("asset_class", AssetClass.US_EQUITY.value)).upper()
                yf_sym = str(info.get("yf_symbol") or resolve_yf_symbol(tk, ac))
                ticker_meta[tk] = (yf_sym, ac)

        symbols = list({v[0] for v in ticker_meta.values()}) + [FX_SYMBOL_USDIDR]
        quotes = self.price_provider(symbols)
        fx_quote = quotes.get(FX_SYMBOL_USDIDR)
        fx_rate = fx_quote[0] if (fx_quote and fx_quote[0] > 0) else DEFAULT_FALLBACK_USDIDR

        prices: dict[str, PriceQuote] = {}
        for tk, (yf_sym, ac) in ticker_meta.items():
            q = quotes.get(yf_sym)
            if q is not None:
                raw_px, src = q
                if ac == AssetClass.IDX_EQUITY.value or yf_sym.endswith(".JK"):
                    prices[tk] = (round(raw_px / fx_rate, 6), src)
                elif ac == AssetClass.DIGITAL_GOLD.value or yf_sym == "GC=F":
                    prices[tk] = (round(raw_px / TROY_OZ_TO_GRAMS, 4), src)
                else:
                    prices[tk] = (raw_px, src)
            elif ac == AssetClass.DIGITAL_GOLD.value:
                prices[tk] = (DEFAULT_GOLD_USD_PER_GRAM, "mock")
        return prices, fx_quote

    # ----------------------------- valuation ------------------------------- #
    def valuate(
        self,
        prices: Optional[dict[str, PriceQuote]] = None,
        fx: Optional[PriceQuote] = None,
    ) -> Valuation:
        p = self.portfolio
        if prices is None:
            prices, fx = self.fetch_prices(p.holdings.keys())
        warnings: list[str] = []
        positions: list[PositionValuation] = []

        usdidr = fx[0] if fx else DEFAULT_FALLBACK_USDIDR
        usdidr_source = fx[1] if fx else "fallback"
        if fx and fx[1] == "cache":
            warnings.append("USD/IDR: using STALE cached FX rate")
        elif not fx:
            warnings.append(f"USD/IDR unavailable — applied fallback rate Rp {usdidr:,.0f}")

        for ticker, h in sorted(p.holdings.items()):
            cost_basis = h.units * h.avg_cost
            quote = prices.get(ticker.upper())
            if quote:
                price, source = quote
                stale = source == "cache"
                if stale:
                    warnings.append(f"{ticker}: using STALE cached price")
            else:
                price, source, stale = h.avg_cost, "cost", True
                warnings.append(f"{ticker}: no market price available - valued at cost (excluded from trading)")
            mv = h.units * price
            pnl = mv - cost_basis
            positions.append(
                PositionValuation(
                    ticker=ticker,
                    asset_class=self.asset_class_of(ticker),
                    units=h.units,
                    avg_cost=h.avg_cost,
                    price=price,
                    price_source=source,  # type: ignore[arg-type]
                    stale=stale,
                    market_value=mv,
                    market_value_idr=round(mv * usdidr, 2),
                    cost_basis=cost_basis,
                    unrealized_pnl=pnl,
                    unrealized_pnl_pct=(pnl / cost_basis * 100.0) if cost_basis > 0 else 0.0,
                )
            )

        cash_idr_usd = (p.cash_idr / usdidr) if (usdidr and p.cash_idr > 0) else 0.0
        holdings_value = sum(pos.market_value for pos in positions)
        total_value = p.cash_usd + cash_idr_usd + holdings_value
        investable = p.cash_usd + holdings_value
        for pos in positions:
            pos.weight_pct = (pos.market_value / total_value * 100.0) if total_value > 0 else 0.0

        total_cost = sum(pos.cost_basis for pos in positions)
        total_pnl = sum(pos.unrealized_pnl for pos in positions)
        realized = sum((t.realized_pnl or 0.0) for t in p.trade_history if t.type == "SELL")

        return Valuation(
            positions=positions,
            cash_usd=p.cash_usd,
            cash_idr=p.cash_idr,
            usdidr=usdidr,
            usdidr_source=usdidr_source,
            cash_idr_in_usd=cash_idr_usd,
            holdings_value=holdings_value,
            holdings_value_idr=round(holdings_value * usdidr, 2),
            total_value=total_value,
            total_value_idr=round(total_value * usdidr, 2),
            investable_value=investable,
            cash_drag_pct=((p.cash_usd + cash_idr_usd) / total_value * 100.0) if total_value > 0 else 0.0,
            total_cost_basis=total_cost,
            total_unrealized_pnl=total_pnl,
            total_unrealized_pnl_pct=(total_pnl / total_cost * 100.0) if total_cost > 0 else 0.0,
            realized_pnl_total=realized,
            warnings=warnings,
        )

    # ----------------------------- executions ------------------------------ #
    def apply_executions(
        self,
        instructions: list[TradeInstruction],
        *,
        proposal_id: Optional[str] = None,
        extra_usd_from_idr: float = 0.0,
        recall_usd_to_idr: float = 0.0,
    ) -> list[TradeRecord]:
        """
        Apply confirmed BUY/SELL instructions (sells first), optionally crediting
        excess IDR converted into USD or sweeping recalled USD back to UMKM IDR runway.
        """
        p = self.portfolio
        records: list[TradeRecord] = []
        if extra_usd_from_idr > EPS:
            p.cash_usd += extra_usd_from_idr
            p.trade_history.append(
                TradeRecord(
                    type="SURPLUS_DEPLOY",
                    gross_value=extra_usd_from_idr,
                    net_value=extra_usd_from_idr,
                    currency="USD",
                    proposal_id=proposal_id,
                    note="Converted excess IDR above Bucket 1 into treasury USD pool",
                )
            )

        ordered = [i for i in instructions if i.action == "SELL"] + [i for i in instructions if i.action == "BUY"]

        for ins in ordered:
            ticker = ins.pluang_ticker.upper()
            if ins.action == "SELL":
                h = p.holdings.get(ticker)
                if h is None:
                    raise ValueError(f"Cannot SELL {ticker}: not held")
                units = min(ins.units, h.units)
                realized = ins.net_value - units * h.avg_cost
                remaining = h.units - units
                if remaining <= EPS:
                    p.holdings.pop(ticker)
                else:
                    h.units = remaining
                p.cash_usd += ins.net_value
                rec = TradeRecord(
                    type="SELL",
                    ticker=ticker,
                    units=units,
                    price=ins.exec_price,
                    gross_value=ins.total_value,
                    fee=ins.est_fee,
                    net_value=ins.net_value,
                    realized_pnl=realized,
                    proposal_id=proposal_id,
                    note=ins.note or "HITL approved SELL",
                )
            else:
                spend = ins.total_value
                if spend > p.cash_usd + 1e-4:
                    raise ValueError(f"Cannot BUY {ticker}: needs ${spend:,.2f}, cash ${p.cash_usd:,.2f}")
                p.cash_usd = max(0.0, p.cash_usd - spend)
                h = p.holdings.get(ticker)
                if h is None:
                    p.holdings[ticker] = Holding(units=ins.units, avg_cost=spend / ins.units if ins.units else 0.0)
                else:
                    new_units = h.units + ins.units
                    h.avg_cost = (h.units * h.avg_cost + spend) / new_units
                    h.units = new_units
                rec = TradeRecord(
                    type="BUY",
                    ticker=ticker,
                    units=ins.units,
                    price=ins.exec_price,
                    gross_value=spend,
                    fee=ins.est_fee,
                    net_value=ins.net_value,
                    proposal_id=proposal_id,
                    note=ins.note or "HITL approved BUY",
                )
            p.trade_history.append(rec)
            records.append(rec)

        if recall_usd_to_idr > EPS:
            swept = min(p.cash_usd, recall_usd_to_idr)
            p.cash_usd = max(0.0, p.cash_usd - swept)
            p.trade_history.append(
                TradeRecord(
                    type="RECALL_SWEEP",
                    gross_value=swept,
                    net_value=swept,
                    currency="USD",
                    proposal_id=proposal_id,
                    note="Swept recalled USD proceeds back to Bucket 1 IDR Operational Runway",
                )
            )

        if records or extra_usd_from_idr > EPS or recall_usd_to_idr > EPS:
            self.save()
        return records


def ensure_cache_dir() -> None:
    CACHE_DIR.mkdir(parents=True, exist_ok=True)


def timestamp_str() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M")
