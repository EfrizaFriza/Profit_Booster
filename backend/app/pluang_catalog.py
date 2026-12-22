"""
Searchable Pluang Spot Asset Catalog & Dynamic Ticker Resolver.

Covers curated popular Pluang spot instruments across US ETFs/Stocks, IDX Stocks,
Crypto, Digital Gold, and Mutual Funds, plus a custom-ticker escape hatch that
strictly rejects leveraged Futures/Options to preserve the 1:1 cash invariant.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Literal, Optional

from pydantic import BaseModel, Field

from app.config import RUNTIME_DATA_DIR

PLUANG_CATALOG_PATH = RUNTIME_DATA_DIR / "pluang_catalog.json"

TROY_OZ_TO_GRAMS = 31.1034768
DEFAULT_GOLD_USD_PER_GRAM = 90.0

ALLOWED_SPOT_ASSET_CLASSES = frozenset(
    {"US_EQUITY", "IDX_EQUITY", "CRYPTO", "DIGITAL_GOLD", "MUTUAL_FUND"}
)
_BLOCKED_DERIVATIVE_RE = re.compile(
    r"(PERP|FUTURE|FUTURES|OPTION|CALL|PUT|UPUSDT|DOWNUSDT|BULL|BEAR|[235]X$|10X$)",
    re.IGNORECASE,
)


class CatalogAsset(BaseModel):
    symbol: str
    name: str
    asset_class: str  # US_EQUITY | IDX_EQUITY | CRYPTO | DIGITAL_GOLD | MUTUAL_FUND
    native_currency: Literal["IDR", "USD"] = "USD"
    macro_bucket: str = "GROWTH"
    supports_bracket: bool = True
    default_atr_pct: float = Field(default=0.015, ge=0.0, le=0.5)
    fallback_price_usd: Optional[float] = None


_FALLBACK_ASSETS: list[dict[str, Any]] = [
    # Core 9 Treasury Hedge Universe
    {"symbol": "SGOV", "name": "iShares 0-3 Month US Treasury Bond ETF", "asset_class": "US_EQUITY", "native_currency": "USD", "macro_bucket": "CASH_SWEEP", "supports_bracket": False, "default_atr_pct": 0.0015, "fallback_price_usd": 100.35},
    {"symbol": "STIP", "name": "iShares 0-5 Year TIPS Bond ETF", "asset_class": "US_EQUITY", "native_currency": "USD", "macro_bucket": "INFLATION_HEDGE", "supports_bracket": False, "default_atr_pct": 0.005, "fallback_price_usd": 100.80},
    {"symbol": "GLD", "name": "SPDR Gold Shares ETF", "asset_class": "US_EQUITY", "native_currency": "USD", "macro_bucket": "SAFE_HAVEN", "supports_bracket": True, "default_atr_pct": 0.014, "fallback_price_usd": 336.50},
    {"symbol": "UUP", "name": "Invesco DB US Dollar Index Bullish Fund", "asset_class": "US_EQUITY", "native_currency": "USD", "macro_bucket": "FX_HEDGE", "supports_bracket": True, "default_atr_pct": 0.008, "fallback_price_usd": 29.40},
    {"symbol": "FXY", "name": "Invesco CurrencyShares Japanese Yen Trust", "asset_class": "US_EQUITY", "native_currency": "USD", "macro_bucket": "FX_HEDGE", "supports_bracket": True, "default_atr_pct": 0.011, "fallback_price_usd": 58.20},
    {"symbol": "FXF", "name": "Invesco CurrencyShares Swiss Franc Trust", "asset_class": "US_EQUITY", "native_currency": "USD", "macro_bucket": "FX_HEDGE", "supports_bracket": True, "default_atr_pct": 0.007, "fallback_price_usd": 101.12},
    {"symbol": "IGOV", "name": "iShares International Treasury Bond ETF", "asset_class": "US_EQUITY", "native_currency": "USD", "macro_bucket": "EX_US_BONDS", "supports_bracket": True, "default_atr_pct": 0.011, "fallback_price_usd": 39.28},
    {"symbol": "QQQ", "name": "Invesco QQQ Trust (Nasdaq-100 ETF)", "asset_class": "US_EQUITY", "native_currency": "USD", "macro_bucket": "GROWTH", "supports_bracket": True, "default_atr_pct": 0.016, "fallback_price_usd": 525.00},
    {"symbol": "BTC", "name": "Bitcoin (Pluang Spot Crypto)", "asset_class": "CRYPTO", "native_currency": "USD", "macro_bucket": "CRYPTO", "supports_bracket": False, "default_atr_pct": 0.032, "fallback_price_usd": 84200.00},
    # Popular Pluang US ETFs & Stocks
    {"symbol": "SPY", "name": "SPDR S&P 500 ETF Trust", "asset_class": "US_EQUITY", "native_currency": "USD", "macro_bucket": "GROWTH", "supports_bracket": True, "default_atr_pct": 0.013, "fallback_price_usd": 595.00},
    {"symbol": "VOO", "name": "Vanguard S&P 500 ETF", "asset_class": "US_EQUITY", "native_currency": "USD", "macro_bucket": "GROWTH", "supports_bracket": True, "default_atr_pct": 0.013, "fallback_price_usd": 548.00},
    {"symbol": "VTI", "name": "Vanguard Total Stock Market ETF", "asset_class": "US_EQUITY", "native_currency": "USD", "macro_bucket": "GROWTH", "supports_bracket": True, "default_atr_pct": 0.013, "fallback_price_usd": 295.00},
    {"symbol": "SHY", "name": "iShares 1-3 Year Treasury Bond ETF", "asset_class": "US_EQUITY", "native_currency": "USD", "macro_bucket": "CASH_SWEEP", "supports_bracket": False, "default_atr_pct": 0.003, "fallback_price_usd": 82.40},
    {"symbol": "TLT", "name": "iShares 20+ Year Treasury Bond ETF", "asset_class": "US_EQUITY", "native_currency": "USD", "macro_bucket": "EX_US_BONDS", "supports_bracket": True, "default_atr_pct": 0.014, "fallback_price_usd": 92.00},
    {"symbol": "NVDA", "name": "NVIDIA Corporation", "asset_class": "US_EQUITY", "native_currency": "USD", "macro_bucket": "GROWTH", "supports_bracket": True, "default_atr_pct": 0.035, "fallback_price_usd": 140.00},
    {"symbol": "AAPL", "name": "Apple Inc.", "asset_class": "US_EQUITY", "native_currency": "USD", "macro_bucket": "GROWTH", "supports_bracket": True, "default_atr_pct": 0.018, "fallback_price_usd": 230.00},
    {"symbol": "MSFT", "name": "Microsoft Corporation", "asset_class": "US_EQUITY", "native_currency": "USD", "macro_bucket": "GROWTH", "supports_bracket": True, "default_atr_pct": 0.017, "fallback_price_usd": 425.00},
    {"symbol": "GOOGL", "name": "Alphabet Inc. Class A", "asset_class": "US_EQUITY", "native_currency": "USD", "macro_bucket": "GROWTH", "supports_bracket": True, "default_atr_pct": 0.020, "fallback_price_usd": 185.00},
    {"symbol": "AMZN", "name": "Amazon.com Inc.", "asset_class": "US_EQUITY", "native_currency": "USD", "macro_bucket": "GROWTH", "supports_bracket": True, "default_atr_pct": 0.022, "fallback_price_usd": 215.00},
    {"symbol": "META", "name": "Meta Platforms Inc.", "asset_class": "US_EQUITY", "native_currency": "USD", "macro_bucket": "GROWTH", "supports_bracket": True, "default_atr_pct": 0.024, "fallback_price_usd": 610.00},
    {"symbol": "TSLA", "name": "Tesla Inc.", "asset_class": "US_EQUITY", "native_currency": "USD", "macro_bucket": "GROWTH", "supports_bracket": True, "default_atr_pct": 0.042, "fallback_price_usd": 360.00},
    {"symbol": "KO", "name": "The Coca-Cola Company", "asset_class": "US_EQUITY", "native_currency": "USD", "macro_bucket": "GROWTH", "supports_bracket": True, "default_atr_pct": 0.011, "fallback_price_usd": 64.00},
    # Popular Pluang Crypto & Stablecoins (Spot Only)
    {"symbol": "ETH", "name": "Ethereum (Pluang Spot Crypto)", "asset_class": "CRYPTO", "native_currency": "USD", "macro_bucket": "CRYPTO", "supports_bracket": False, "default_atr_pct": 0.042, "fallback_price_usd": 3180.00},
    {"symbol": "SOL", "name": "Solana (Pluang Spot Crypto)", "asset_class": "CRYPTO", "native_currency": "USD", "macro_bucket": "CRYPTO", "supports_bracket": False, "default_atr_pct": 0.055, "fallback_price_usd": 185.00},
    {"symbol": "BNB", "name": "BNB (Pluang Spot Crypto)", "asset_class": "CRYPTO", "native_currency": "USD", "macro_bucket": "CRYPTO", "supports_bracket": False, "default_atr_pct": 0.035, "fallback_price_usd": 650.00},
    {"symbol": "XRP", "name": "XRP (Pluang Spot Crypto)", "asset_class": "CRYPTO", "native_currency": "USD", "macro_bucket": "CRYPTO", "supports_bracket": False, "default_atr_pct": 0.050, "fallback_price_usd": 2.20},
    {"symbol": "ADA", "name": "Cardano (Pluang Spot Crypto)", "asset_class": "CRYPTO", "native_currency": "USD", "macro_bucket": "CRYPTO", "supports_bracket": False, "default_atr_pct": 0.052, "fallback_price_usd": 0.85},
    {"symbol": "DOGE", "name": "Dogecoin (Pluang Spot Crypto)", "asset_class": "CRYPTO", "native_currency": "USD", "macro_bucket": "CRYPTO", "supports_bracket": False, "default_atr_pct": 0.065, "fallback_price_usd": 0.28},
    {"symbol": "AVAX", "name": "Avalanche (Pluang Spot Crypto)", "asset_class": "CRYPTO", "native_currency": "USD", "macro_bucket": "CRYPTO", "supports_bracket": False, "default_atr_pct": 0.055, "fallback_price_usd": 32.00},
    {"symbol": "LINK", "name": "Chainlink (Pluang Spot Crypto)", "asset_class": "CRYPTO", "native_currency": "USD", "macro_bucket": "CRYPTO", "supports_bracket": False, "default_atr_pct": 0.048, "fallback_price_usd": 19.00},
    {"symbol": "USDT", "name": "Tether USD (Stablecoin)", "asset_class": "CRYPTO", "native_currency": "USD", "macro_bucket": "FX_HEDGE", "supports_bracket": False, "default_atr_pct": 0.001, "fallback_price_usd": 1.00},
    {"symbol": "USDC", "name": "USD Coin (Stablecoin)", "asset_class": "CRYPTO", "native_currency": "USD", "macro_bucket": "FX_HEDGE", "supports_bracket": False, "default_atr_pct": 0.001, "fallback_price_usd": 1.00},
    {"symbol": "PAXG", "name": "PAX Gold (Gold-Backed Crypto)", "asset_class": "CRYPTO", "native_currency": "USD", "macro_bucket": "SAFE_HAVEN", "supports_bracket": False, "default_atr_pct": 0.013, "fallback_price_usd": 2700.00},
    # Pluang Digital Gold
    {"symbol": "PLUANG_GOLD", "name": "Emas Digital Pluang (per Gram)", "asset_class": "DIGITAL_GOLD", "native_currency": "IDR", "macro_bucket": "SAFE_HAVEN", "supports_bracket": False, "default_atr_pct": 0.011, "fallback_price_usd": DEFAULT_GOLD_USD_PER_GRAM},
    {"symbol": "XAU_ID", "name": "Emas Digital IDR (per Gram)", "asset_class": "DIGITAL_GOLD", "native_currency": "IDR", "macro_bucket": "SAFE_HAVEN", "supports_bracket": False, "default_atr_pct": 0.011, "fallback_price_usd": DEFAULT_GOLD_USD_PER_GRAM},
    # Top Indonesian Stocks (IDX / BEI via Pluang)
    {"symbol": "BBCA", "name": "PT Bank Central Asia Tbk (IDX)", "asset_class": "IDX_EQUITY", "native_currency": "IDR", "macro_bucket": "DOMESTIC_EQUITY", "supports_bracket": False, "default_atr_pct": 0.017, "fallback_price_usd": 0.54},
    {"symbol": "BBRI", "name": "PT Bank Rakyat Indonesia Tbk (IDX)", "asset_class": "IDX_EQUITY", "native_currency": "IDR", "macro_bucket": "DOMESTIC_EQUITY", "supports_bracket": False, "default_atr_pct": 0.022, "fallback_price_usd": 0.25},
    {"symbol": "BMRI", "name": "PT Bank Mandiri (Persero) Tbk (IDX)", "asset_class": "IDX_EQUITY", "native_currency": "IDR", "macro_bucket": "DOMESTIC_EQUITY", "supports_bracket": False, "default_atr_pct": 0.021, "fallback_price_usd": 0.34},
    {"symbol": "BBNI", "name": "PT Bank Negara Indonesia Tbk (IDX)", "asset_class": "IDX_EQUITY", "native_currency": "IDR", "macro_bucket": "DOMESTIC_EQUITY", "supports_bracket": False, "default_atr_pct": 0.022, "fallback_price_usd": 0.27},
    {"symbol": "TLKM", "name": "PT Telkom Indonesia Tbk (IDX)", "asset_class": "IDX_EQUITY", "native_currency": "IDR", "macro_bucket": "DOMESTIC_EQUITY", "supports_bracket": False, "default_atr_pct": 0.021, "fallback_price_usd": 0.16},
    {"symbol": "ASII", "name": "PT Astra International Tbk (IDX)", "asset_class": "IDX_EQUITY", "native_currency": "IDR", "macro_bucket": "DOMESTIC_EQUITY", "supports_bracket": False, "default_atr_pct": 0.020, "fallback_price_usd": 0.28},
    {"symbol": "ICBP", "name": "PT Indofood CBP Sukses Makmur Tbk (IDX)", "asset_class": "IDX_EQUITY", "native_currency": "IDR", "macro_bucket": "DOMESTIC_EQUITY", "supports_bracket": False, "default_atr_pct": 0.018, "fallback_price_usd": 0.62},
    {"symbol": "ANTM", "name": "PT Aneka Tambang Tbk (IDX)", "asset_class": "IDX_EQUITY", "native_currency": "IDR", "macro_bucket": "DOMESTIC_EQUITY", "supports_bracket": False, "default_atr_pct": 0.028, "fallback_price_usd": 0.09},
    {"symbol": "GOTO", "name": "PT GoTo Gojek Tokopedia Tbk (IDX)", "asset_class": "IDX_EQUITY", "native_currency": "IDR", "macro_bucket": "DOMESTIC_EQUITY", "supports_bracket": False, "default_atr_pct": 0.040, "fallback_price_usd": 0.0045},
    # Mutual Funds (Reksa Dana)
    {"symbol": "RDPU", "name": "Reksa Dana Pasar Uang (Money Market)", "asset_class": "MUTUAL_FUND", "native_currency": "IDR", "macro_bucket": "CASH_SWEEP", "supports_bracket": False, "default_atr_pct": 0.0005, "fallback_price_usd": 1.00},
    {"symbol": "RDPT", "name": "Reksa Dana Pendapatan Tetap (Fixed Income)", "asset_class": "MUTUAL_FUND", "native_currency": "IDR", "macro_bucket": "CASH_SWEEP", "supports_bracket": False, "default_atr_pct": 0.003, "fallback_price_usd": 1.00},
]


def validate_spot_ticker_and_class(symbol: str, asset_class: str) -> tuple[str, str]:
    sym = re.sub(r"[^A-Za-z0-9._-]", "", (symbol or "").strip().upper())[:20]
    ac = (asset_class or "US_EQUITY").strip().upper()
    if not sym:
        raise ValueError("Ticker symbol cannot be empty.")
    if ac not in ALLOWED_SPOT_ASSET_CLASSES:
        raise ValueError(
            f"Unsupported asset_class '{ac}'. Only 1:1 spot classes are allowed: {sorted(ALLOWED_SPOT_ASSET_CLASSES)}."
        )
    if _BLOCKED_DERIVATIVE_RE.search(sym):
        raise ValueError(
            f"Leveraged or derivative instrument '{sym}' is blocked by the 1:1 NO LEVERAGE UMKM treasury invariant."
        )
    return sym, ac


def resolve_yf_symbol(symbol: str, asset_class: str) -> str:
    """Resolve Yahoo Finance symbol for any Pluang spot asset class."""
    sym = symbol.strip().upper()
    ac = asset_class.strip().upper()
    if ac == "DIGITAL_GOLD" or sym in ("PLUANG_GOLD", "XAU_ID"):
        return "GC=F"
    if ac == "IDX_EQUITY":
        return sym if sym.endswith(".JK") else f"{sym}.JK"
    if ac == "CRYPTO":
        return sym if sym.endswith("-USD") else f"{sym}-USD"
    if ac == "MUTUAL_FUND":
        return sym
    return sym


def load_pluang_catalog(path: Path = PLUANG_CATALOG_PATH) -> list[CatalogAsset]:
    merged: dict[str, CatalogAsset] = {
        item["symbol"].upper(): CatalogAsset.model_validate(item) for item in _FALLBACK_ASSETS
    }
    if path.exists():
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            items = raw.get("assets", []) if isinstance(raw, dict) else raw
            for item in items:
                ca = CatalogAsset.model_validate(item)
                merged[ca.symbol.upper()] = ca
        except Exception:
            pass
    return list(merged.values())


def search_pluang_catalog(
    query: str = "",
    asset_class: Optional[str] = None,
    currency: Optional[str] = None,
) -> list[CatalogAsset]:
    items = load_pluang_catalog()
    q = query.strip().lower()
    ac = asset_class.strip().upper() if asset_class else None
    ccy = currency.strip().upper() if currency else None
    results: list[CatalogAsset] = []
    for item in items:
        if ac and item.asset_class.upper() != ac:
            continue
        if ccy and item.native_currency.upper() != ccy:
            continue
        if q and (
            q not in item.symbol.lower()
            and q not in item.name.lower()
            and q not in item.macro_bucket.lower()
        ):
            continue
        results.append(item)
    return results


def get_catalog_asset(symbol: str) -> Optional[CatalogAsset]:
    sym = symbol.strip().upper()
    for item in load_pluang_catalog():
        if item.symbol.upper() == sym:
            return item
    return None
