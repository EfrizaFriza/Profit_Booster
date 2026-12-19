"""
Deterministic 3-Bucket Solvency Waterfall & Operational Runway Firewall (v2.0).

Supports Progressive Disclosure:
- Simple Mode (5 core UMKM inputs)
- Advanced CFO Mode:
  * Accounts Receivable 30d + collection haircut % (informational cushion; never bypasses Bucket 1 cash floor)
  * Monthly Debt Service (added to OPEX burn) & Minimum Bank Covenant (added directly to Bucket 1 floor)
  * Scheduled 90-Day Lump-Sum Outflows (THR, PPh Badan, lease renewal -> expands Bucket 2 Cash Sweep)
  * Multi-Currency COGS Breakdown minus Export FX Revenue (Natural FX Hedge detection!)
  * Cash Conversion Cycle (CCC) days dynamically scaling Bucket 1 runway multiplier (1.5x to 3.0x)
  * CFO Risk Policy Overrides (0%-20% Crypto Cap, Max Position Drawdown %, Shariah-Compliant Only)
"""
from __future__ import annotations

import math
from typing import Any, Optional

from app.config import DEFAULT_FALLBACK_USDIDR, MAX_CRYPTO_CAP_BUCKET3_PCT
from app.models import (
    SUPPORTED_FX_CURRENCIES,
    AdvancedCFOInputs,
    Portfolio,
    SolvencyAssessment,
    UMKMProfile,
    Valuation,
)

EPS = 1e-6


def ccc_to_runway_multiplier(ccc_days: int) -> float:
    """Map Cash Conversion Cycle days to deterministic Bucket 1 OPEX runway multiplier."""
    if ccc_days <= 30:
        return 1.5
    if ccc_days <= 60:
        return 2.0
    if ccc_days <= 90:
        return 2.5
    return 3.0


def compute_bucket_1_floor_idr(
    monthly_opex_idr: float,
    payables_30d_idr: float,
    revenue_stddev_idr: float,
    target_runway_months: float = 2.0,
    volatility_buffer_k: float = 1.5,
    min_bank_covenant_idr: float = 0.0,
) -> float:
    """Exact deterministic Operational Runway Firewall floor in IDR."""
    floor = (
        max(0.0, target_runway_months) * max(0.0, monthly_opex_idr)
        + max(0.0, payables_30d_idr)
        + max(0.0, volatility_buffer_k) * max(0.0, revenue_stddev_idr)
        + max(0.0, min_bank_covenant_idr)
    )
    return round(max(0.0, floor), 2)


def resolve_cfo_parameters(profile: UMKMProfile) -> dict[str, Any]:
    """Resolve effective working-capital, FX natural hedge, and CFO risk parameters."""
    is_adv = profile.input_mode == "ADVANCED_CFO" and profile.advanced_cfo is not None
    adv = profile.advanced_cfo if is_adv and profile.advanced_cfo is not None else AdvancedCFOInputs()

    debt_service = adv.monthly_debt_service_idr if is_adv else 0.0
    effective_burn = max(1.0, profile.monthly_opex_idr + debt_service)
    covenant_idr = adv.min_bank_covenant_idr if is_adv else 0.0
    lump_90d_idr = adv.scheduled_90d_outflows_idr if is_adv else 0.0

    ccc_days = adv.cash_conversion_cycle_days if is_adv else None
    runway_mult = (
        ccc_to_runway_multiplier(ccc_days)
        if (is_adv and ccc_days is not None)
        else profile.target_runway_months
    )

    ar_30d = adv.accounts_receivable_30d_idr if is_adv else 0.0
    ar_haircut = adv.ar_collection_haircut_pct if is_adv else 70.0
    adjusted_ar = round(ar_30d * (ar_haircut / 100.0), 2)
    projected_30d = round(profile.liquid_cash_idr + adjusted_ar, 2)

    if is_adv and adv.cogs_fx_breakdown is not None:
        cogs_fx = {ccy: round(float(adv.cogs_fx_breakdown.get(ccy, 0.0)), 2) for ccy in SUPPORTED_FX_CURRENCIES}
    else:
        cogs_fx = {"USD": round(profile.imported_cogs_pct, 2), "JPY": 0.0, "CNY": 0.0, "EUR": 0.0}

    export_fx = (
        {ccy: round(float(adv.export_fx_revenue.get(ccy, 0.0)), 2) for ccy in SUPPORTED_FX_CURRENCIES}
        if is_adv
        else {"USD": 0.0, "JPY": 0.0, "CNY": 0.0, "EUR": 0.0}
    )

    net_fx: dict[str, float] = {}
    natural_hedge_notes: list[str] = []
    natural_hedge_detected = False
    for ccy in SUPPORTED_FX_CURRENCIES:
        c_pct = cogs_fx.get(ccy, 0.0)
        e_pct = export_fx.get(ccy, 0.0)
        n_pct = round(max(0.0, c_pct - e_pct), 2)
        net_fx[ccy] = n_pct
        if c_pct > 0 and e_pct > 0:
            natural_hedge_detected = True
            offset = min(c_pct, e_pct)
            natural_hedge_notes.append(
                f"Natural FX Hedge ({ccy}): {e_pct:.1f}% export revenue offsets {offset:.1f}% of {c_pct:.1f}% {ccy} COGS -> Net {ccy} Exposure = {n_pct:.1f}%."
            )

    crypto_pct = adv.max_crypto_pct_of_bucket3 if is_adv else profile.max_crypto_pct_bucket3
    drawdown_pct = adv.max_position_drawdown_pct if is_adv else profile.max_position_drawdown_pct
    shariah_only = adv.shariah_compliant_only if is_adv else profile.shariah_compliant_only

    return {
        "is_adv": is_adv,
        "effective_burn_idr": round(effective_burn, 2),
        "runway_mult": runway_mult,
        "covenant_idr": round(covenant_idr, 2),
        "lump_90d_idr": round(lump_90d_idr, 2),
        "ccc_days": ccc_days,
        "adjusted_ar_idr": adjusted_ar,
        "projected_30d_idr": projected_30d,
        "cogs_fx": cogs_fx,
        "export_fx": export_fx,
        "net_fx": net_fx,
        "natural_hedge_detected": natural_hedge_detected,
        "natural_hedge_notes": natural_hedge_notes,
        "crypto_pct": min(MAX_CRYPTO_CAP_BUCKET3_PCT, max(0.0, crypto_pct)),
        "drawdown_pct": drawdown_pct,
        "shariah_only": shariah_only,
    }


def compute_profile_bucket_1_floor_idr(profile: UMKMProfile) -> float:
    """Compute effective Bucket 1 floor honoring Advanced CFO debt service, covenants, and CCC days."""
    p = resolve_cfo_parameters(profile)
    return compute_bucket_1_floor_idr(
        monthly_opex_idr=p["effective_burn_idr"],
        payables_30d_idr=profile.payables_30d_idr,
        revenue_stddev_idr=profile.revenue_stddev_idr,
        target_runway_months=p["runway_mult"],
        volatility_buffer_k=profile.volatility_buffer_k,
        min_bank_covenant_idr=p["covenant_idr"],
    )


def compute_fx_vulnerability(net_foreign_cogs_pct: float) -> tuple[float, float]:
    """Return (fx_vulnerability_score [0..1], fx_vulnerability_multiplier [1.0..1.5])."""
    clamped_pct = min(100.0, max(0.0, net_foreign_cogs_pct))
    score = round(clamped_pct / 100.0, 4)
    multiplier = round(1.0 + 0.50 * score, 4)
    return score, multiplier


def assess_solvency(
    profile: UMKMProfile,
    portfolio: Portfolio,
    valuation: Valuation,
    usd_idr_rate: Optional[float] = None,
) -> SolvencyAssessment:
    """Evaluate UMKM working-capital health and partition treasury into the 3-Bucket Waterfall."""
    warnings: list[str] = []
    fx_rate = usd_idr_rate or valuation.usdidr
    if not fx_rate or fx_rate <= 0:
        fx_rate = DEFAULT_FALLBACK_USDIDR
        warnings.append(f"Live/cached USD/IDR unavailable; applied fallback rate Rp {fx_rate:,.0f}/USD.")

    cfo = resolve_cfo_parameters(profile)
    effective_burn = cfo["effective_burn_idr"]
    runway_mult = cfo["runway_mult"]

    b1_floor_idr = compute_bucket_1_floor_idr(
        monthly_opex_idr=effective_burn,
        payables_30d_idr=profile.payables_30d_idr,
        revenue_stddev_idr=profile.revenue_stddev_idr,
        target_runway_months=runway_mult,
        volatility_buffer_k=profile.volatility_buffer_k,
        min_bank_covenant_idr=cfo["covenant_idr"],
    )

    liquid_idr = max(0.0, profile.liquid_cash_idr)
    runway_months = round(liquid_idr / effective_burn, 2) if effective_burn > 0 else 0.0
    runway_breach = liquid_idr + EPS < b1_floor_idr
    deficit_idr = round(max(0.0, b1_floor_idr - liquid_idr), 2) if runway_breach else 0.0
    deficit_usd = round(math.ceil((deficit_idr / fx_rate) * 100.0) / 100.0, 2) if deficit_idr > 0 else 0.0

    b2_policy_req_idr = round(
        max(0.0, profile.cash_sweep_months * effective_burn) + cfo["lump_90d_idr"],
        2,
    )

    if runway_breach:
        b1_funded_idr = liquid_idr
        b2_target_idr = 0.0
        b3_surplus_idr = 0.0
        warnings.append(
            f"RUNWAY_BREACH: Hard bank IDR cash (Rp {liquid_idr:,.0f}) is Rp {deficit_idr:,.0f} below "
            f"Bucket 1 Runway Firewall (Rp {b1_floor_idr:,.0f}). Uncollected AR is excluded from Bucket 1 floor; "
            f"all BUY proposals blocked and Emergency Runway Recall required."
        )
    else:
        b1_funded_idr = b1_floor_idr
        remaining_after_b1 = max(0.0, liquid_idr - b1_floor_idr)
        b2_target_idr = round(min(b2_policy_req_idr, remaining_after_b1), 2)
        b3_surplus_idr = round(max(0.0, liquid_idr - b1_floor_idr - b2_target_idr), 2)

    b2_target_usd = round(b2_target_idr / fx_rate, 2)
    b3_surplus_usd = round(b3_surplus_idr / fx_rate, 2)
    deployable_from_idr_usd = round((b2_target_idr + b3_surplus_idr) / fx_rate, 2)

    existing_broker_cash_usd = round(max(0.0, portfolio.cash_usd), 2)
    existing_holdings_usd = round(max(0.0, valuation.holdings_value), 2)

    if runway_breach:
        total_deployable_usd = 0.0
    else:
        total_deployable_usd = round(
            deployable_from_idr_usd + existing_broker_cash_usd + existing_holdings_usd, 2
        )

    net_fx = cfo["net_fx"]
    fx_score, fx_mult = compute_fx_vulnerability(sum(net_fx.values()))
    if cfo["natural_hedge_detected"]:
        warnings.extend(cfo["natural_hedge_notes"])

    # Liquidity confidence score (boosted modestly by haircutted 30d AR cushion without relaxing cash floor)
    ar_ratio = min(0.15, (cfo["adjusted_ar_idr"] / max(1.0, b1_floor_idr)) * 0.15)
    base_conf = 0.40 if runway_breach else min(0.85, 0.65 + 0.05 * max(0.0, runway_months - runway_mult))
    liq_confidence = round(min(0.99, base_conf + ar_ratio), 2)

    capped_crypto_pct = cfo["crypto_pct"]
    b2_full_policy_usd = b2_policy_req_idr / fx_rate
    if runway_breach or total_deployable_usd <= 0:
        b3_total_usd_pool = 0.0
        b3_existing_holdings_usd = 0.0
    else:
        b3_total_usd_pool = round(max(0.0, total_deployable_usd - b2_full_policy_usd), 2)
        b3_existing_holdings_usd = round(max(0.0, b3_total_usd_pool - b3_surplus_usd), 2)

    if runway_breach:
        crypto_cap_usd = 0.0
        crypto_formula = "$0.00 (RUNWAY_BREACH circuit breaker active)"
    elif b3_total_usd_pool <= 0:
        crypto_cap_usd = 0.0
        crypto_formula = "$0.00 (Total Bucket 3 Pool is $0.00)"
    elif capped_crypto_pct <= 0:
        crypto_cap_usd = 0.0
        crypto_formula = "$0.00 (CFO Crypto Policy Cap set to 0.0%)"
    else:
        crypto_cap_usd = round(b3_total_usd_pool * (capped_crypto_pct / 100.0), 2)
        crypto_formula = (
            f"Max {capped_crypto_pct:.1f}% of Total Bucket 3 Pool (${b3_total_usd_pool:,.2f}) = ${crypto_cap_usd:,.2f}"
        )

    total_treasury_idr = round(
        liquid_idr + (existing_broker_cash_usd + existing_holdings_usd) * fx_rate, 2
    )

    return SolvencyAssessment(
        profile_id=profile.profile_id,
        business_name=profile.business_name,
        input_mode=profile.input_mode,
        usd_idr_rate=fx_rate,
        liquid_cash_idr=liquid_idr,
        effective_monthly_burn_idr=effective_burn,
        min_bank_covenant_idr=cfo["covenant_idr"],
        scheduled_90d_outflows_idr=cfo["lump_90d_idr"],
        adjusted_ar_inflow_idr=cfo["adjusted_ar_idr"],
        projected_30d_liquidity_idr=cfo["projected_30d_idr"],
        liquidity_confidence_score=liq_confidence,
        cash_conversion_cycle_days=cfo["ccc_days"],
        bucket_1_floor_idr=b1_floor_idr,
        bucket_1_funded_idr=round(b1_funded_idr, 2),
        runway_months=runway_months,
        target_runway_months=runway_mult,
        runway_breach=runway_breach,
        circuit_breaker_state="RUNWAY_BREACH" if runway_breach else "HEALTHY",
        runway_deficit_idr=deficit_idr,
        runway_deficit_usd=deficit_usd,
        buy_blocked=runway_breach,
        bucket_2_target_idr=b2_target_idr,
        bucket_2_target_usd=b2_target_usd,
        bucket_2_policy_requirement_idr=b2_policy_req_idr,
        bucket_3_surplus_idr=b3_surplus_idr,
        bucket_3_surplus_usd=b3_surplus_usd,
        bucket_3_new_idr_surplus=b3_surplus_idr,
        bucket_3_existing_holdings_usd=b3_existing_holdings_usd,
        bucket_3_total_usd_pool=b3_total_usd_pool,
        imported_cogs_pct=round(sum(cfo["cogs_fx"].values()), 2),
        cogs_fx_breakdown=cfo["cogs_fx"],
        export_fx_revenue=cfo["export_fx"],
        net_fx_exposure=net_fx,
        natural_hedge_detected=cfo["natural_hedge_detected"],
        natural_hedge_notes=cfo["natural_hedge_notes"],
        fx_vulnerability_score=fx_score,
        fx_vulnerability_multiplier=fx_mult,
        max_crypto_pct_bucket3=capped_crypto_pct,
        max_position_drawdown_pct=cfo["drawdown_pct"],
        crypto_cap_usd=crypto_cap_usd,
        crypto_cap_formula_note=crypto_formula,
        shariah_compliant_only=cfo["shariah_only"],
        deployable_from_idr_usd=deployable_from_idr_usd,
        existing_broker_cash_usd=existing_broker_cash_usd,
        existing_holdings_usd=existing_holdings_usd,
        total_deployable_usd=total_deployable_usd,
        total_treasury_idr=total_treasury_idr,
        warnings=warnings,
    )
