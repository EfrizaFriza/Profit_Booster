"""
Friction & Tax Engine (PMK No. 50 Tahun 2025 + Verified 2026 Pluang & Multi-Broker Profiles).
"""
from __future__ import annotations

import math
from typing import Optional, Union

from app.config import (
    BROKER_FEE_SCHEDULES,
    PLUANG_CAT_PER_SHARE_USD,
    PLUANG_FX_CONVERSION_FEE_PCT,
    PLUANG_JFX_KBI_CAP_USD,
    PLUANG_JFX_KBI_RATE,
    PLUANG_SEC_SELL_RATE,
    PLUANG_TAF_MAX_USD,
    PLUANG_TAF_PER_SHARE_USD,
    PLUANG_US_REG_MIN_USD,
    PLUANG_VAT_RATE,
    AssetClass,
    BrokerProfile,
    FeeComponentSchedule,
    Side,
    get_runtime_settings,
)
from app.models import ExecutionResult


def get_fx_conversion_fee_pct(
    broker_profile: Optional[Union[BrokerProfile, str]] = None,
) -> float:
    """Return IDR<->USD FX conversion fee incl. 11% VAT (0.2775% on Pluang/Manual Ticket)."""
    if broker_profile is None:
        prof = get_runtime_settings().broker_fee_profile
    elif isinstance(broker_profile, BrokerProfile):
        prof = broker_profile
    else:
        prof = BrokerProfile(str(broker_profile).strip().upper())
    if prof in (BrokerProfile.PLUANG, BrokerProfile.MANUAL_TICKET):
        return PLUANG_FX_CONVERSION_FEE_PCT
    return 0.0


def _ceil_cent(amount: float) -> float:
    if amount <= 0:
        return 0.0
    return math.ceil(round(amount, 8) * 100.0) / 100.0


def resolve_fee_schedule(
    asset_class: Union[AssetClass, str],
    side: Union[Side, str],
    broker_profile: Optional[Union[BrokerProfile, str]] = None,
) -> tuple[BrokerProfile, FeeComponentSchedule]:
    """Return the active FeeComponentSchedule for (broker_profile, asset_class, side)."""
    ac = AssetClass(asset_class)
    sd = Side(side)
    if broker_profile is None:
        prof = get_runtime_settings().broker_fee_profile
    elif isinstance(broker_profile, BrokerProfile):
        prof = broker_profile
    else:
        prof = BrokerProfile(str(broker_profile).strip().upper())
    schedule = BROKER_FEE_SCHEDULES[prof][ac][sd]
    return prof, schedule


def spread_adjusted_price(
    mid_price: float,
    side: Union[Side, str],
    asset_class: Union[AssetClass, str] = AssetClass.US_EQUITY,
    broker_profile: Optional[Union[BrokerProfile, str]] = None,
) -> float:
    """Apply the profile-specific bid/ask spread penalty against the trader."""
    sd = Side(side)
    if mid_price <= 0:
        raise ValueError(f"mid_price must be positive, got {mid_price}")
    _, schedule = resolve_fee_schedule(asset_class, sd, broker_profile)
    sp = schedule.spread_pct
    return mid_price * (1.0 + sp) if sd is Side.BUY else mid_price * (1.0 - sp)


def _pluang_us_equity_fees(
    notional_usd: float,
    units: float,
    side: Side,
    platform_rate: float,
) -> tuple[float, float, float, float]:
    """
    Exact Pluang 2026 US Stock/ETF fee math:
    - Platform fee (0.30% Regular / 0.20% Plus)
    - JFX & KBI fee: 0.05% capped at $0.10
    - VAT: 11% on (platform + JFX/KBI), rounded up to next cent
    - Sell-only US reg fees: SEC ($0.0000206/$1, min $0.01), TAF ($0.000166/sh, min $0.01, max $8.30),
      CAT ($0.0000265/sh, min $0.01).
    Returns `(tax_ppn, exch_plus_reg_fee, total_fee, reg_only_fee)`.
    """
    if notional_usd <= 0:
        return 0.0, 0.0, 0.0, 0.0
    comm = notional_usd * platform_rate
    jfx_kbi = min(PLUANG_JFX_KBI_CAP_USD, notional_usd * PLUANG_JFX_KBI_RATE)
    tax_ppn = _ceil_cent((comm + jfx_kbi) * PLUANG_VAT_RATE)
    reg_fee = 0.0
    if side is Side.SELL:
        sec = max(PLUANG_US_REG_MIN_USD, notional_usd * PLUANG_SEC_SELL_RATE)
        taf = min(PLUANG_TAF_MAX_USD, max(PLUANG_US_REG_MIN_USD, units * PLUANG_TAF_PER_SHARE_USD))
        cat = max(PLUANG_US_REG_MIN_USD, units * PLUANG_CAT_PER_SHARE_USD)
        reg_fee = sec + taf + cat
    exch_fee = comm + jfx_kbi + reg_fee
    total_fee = tax_ppn + exch_fee
    return tax_ppn, exch_fee, total_fee, reg_fee


def calculate_net_execution(
    side: Union[Side, str],
    asset_class: Union[AssetClass, str],
    mid_price: float,
    *,
    gross_cash: Optional[float] = None,
    units: Optional[float] = None,
    broker_profile: Optional[Union[BrokerProfile, str]] = None,
) -> ExecutionResult:
    """
    Compute deterministic net trade outcome after spread, PMK 50/2025 taxes, and broker fees.

    BUY  requires `gross_cash` (USD spent) -> returns net units received + itemized fees.
    SELL requires `units` (quantity sold)  -> returns net USD cash received + itemized fees.
    """
    sd = Side(side)
    ac = AssetClass(asset_class)
    prof, sched = resolve_fee_schedule(ac, sd, broker_profile)
    exec_price = spread_adjusted_price(mid_price, sd, ac, prof)
    use_exact_pluang_us = prof in (BrokerProfile.PLUANG, BrokerProfile.MANUAL_TICKET) and ac is AssetClass.US_EQUITY
    total_fee_rate = sched.total_fee_pct

    if sd is Side.BUY:
        if gross_cash is None or units is not None:
            raise ValueError("BUY requires gross_cash (and not units)")
        if gross_cash < 0:
            raise ValueError(f"gross_cash must be >= 0, got {gross_cash}")

        if use_exact_pluang_us and gross_cash > 0:
            # Solve net notional under JFX/KBI $0.10 cap + 11% VAT
            est_net = gross_cash / (1.0 + (sched.platform_fee_pct + PLUANG_JFX_KBI_RATE) * (1.0 + PLUANG_VAT_RATE))
            if est_net * PLUANG_JFX_KBI_RATE >= PLUANG_JFX_KBI_CAP_USD:
                est_net = max(
                    0.0,
                    (gross_cash - PLUANG_JFX_KBI_CAP_USD * (1.0 + PLUANG_VAT_RATE))
                    / (1.0 + sched.platform_fee_pct * (1.0 + PLUANG_VAT_RATE)),
                )
            tax_ppn, exch_fee, fee_total, _ = _pluang_us_equity_fees(est_net, est_net / exec_price, Side.BUY, sched.platform_fee_pct)
            fee_total = min(gross_cash, fee_total)
            value_at_exec = max(0.0, gross_cash - fee_total)
            net_units = value_at_exec / exec_price if exec_price > 0 else 0.0
            spread_cost = max(0.0, net_units * (exec_price - mid_price))
            return ExecutionResult(
                side="BUY",
                asset_class=ac,
                broker_profile=prof.value,
                mid_price=mid_price,
                exec_price=exec_price,
                units=net_units,
                gross_value=gross_cash,
                fee_usd=fee_total,
                tax_ppn_usd=tax_ppn,
                tax_pph_usd=0.0,
                exchange_fee_usd=exch_fee,
                spread_cost_usd=spread_cost,
                net_value=value_at_exec,
                tax_regime_note="Pluang US ETF (0.30% fee + 0.05% JFX/KBI cap $0.10 + 11% VAT on fees)",
            )

        buy_mult = 1.0 + total_fee_rate
        net_units = (gross_cash / (exec_price * buy_mult)) if gross_cash > 0 else 0.0
        value_at_exec = net_units * exec_price
        fee_total = max(0.0, gross_cash - value_at_exec)
        spread_cost = max(0.0, net_units * (exec_price - mid_price))
        tax_ppn = value_at_exec * sched.tax_ppn_pct
        tax_pph = value_at_exec * sched.tax_pph_pct
        exch_fee = max(0.0, fee_total - tax_ppn - tax_pph)

        return ExecutionResult(
            side="BUY",
            asset_class=ac,
            broker_profile=prof.value,
            mid_price=mid_price,
            exec_price=exec_price,
            units=net_units,
            gross_value=gross_cash,
            fee_usd=fee_total,
            tax_ppn_usd=tax_ppn,
            tax_pph_usd=tax_pph,
            exchange_fee_usd=exch_fee,
            spread_cost_usd=spread_cost,
            net_value=value_at_exec,
            tax_regime_note=sched.regime_note,
        )

    # SELL
    if units is None or gross_cash is not None:
        raise ValueError("SELL requires units (and not gross_cash)")
    if units < 0:
        raise ValueError(f"units must be >= 0, got {units}")

    gross = units * exec_price
    spread_cost = max(0.0, units * (mid_price - exec_price))

    if use_exact_pluang_us and gross > 0:
        tax_ppn, exch_fee, fee_total, _ = _pluang_us_equity_fees(gross, units, Side.SELL, sched.platform_fee_pct)
        fee_total = min(gross, fee_total)
        net_cash = max(0.0, gross - fee_total)
        return ExecutionResult(
            side="SELL",
            asset_class=ac,
            broker_profile=prof.value,
            mid_price=mid_price,
            exec_price=exec_price,
            units=units,
            gross_value=gross,
            fee_usd=fee_total,
            tax_ppn_usd=tax_ppn,
            tax_pph_usd=0.0,
            exchange_fee_usd=exch_fee,
            spread_cost_usd=spread_cost,
            net_value=net_cash,
            tax_regime_note="Pluang US ETF Sell (0.30% + JFX/KBI cap $0.10 + 11% VAT + SEC/TAF/CAT $0.01 mins)",
        )

    sell_mult = max(0.0, 1.0 - total_fee_rate)
    net_cash = gross * sell_mult
    fee_total = max(0.0, gross - net_cash)
    tax_ppn = gross * sched.tax_ppn_pct
    tax_pph = gross * sched.tax_pph_pct
    exch_fee = max(0.0, fee_total - tax_ppn - tax_pph)

    return ExecutionResult(
        side="SELL",
        asset_class=ac,
        broker_profile=prof.value,
        mid_price=mid_price,
        exec_price=exec_price,
        units=units,
        gross_value=gross,
        fee_usd=fee_total,
        tax_ppn_usd=tax_ppn,
        tax_pph_usd=tax_pph,
        exchange_fee_usd=exch_fee,
        spread_cost_usd=spread_cost,
        net_value=net_cash,
        tax_regime_note=sched.regime_note,
    )


def one_way_liquidation_friction_pct(
    asset_class: Union[AssetClass, str],
    broker_profile: Optional[Union[BrokerProfile, str]] = None,
) -> float:
    """Total % lost vs. mid_price when liquidating $100 of an asset (spread + sell tax + fee)."""
    ac = AssetClass(asset_class)
    sell = calculate_net_execution(Side.SELL, ac, 100.0, units=1.0, broker_profile=broker_profile)
    return max(0.0, (1.0 - sell.net_value / 100.0) * 100.0)


def round_trip_cost_pct(
    asset_class: Union[AssetClass, str],
    broker_profile: Optional[Union[BrokerProfile, str]] = None,
) -> float:
    """Total % lost on an immediate buy-then-sell (spread + PMK 50/2025 taxes + broker fees)."""
    ac = AssetClass(asset_class)
    buy = calculate_net_execution(Side.BUY, ac, 100.0, gross_cash=100.0, broker_profile=broker_profile)
    sell = calculate_net_execution(Side.SELL, ac, 100.0, units=buy.units, broker_profile=broker_profile)
    return max(0.0, (1.0 - sell.net_value / 100.0) * 100.0)
