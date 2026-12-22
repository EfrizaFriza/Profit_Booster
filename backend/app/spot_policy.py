"""
Bucket 3 Spot-Only Horizon Policy (1.0x cash invariant) with `recheck_days` scaling
and percentage-based ATR(14) bracket helpers.

Rules:
- `recheck_days`: clamped to [1, 60], default 7.
- Spot treasury ALWAYS enforces `leverage_multiplier == 1.0` (zero auto-leverage).
- Short `recheck_days` (1-3d): higher EV anti-churn hurdle (2.75x-3.0x) and immediate
  MARKET execution for Bucket 3 manual tickets so 24h hedges do not miss fills.
- Medium `recheck_days` (4-7d): baseline 2.50x EV hurdle, 2.0% drift band, LIMIT + ATR brackets.
- Longer `recheck_days` (8-60d): tighter risky-sleeve caps (CRYPTO, RISK_ON) and wider drift bands.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from app.pluang_catalog import get_catalog_asset

DEFAULT_RECHECK_DAYS = 7
MIN_RECHECK_DAYS = 1
MAX_RECHECK_DAYS = 60


@dataclass(frozen=True)
class SpotPolicyParams:
    recheck_days: int
    leverage_multiplier: float  # Always 1.0 (cash-only invariant)
    ev_friction_multiplier: float
    no_trade_band_pct: float
    crypto_cap_scale: float
    growth_cap_scale: float
    prefer_market_entry: bool   # True when recheck_days <= 3 to avoid missed short-horizon fills
    allow_auto_leverage: bool   # Always False


def clamp_recheck_days(recheck_days: int) -> int:
    return max(MIN_RECHECK_DAYS, min(MAX_RECHECK_DAYS, int(recheck_days)))


def compute_spot_policy(recheck_days: int = DEFAULT_RECHECK_DAYS) -> SpotPolicyParams:
    """Derive deterministic Bucket 3 Spot Policy parameters from `recheck_days`."""
    days = clamp_recheck_days(recheck_days)

    if days <= 3:
        return SpotPolicyParams(
            recheck_days=days,
            leverage_multiplier=1.0,
            ev_friction_multiplier=3.0 if days == 1 else 2.75,
            no_trade_band_pct=0.025,
            crypto_cap_scale=1.0,
            growth_cap_scale=1.0,
            prefer_market_entry=True,
            allow_auto_leverage=False,
        )
    if days <= 7:
        return SpotPolicyParams(
            recheck_days=days,
            leverage_multiplier=1.0,
            ev_friction_multiplier=2.50,
            no_trade_band_pct=0.02,
            crypto_cap_scale=1.0,
            growth_cap_scale=1.0,
            prefer_market_entry=False,
            allow_auto_leverage=False,
        )
    if days <= 21:
        return SpotPolicyParams(
            recheck_days=days,
            leverage_multiplier=1.0,
            ev_friction_multiplier=2.25,
            no_trade_band_pct=0.035,
            crypto_cap_scale=0.80,
            growth_cap_scale=0.90,
            prefer_market_entry=False,
            allow_auto_leverage=False,
        )
    return SpotPolicyParams(
        recheck_days=days,
        leverage_multiplier=1.0,
        ev_friction_multiplier=2.00,
        no_trade_band_pct=0.05,
        crypto_cap_scale=0.60,
        growth_cap_scale=0.80,
        prefer_market_entry=False,
        allow_auto_leverage=False,
    )


def compute_percentage_atr_brackets(
    symbol: str,
    spot_price: float,
    *,
    live_atr_pct: Optional[float] = None,
    sl_mult: float = 2.0,
    tp_mult: float = 3.0,
) -> dict[str, float | str | bool]:
    """Compute percentage-scaled ATR(14) absolute width and SL/TP levels from live spot."""
    if spot_price <= 0:
        raise ValueError(f"spot_price must be positive, got {spot_price}")

    asset = get_catalog_asset(symbol)
    if live_atr_pct is not None and live_atr_pct > 0:
        atr_pct = float(live_atr_pct)
        atr_source = "live_atr14_pct"
    elif asset is not None:
        atr_pct = float(asset.default_atr_pct)
        atr_source = "catalog_fallback"
    else:
        atr_pct = 0.015
        atr_source = "default_fallback"

    atr_abs = spot_price * atr_pct
    return {
        "symbol": symbol.upper(),
        "spot_price": spot_price,
        "atr_pct": atr_pct,
        "atr_abs": atr_abs,
        "atr_source": atr_source,
        "cut_loss": max(0.0, spot_price - sl_mult * atr_abs),
        "take_profit": spot_price + tp_mult * atr_abs,
        "supports_bracket": bool(asset.supports_bracket) if asset else True,
    }
