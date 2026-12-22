"""
Deterministic Global Non-IDR Sovereign & Reserve Hedge Allocator (v2.0).

Computes exact sleeve weights across Deployable Capital (Bucket 2 + Bucket 3):
- Bucket 1 stays strictly in IDR bank cash; Bucket 2 & 3 invest exclusively in
  Global Hard-Currency Sovereigns & Reserve Hedges (zero domestic RDPU/SBN buys).
- Regime matrix across all 9 global sleeves:
  * Inflationary-Shock / IDR Stress: Overweights SGOV + STIP (Bucket 2), GLD + UUP (Bucket 3);
    avoids 7.37y duration IGOV when 10Y yields spike; scales UUP/FXY/FXF by multi-currency net FX exposure.
  * Risk-Off / Stagflation: Rotates into SGOV, STIP, GLD, FXY (Yen carry-unwind hedge), and FXF (Swiss Franc).
  * Risk-On Expansion: Anchors Bucket 2 in SGOV while allowing modest QQQ + IGOV + capped BTC in Bucket 3.
  * Neutral: Balanced SGOV, UUP, GLD, QQQ reserve mix.
- Shariah / Non-Interest Filter (``shariah_mode=True``): Zeroes all interest-bearing bond ETFs
  (SGOV, STIP, IGOV) and redirects weights into GLD, UUP, FXF, FXY, and QQQ.
"""
from __future__ import annotations

from typing import Optional

from app.config import ASSET_REGISTRY, Bucket
from app.models import AllocationPlan, MacroRegime, MacroSnapshot, SolvencyAssessment

from app.spot_policy import compute_spot_policy

# Baseline global weights at 20% USD COGS baseline (summing to 90.0%, leaving 10.0% USD liquidity reserve)
BASE_REGIME_SLEEVES: dict[MacroRegime, dict[Bucket, float]] = {
    MacroRegime.NEUTRAL: {
        Bucket.HEDGE: 30.0,       # SGOV
        Bucket.TIPS: 0.0,         # STIP
        Bucket.GOLD: 25.0,        # GLD
        Bucket.USD_HEDGE: 15.0,   # UUP
        Bucket.JPY_HEDGE: 0.0,    # FXY
        Bucket.CHF_HEDGE: 0.0,    # FXF
        Bucket.EX_US_BONDS: 0.0,  # IGOV
        Bucket.RISK_ON: 20.0,     # QQQ
        Bucket.CRYPTO: 0.0,       # BTC
    },
    MacroRegime.INFLATIONARY_SHOCK: {
        Bucket.HEDGE: 24.0,       # SGOV
        Bucket.TIPS: 12.0,        # STIP (0-5Y US TIPS inflation shield)
        Bucket.GOLD: 28.0,        # GLD
        Bucket.USD_HEDGE: 22.0,   # UUP
        Bucket.JPY_HEDGE: 0.0,    # FXY
        Bucket.CHF_HEDGE: 4.0,    # FXF
        Bucket.EX_US_BONDS: 0.0,  # IGOV explicitly 0% during yield spikes!
        Bucket.RISK_ON: 0.0,      # QQQ trimmed
        Bucket.CRYPTO: 0.0,       # BTC trimmed
    },
    MacroRegime.RISK_OFF: {
        Bucket.HEDGE: 34.0,       # SGOV
        Bucket.TIPS: 6.0,         # STIP
        Bucket.GOLD: 24.0,        # GLD
        Bucket.USD_HEDGE: 0.0,    # UUP (boosted dynamically if net USD COGS > 20%)
        Bucket.JPY_HEDGE: 14.0,   # FXY (Yen carry-unwind hedge without JGB duration loss)
        Bucket.CHF_HEDGE: 12.0,   # FXF (Swiss Franc geopolitical tail-risk reserve)
        Bucket.EX_US_BONDS: 0.0,  # IGOV
        Bucket.RISK_ON: 0.0,      # QQQ
        Bucket.CRYPTO: 0.0,       # BTC
    },
    MacroRegime.RISK_ON: {
        Bucket.HEDGE: 25.0,       # SGOV (Bucket 2 anchor)
        Bucket.TIPS: 0.0,         # STIP
        Bucket.GOLD: 14.0,        # GLD
        Bucket.USD_HEDGE: 10.0,   # UUP
        Bucket.JPY_HEDGE: 0.0,    # FXY
        Bucket.CHF_HEDGE: 0.0,    # FXF
        Bucket.EX_US_BONDS: 11.0, # IGOV (G7 Ex-US sovereign yield)
        Bucket.RISK_ON: 24.0,     # QQQ
        Bucket.CRYPTO: 6.0,       # BTC (strictly clamped to crypto_cap_pct_of_deployable)
    },
}

INTEREST_BEARING_SLEEVES = (Bucket.HEDGE, Bucket.TIPS, Bucket.EX_US_BONDS)


def _is_event_volatility_window(snapshot: Optional[MacroSnapshot]) -> bool:
    if snapshot is None or not snapshot.econ_calendar.available:
        return False
    val = snapshot.econ_calendar.value
    return bool(val.get("event_volatility_window", False)) if isinstance(val, dict) else False


def _are_global_yields_rising(snapshot: Optional[MacroSnapshot]) -> tuple[bool, float, float]:
    if snapshot is None or not snapshot.treasury_10y.available or not isinstance(snapshot.treasury_10y.value, dict):
        return False, 0.0, 0.0
    v = snapshot.treasury_10y.value
    y10 = float(v.get("yield_pct") or 0.0)
    chg_bp = float(v.get("change_1m_bp") or 0.0)
    return (chg_bp >= 20.0 or y10 >= 4.85), y10, chg_bp


def compute_allocation_plan(
    macro_regime: MacroRegime,
    conviction_score: float,
    solvency: SolvencyAssessment,
    snapshot: Optional[MacroSnapshot] = None,
    rationale: Optional[str] = None,
    cap_override_pct: Optional[float] = None,
    shariah_mode: Optional[bool] = None,
    recheck_days: int = 7
) -> AllocationPlan:
    """
    Deterministically map (macro_regime, solvency, multi-currency net FX exposure,
    Shariah policy, and calendar guard) to target percentages summing to <= 100.0.
    """
    notes: list[str] = []
    use_shariah = solvency.shariah_compliant_only if shariah_mode is None else bool(shariah_mode)

    if solvency.runway_breach or solvency.total_deployable_usd <= 0:
        zero_targets = {b: 0.0 for b in Bucket}
        msg = (
            "Operational Runway Firewall breached; all deployable asset targets set to 0% pending IDR recall."
            if solvency.runway_breach
            else "No excess capital above Operational Runway Firewall; maintaining 100% IDR cash protection."
        )
        return AllocationPlan(
            macro_regime=macro_regime,
            conviction_score=round(min(1.0, max(0.0, conviction_score)), 2),
            target_allocations=zero_targets,
            cash_reserve_pct=100.0,
            bucket_2_share_pct=0.0,
            bucket_3_share_pct=0.0,
            crypto_cap_usd=0.0,
            crypto_cap_pct_of_deployable=0.0,
            event_volatility_guard=False,
            shariah_filter_applied=use_shariah,
            rationale=rationale or (msg + " Capital preservation takes absolute priority over yield."),
            notes=[msg],
        )

    deployable = solvency.total_deployable_usd
    b2_share_pct = round(min(100.0, (solvency.bucket_2_target_usd / deployable) * 100.0), 2)
    b3_share_pct = round(max(0.0, 100.0 - b2_share_pct), 2)
    crypto_cap_pct = round(min(100.0, (solvency.crypto_cap_usd / deployable) * 100.0), 2) if deployable > 0 else 0.0

    weights: dict[Bucket, float] = {b: BASE_REGIME_SLEEVES[macro_regime].get(b, 0.0) for b in Bucket}

    spot_pol = compute_spot_policy(recheck_days)
    crypto_cap_pct = round(crypto_cap_pct * spot_pol.crypto_cap_scale, 2)
    weights: dict[Bucket, float] = {b: BASE_REGIME_SLEEVES[macro_regime].get(b, 0.0) for b in Bucket}

    if spot_pol.growth_cap_scale < 1.0 and weights[Bucket.RISK_ON] > 0:
        trimmed_g = round(weights[Bucket.RISK_ON] * (1.0 - spot_pol.growth_cap_scale), 2)
        weights[Bucket.RISK_ON] = round(weights[Bucket.RISK_ON] - trimmed_g, 2)
        weights[Bucket.HEDGE] = round(weights[Bucket.HEDGE] + trimmed_g, 2)
        notes.append(
            f"Applied recheck_days={spot_pol.recheck_days}d horizon cap: shifted {trimmed_g:.1f}% from Risk-On to Cash Sweep."
        )

    # 1. Avoid long-duration IGOV (7.37y) when global yields are spiking
    yields_rising, y10_pct, y10_chg_bp = _are_global_yields_rising(snapshot)
    if macro_regime == MacroRegime.INFLATIONARY_SHOCK and weights[Bucket.EX_US_BONDS] > 0:
        shifted = weights[Bucket.EX_US_BONDS]
        weights[Bucket.EX_US_BONDS] = 0.0
        weights[Bucket.TIPS] = round(weights[Bucket.TIPS] + shifted, 2)
        notes.append("Avoided 7.37y duration IGOV during Inflationary-Shock; shifted to short-duration STIP.")
    elif yields_rising and weights[Bucket.EX_US_BONDS] > 0 and macro_regime != MacroRegime.RISK_ON:
        shifted = weights[Bucket.EX_US_BONDS]
        weights[Bucket.EX_US_BONDS] = 0.0
        weights[Bucket.HEDGE] = round(weights[Bucket.HEDGE] + shifted, 2)
        notes.append(f"Trimmed IGOV (7.37y duration) due to rising 10Y yields ({y10_pct:.2f}%, {y10_chg_bp:+.0f}bp 1M).")

    # 2. Multi-Currency Net FX Exposure Tilt (USD -> UUP/GLD, JPY -> FXY, EUR -> FXF, CNY -> UUP/GLD)
    net_fx = solvency.net_fx_exposure or {"USD": solvency.imported_cogs_pct}
    net_usd = float(net_fx.get("USD", solvency.imported_cogs_pct)) + 0.5 * float(net_fx.get("CNY", 0.0))
    net_jpy = float(net_fx.get("JPY", 0.0))
    net_eur = float(net_fx.get("EUR", 0.0))

    usd_excess = max(0.0, (net_usd - 20.0) / 80.0)
    jpy_factor = min(1.0, max(0.0, net_jpy / 50.0))
    eur_factor = min(1.0, max(0.0, net_eur / 50.0))

    desired_usd_boost = round(8.0 * usd_excess, 2)
    desired_gold_boost = round(4.0 * usd_excess, 2)
    desired_jpy_boost = round(10.0 * jpy_factor, 2)
    desired_chf_boost = round(8.0 * eur_factor, 2)
    total_fx_boost = round(desired_usd_boost + desired_gold_boost + desired_jpy_boost + desired_chf_boost, 2)

    if total_fx_boost > 0:
        # Fund FX hedges by trimming Risk-On first, then IGOV, then excess Bucket.HEDGE above 18%
        funding_order = [
            (Bucket.RISK_ON, 0.0),
            (Bucket.EX_US_BONDS, 0.0),
            (Bucket.HEDGE, 18.0),
            (Bucket.GOLD, 15.0),
        ]
        funded = 0.0
        rem_to_fund = total_fx_boost
        for src_b, floor_w in funding_order:
            if rem_to_fund <= 0:
                break
            if src_b == Bucket.GOLD and desired_gold_boost > 0:
                continue
            avail = max(0.0, weights[src_b] - floor_w)
            take = round(min(avail, rem_to_fund), 2)
            if take > 0:
                weights[src_b] = round(weights[src_b] - take, 2)
                funded += take
                rem_to_fund = round(rem_to_fund - take, 2)

        if funded > 0 and total_fx_boost > 0:
            ratio = funded / total_fx_boost
            weights[Bucket.USD_HEDGE] = round(weights[Bucket.USD_HEDGE] + desired_usd_boost * ratio, 2)
            weights[Bucket.GOLD] = round(weights[Bucket.GOLD] + desired_gold_boost * ratio, 2)
            weights[Bucket.JPY_HEDGE] = round(weights[Bucket.JPY_HEDGE] + desired_jpy_boost * ratio, 2)
            weights[Bucket.CHF_HEDGE] = round(weights[Bucket.CHF_HEDGE] + desired_chf_boost * ratio, 2)
            notes.append(
                f"Applied {solvency.fx_vulnerability_multiplier:.2f}x Multi-Currency Net FX tilt "
                f"(Net USD {net_usd:.0f}%, JPY {net_jpy:.0f}%, EUR {net_eur:.0f}%) into UUP/GLD/FXY/FXF."
            )

    # 3. Clamp Crypto Sleeve strictly to <= crypto_cap_pct_of_deployable
    if weights[Bucket.CRYPTO] > crypto_cap_pct:
        excess_c = round(weights[Bucket.CRYPTO] - crypto_cap_pct, 2)
        weights[Bucket.CRYPTO] = crypto_cap_pct
        weights[Bucket.HEDGE] = round(weights[Bucket.HEDGE] + excess_c, 2)
        notes.append(f"Clamped BTC sleeve to Bucket 3 policy cap ({crypto_cap_pct:.2f}% of deployable pool).")

    # 4. Enforce Bucket 2 Near-Term Cash Sweep floor across Bucket 2 sleeves (SGOV + STIP) unless Shariah mode active
    b2_current = weights[Bucket.HEDGE] + weights[Bucket.TIPS]
    if not use_shariah and b2_current < b2_share_pct:
        shortfall = round(b2_share_pct - b2_current, 2)
        weights[Bucket.HEDGE] = round(weights[Bucket.HEDGE] + shortfall, 2)
        b3_buckets = [b for b in Bucket if b not in (Bucket.HEDGE, Bucket.TIPS)]
        b3_sum = sum(weights[b] for b in b3_buckets)
        if b3_sum > 0 and (b2_share_pct + b3_sum) > 90.0:
            scale = max(0.0, (90.0 - b2_share_pct) / b3_sum)
            for b in b3_buckets:
                weights[b] = round(weights[b] * scale, 2)
        notes.append(f"Enforced Bucket 2 Cash Sweep floor at {b2_share_pct:.1f}% (SGOV + STIP).")

    # 5. Event Volatility Window (<24h to FOMC or BI RDG) defensive dampener
    event_guard = _is_event_volatility_window(snapshot)
    if event_guard and (weights[Bucket.RISK_ON] > 0 or weights[Bucket.CRYPTO] > 0):
        cut_eq = round(weights[Bucket.RISK_ON] * 0.50, 2)
        cut_cr = round(weights[Bucket.CRYPTO] * 0.50, 2)
        weights[Bucket.RISK_ON] = round(weights[Bucket.RISK_ON] - cut_eq, 2)
        weights[Bucket.CRYPTO] = round(weights[Bucket.CRYPTO] - cut_cr, 2)
        weights[Bucket.HEDGE] = round(weights[Bucket.HEDGE] + cut_eq + cut_cr, 2)
        notes.append("EVENT_VOLATILITY_WINDOW (<24h to central bank decision): shifted 50% of Risk-On/Crypto to Cash Sweep.")

    # 6. Shariah / Non-Interest Filter (zeroes SGOV, STIP, IGOV -> redirects to GLD, UUP, FXF, FXY)
    if use_shariah:
        bond_weight = round(sum(weights[b] for b in INTEREST_BEARING_SLEEVES), 2)
        for b in INTEREST_BEARING_SLEEVES:
            weights[b] = 0.0
        if bond_weight > 0:
            weights[Bucket.GOLD] = round(weights[Bucket.GOLD] + bond_weight * 0.45, 2)
            weights[Bucket.USD_HEDGE] = round(weights[Bucket.USD_HEDGE] + bond_weight * 0.30, 2)
            weights[Bucket.CHF_HEDGE] = round(weights[Bucket.CHF_HEDGE] + bond_weight * 0.15, 2)
            weights[Bucket.JPY_HEDGE] = round(weights[Bucket.JPY_HEDGE] + bond_weight * 0.10, 2)
        notes.append(
            f"SHARIAH POLICY FILTER ACTIVE: Zeroed interest-bearing bond ETFs (SGOV, STIP, IGOV; {bond_weight:.1f}% redirected into GLD, UUP, FXF, FXY)."
        )

    # 7. Human HITL Modify-Cap Override (caps total non-cash deployment %)
    total_allocated = sum(weights.values())
    if cap_override_pct is not None:
        clamped_cap = min(100.0, max(0.0, cap_override_pct))
        if total_allocated > clamped_cap and total_allocated > 0:
            factor = clamped_cap / total_allocated
            for b in list(weights.keys()):
                weights[b] = round(weights[b] * factor, 2)
            notes.append(f"Applied human HITL cap override: max {clamped_cap:.1f}% total deployed exposure.")

    # Ensure sum <= 100.0 after rounding
    total_allocated = round(sum(weights.values()), 2)
    if total_allocated > 100.0:
        overflow = round(total_allocated - 100.0, 2)
        largest_b = max(weights, key=lambda k: weights[k])
        weights[largest_b] = round(max(0.0, weights[largest_b] - overflow), 2)
        total_allocated = round(sum(weights.values()), 2)

    # Re-verify crypto cap after all redistributions
    if weights[Bucket.CRYPTO] > crypto_cap_pct:
        diff_c = round(weights[Bucket.CRYPTO] - crypto_cap_pct, 2)
        weights[Bucket.CRYPTO] = crypto_cap_pct
        fallback_b = Bucket.GOLD if use_shariah else Bucket.HEDGE
        weights[fallback_b] = round(weights[fallback_b] + diff_c, 2)

    cash_reserve_pct = round(max(0.0, 100.0 - sum(weights.values())), 2)

    igov_dur = float(ASSET_REGISTRY["IGOV"]["effective_duration_yrs"])
    duration_warning_active = weights[Bucket.EX_US_BONDS] > 0.0 and (yields_rising or y10_pct >= 4.50 or igov_dur >= 7.0)
    duration_warning_note = (
        f"IGOV carries {igov_dur:.2f}y effective sovereign duration (Japan JGB + EU/UK); sensitive to global yield spikes."
        if weights[Bucket.EX_US_BONDS] > 0.0
        else ""
    )

    active_summary = ", ".join(f"{b.value}: {w:.1f}%" for b, w in weights.items() if w > 0)
    default_rationale = (
        f"Deterministic global allocator maps {macro_regime.value} regime with {solvency.fx_vulnerability_multiplier:.2f}x "
        f"FX vulnerability scaling across non-IDR sovereign and hard-currency hedges while keeping Bucket 1 IDR runway untouchable. "
        f"Target sleeves allocate {active_summary}."
    )

    return AllocationPlan(
        macro_regime=macro_regime,
        conviction_score=round(min(1.0, max(0.0, conviction_score)), 2),
        target_allocations=weights,
        cash_reserve_pct=cash_reserve_pct,
        bucket_2_share_pct=b2_share_pct,
        bucket_3_share_pct=b3_share_pct,
        crypto_cap_usd=solvency.crypto_cap_usd,
        crypto_cap_pct_of_deployable=crypto_cap_pct,
        event_volatility_guard=event_guard,
        shariah_filter_applied=use_shariah,
        duration_warning_active=duration_warning_active,
        duration_warning_note=duration_warning_note,
        rationale=rationale or default_rationale,
        notes=notes,
    )
