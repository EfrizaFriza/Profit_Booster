"""
Searchable Pluang Asset Catalog loader & custom ticker resolver.

Reads `backend/data/pluang_catalog.json` if present (with an embedded fallback
so tests and fresh checkouts always have the curated Pluang universe).
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Literal, Optional

from pydantic import BaseModel, Field

from app.config import RUNTIME_DATA_DIR

PLUANG_CATALOG_PATH = RUNTIME_DATA_DIR / "pluang_catalog.json"

MacroBucket = Literal[
    "CASH_SWEEP",
    "INFLATION_HEDGE",
    "SAFE_HAVEN",
    "FX_HEDGE",
    "GROWTH",
    "CRYPTO",
    "DOMESTIC_EQUITY",
]


class CatalogAsset(BaseModel):
    symbol: str
    name: str
    asset_class: str  # US_EQUITY | CRYPTO | DIGITAL_GOLD | IDX_EQUITY | MUTUAL_FUND
    native_currency: Literal["IDR", "USD"] = "USD"
    macro_bucket: str = "GROWTH"
    supports_bracket: bool = True
    default_atr_pct: float = Field(default=0.015, ge=0.0, le=0.5)


_FALLBACK_ASSETS: list[dict[str, Any]] = [
    {"symbol": "SGOV", "name": "iShares 0-3 Month Treasury Bond ETF", "asset_class": "US_EQUITY", "native_currency": "USD", "macro_bucket": "CASH_SWEEP", "supports_bracket": False, "default_atr_pct": 0.0015},
    {"symbol": "SHY", "name": "iShares 1-3 Year Treasury Bond ETF", "asset_class": "US_EQUITY", "native_currency": "USD", "macro_bucket": "CASH_SWEEP", "supports_bracket": False, "default_atr_pct": 0.003},
    {"symbol": "STIP", "name": "iShares 0-5 Year TIPS Bond ETF", "asset_class": "US_EQUITY", "native_currency": "USD", "macro_bucket": "INFLATION_HEDGE", "supports_bracket": True, "default_atr_pct": 0.005},
    {"symbol": "GLD", "name": "SPDR Gold Shares ETF", "asset_class": "US_EQUITY", "native_currency": "USD", "macro_bucket": "SAFE_HAVEN", "supports_bracket": True, "default_atr_pct": 0.012},
    {"symbol": "UUP", "name": "Invesco DB US Dollar Index Bullish Fund", "asset_class": "US_EQUITY", "native_currency": "USD", "macro_bucket": "FX_HEDGE", "supports_bracket": True, "default_atr_pct": 0.006},
    {"symbol": "FXY", "name": "Invesco CurrencyShares Japanese Yen Trust", "asset_class": "US_EQUITY", "native_currency": "USD", "macro_bucket": "FX_HEDGE", "supports_bracket": True, "default_atr_pct": 0.008},
    {"symbol": "FXF", "name": "Invesco CurrencyShares Swiss Franc Trust", "asset_class": "US_EQUITY", "native_currency": "USD", "macro_bucket": "FX_HEDGE", "supports_bracket": True, "default_atr_pct": 0.007},
    {"symbol": "QQQ", "name": "Invesco QQQ Trust (Nasdaq-100 ETF)", "asset_class": "US_EQUITY", "native_currency": "USD", "macro_bucket": "GROWTH", "supports_bracket": True, "default_atr_pct": 0.018},
    {"symbol": "SPY", "name": "SPDR S&P 500 ETF Trust", "asset_class": "US_EQUITY", "native_currency": "USD", "macro_bucket": "GROWTH", "supports_bracket": True, "default_atr_pct": 0.013},
    {"symbol": "BTC", "name": "Bitcoin (Pluang Crypto Spot)", "asset_class": "CRYPTO", "native_currency": "USD", "macro_bucket": "CRYPTO", "supports_bracket": True, "default_atr_pct": 0.038},
    {"symbol": "ETH", "name": "Ethereum (Pluang Crypto Spot)", "asset_class": "CRYPTO", "native_currency": "USD", "macro_bucket": "CRYPTO", "supports_bracket": True, "default_atr_pct": 0.045},
    {"symbol": "SOL", "name": "Solana (Pluang Crypto Spot)", "asset_class": "CRYPTO", "native_currency": "USD", "macro_bucket": "CRYPTO", "supports_bracket": True, "default_atr_pct": 0.06},
    {"symbol": "XAU_ID", "name": "Emas Digital Pluang (IDR)", "asset_class": "DIGITAL_GOLD", "native_currency": "IDR", "macro_bucket": "SAFE_HAVEN", "supports_bracket": True, "default_atr_pct": 0.011},
    {"symbol": "PLUANG_GOLD", "name": "Pluang Digital Gold (IDR)", "asset_class": "DIGITAL_GOLD", "native_currency": "IDR", "macro_bucket": "SAFE_HAVEN", "supports_bracket": True, "default_atr_pct": 0.011},
    {"symbol": "BBCA", "name": "PT Bank Central Asia Tbk", "asset_class": "IDX_EQUITY", "native_currency": "IDR", "macro_bucket": "DOMESTIC_EQUITY", "supports_bracket": True, "default_atr_pct": 0.017},
    {"symbol": "BBRI", "name": "PT Bank Rakyat Indonesia Tbk", "asset_class": "IDX_EQUITY", "native_currency": "IDR", "macro_bucket": "DOMESTIC_EQUITY", "supports_bracket": True, "default_atr_pct": 0.022},
    {"symbol": "TLKM", "name": "PT Telkom Indonesia Tbk", "asset_class": "IDX_EQUITY", "native_currency": "IDR", "macro_bucket": "DOMESTIC_EQUITY", "supports_bracket": True, "default_atr_pct": 0.021},
    {"symbol": "RDPU", "name": "Reksa Dana Pasar Uang (Sell/Liquidation-Aware)", "asset_class": "MUTUAL_FUND", "native_currency": "IDR", "macro_bucket": "CASH_SWEEP", "supports_bracket": False, "default_atr_pct": 0.0005},
]


def load_pluang_catalog(path: Path = PLUANG_CATALOG_PATH) -> list[CatalogAsset]:
    if path.exists():
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            items = raw.get("assets", []) if isinstance(raw, dict) else raw
            return [CatalogAsset.model_validate(item) for item in items]
        except Exception:
            pass
    return [CatalogAsset.model_validate(item) for item in _FALLBACK_ASSETS]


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
        if q and (q not in item.symbol.lower() and q not in item.name.lower() and q not in item.macro_bucket.lower()):
            continue
        results.append(item)
    return results


def get_catalog_asset(symbol: str) -> Optional[CatalogAsset]:
    sym = symbol.strip().upper()
    for item in load_pluang_catalog():
        if item.symbol.upper() == sym:
            return item
    return None
