"""
Strict Multi-Phase Rebalancer Engine (v2.1 — Global Non-IDR Universe + recheck_days + Pluang OJK).

Phases
------
Phase 0 — Solvency Gate & Emergency Recall:
    If `RUNWAY_BREACH` is active, blocks all BUY orders globally and generates
    SELL orders ranked strictly by lowest one-way liquidation friction (including
    legacy domestic `RDPU` holdings) until Bucket 1 IDR runway is restored.

Phase 1 — Overweight SELL Orders & Primary -> Alt Ticker Cascade:
    Trims overweight sleeves against `spot_policy.no_trade_band_pct` and `MIN_TRADE_USD`,
    cascading across primary -> alt -> extra_alts, enforces `crypto_cap_usd`, and
    applies `DUST_USD` cleanup without emitting 0-unit ghost HOLD rows.

Phase 2 — Cash Pool & Pro-Rata Scaled Global Non-IDR BUY Orders:
    Never buys domestic `legacy_liquidation_only` assets (`RDPU`). Supports fractional
    US ETF sizing on Pluang / Manual Ticket while keeping whole-share native brackets
    for Alpaca / Mock paper modes.

Phase 3 — Horizon-Aware No-Churn Expected Value (EV) Gate:
    Compares expected hedge benefit vs. `spot_policy.ev_friction_multiplier` x round-trip
    friction (bypassed for initial 100%-cash deployments with zero existing holdings).

Phase 4 — Canonical Output Ordering & FX Conversion Fee Accounting:
    Strictly ordered `SELL -> BUY -> HOLD`, including Pluang IDR->USD conversion drag.
"""
from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Any, Optional, Union

from app.config import (
    BUCKET2_LIMIT_OFFSET_PCT,
    BUCKET3_BUY_PULLBACK_PCT,
    BUCKET3_SELL_IMPROVEMENT_PCT,
    DEFAULT_FALLBACK_USDIDR,
    DEFAULT_MAX_POSITION_DRAWDOWN_PCT,
    DEFAULT_SL_ATR_MULT,
    DEFAULT_TP_ATR_MULT,
    DUST_USD,
    EV_FRICTION_MULTIPLIER,
    MIN_ORDER_USD,
    MIN_TRADE_USD,
    TRANSLATION_TABLE,
    UNIT_PRECISION,
    AssetClass,
    BrokerProfile,
    Bucket,
    get_runtime_settings,
)
from app.friction import (
    calculate_net_execution,
    get_fx_conversion_fee_pct,
    one_way_liquidation_friction_pct,
    resolve_fee_schedule,
    round_trip_cost_pct,
)
from app.models import (
    AllocationPlan,
    AnalystOutput,
    BucketStateSnapshot,
    FeeSummary,
    MacroRegime,
    PositionValuation,
    SolvencyAssessment,
    TradeInstruction,
    UMKMProfile,
    Valuation,
)
from app.spot_policy import compute_percentage_atr_brackets, compute_spot_policy

EPS = 1e-6

HOLD_BADGE_TEXT = "HOLD • No-Trade Band / Anti-Churn Gate (0 Trades)"

REGIME_EXPECTED_EDGE_PCT: dict[MacroRegime, float] = {
    MacroRegime.INFLATIONARY_SHOCK: 0.052,
    MacroRegime.RISK_OFF: 0.045,
    MacroRegime.RISK_ON: 0.038,
    MacroRegime.NEUTRAL: 0.008,
}

LIQUIDITY_RECALL_PRIORITY: dict[str, int] = {
    "RDPU": 0,
    "USDT": 1,
    "SGOV": 2,
    "SHY": 3,
    "STIP": 4,
    "UUP": 5,
    "FXY": 6,
    "FXF": 7,
    "BTC": 8,
    "ETH": 9,
    "GLD": 10,
    "IGOV": 11,
    "QQQ": 12,
}


@dataclass
class RebalanceOutcome:
    mode: str  # "PROACTIVE_HEDGE" | "EMERGENCY_RECALL" | "HOLD_NO_ACTION"
    instructions: list[TradeInstruction]
    fee_summary: FeeSummary
    before_state: BucketStateSnapshot
    after_state: BucketStateSnapshot
    idr_cash_delta: float
    notes: list[str]


def _build_ticker_to_bucket(
    registry: dict[str, dict[str, Any]],
    positions: Optional[dict[str, PositionValuation]] = None,
) -> dict[str, Bucket]:
    """Map registered, catalog, and custom Pluang spot tickers uniquely to their owning Bucket."""
    mapping: dict[str, Bucket] = {}
    for bucket, spec in TRANSLATION_TABLE.items():
        prim = spec["primary"].upper()
        if prim:
            mapping[prim] = bucket
    for bucket, spec in TRANSLATION_TABLE.items():
        alt = spec.get("alt", "").upper()
        if alt and alt in registry and alt not in mapping:
            mapping[alt] = bucket
        for item in spec.get("extra_alts", "").split(","):
            t = item.strip().upper()
            if t and t in registry and t not in mapping:
                mapping[t] = bucket

    macro_to_bucket: dict[str, Bucket] = {
        "CASH_SWEEP": Bucket.HEDGE,
        "INFLATION_HEDGE": Bucket.TIPS,
        "SAFE_HAVEN": Bucket.GOLD,
        "FX_HEDGE": Bucket.USD_HEDGE,
        "EX_US_BONDS": Bucket.EX_US_BONDS,
        "GROWTH": Bucket.RISK_ON,
        "DOMESTIC_EQUITY": Bucket.RISK_ON,
        "CRYPTO": Bucket.CRYPTO,
    }
    try:
        from app.pluang_catalog import load_pluang_catalog

        for asset in load_pluang_catalog():
            sym = asset.symbol.upper()
            if sym not in mapping:
                b = macro_to_bucket.get(asset.macro_bucket.upper())
                if b is not None:
                    mapping[sym] = b
    except Exception:
        pass

    if positions:
        for tk, pos in positions.items():
            tu = tk.upper()
            if tu in mapping:
                continue
            ac = pos.asset_class
            if ac == AssetClass.CRYPTO:
                mapping[tu] = Bucket.USD_HEDGE if tu in ("USDT", "USDC") else Bucket.CRYPTO
            elif ac == AssetClass.DIGITAL_GOLD:
                mapping[tu] = Bucket.GOLD
            elif ac == AssetClass.MUTUAL_FUND:
                mapping[tu] = Bucket.HEDGE
            elif ac in (AssetClass.IDX_EQUITY, AssetClass.US_EQUITY):
                mapping[tu] = Bucket.RISK_ON
    return mapping


def _candidates_for_bucket(
    bucket: Bucket,
    registry: dict[str, dict[str, Any]],
    ticker_to_bucket: dict[str, Bucket],
    owned_tickers: Optional[set[str]] = None,
) -> list[str]:
    spec = TRANSLATION_TABLE[bucket]
    out: list[str] = []
    for raw in [spec["primary"], spec.get("alt", ""), *spec.get("extra_alts", "").split(",")]:
        t = raw.strip().upper()
        if t and t in registry and ticker_to_bucket.get(t) == bucket and t not in out:
            out.append(t)
    if owned_tickers:
        for t in sorted(owned_tickers):
            tu = t.upper()
            if ticker_to_bucket.get(tu) == bucket and tu not in out:
                out.append(tu)
    return out


def _duration_meta(ticker: str, registry: dict[str, dict[str, Any]]) -> tuple[float, Optional[str]]:
    info = registry.get(ticker.upper(), {})
    dur = float(info.get("effective_duration_yrs") or 0.0)
    warn = (
        f"Duration Warning: {ticker.upper()} carries {dur:.2f}y sovereign bond duration (rate-hike sensitive)."
        if dur >= 5.0
        else None
    )
    return dur, warn


def compute_bracket_and_limit_levels(
    *,
    action: str,
    ticker: str,
    quote: float,
    units: float,
    registry: dict[str, dict[str, Any]],
    is_emergency_recall: bool = False,
    sl_atr_mult: float = DEFAULT_SL_ATR_MULT,
    tp_atr_mult: float = DEFAULT_TP_ATR_MULT,
    max_position_drawdown_pct: float = DEFAULT_MAX_POSITION_DRAWDOWN_PCT,
    recheck_days: int = 7,
    broker_profile: Optional[BrokerProfile] = None,
) -> dict[str, Any]:
    """
    Deterministic institutional order execution mechanics:
    - EMERGENCY_RECALL SELL -> MARKET / SIMPLE / DAY (solvency speed overrides spread).
    - Bucket 2 (SGOV, STIP) BUY/SELL -> LIMIT (+/- 5 bps) / SIMPLE / NONE (zero stop-loss).
    - Bucket 3 BUY:
        * recheck_days <= 3 -> MARKET / SIMPLE / SYNTHETIC_GUARDRAIL (prioritize short-horizon fill).
        * recheck_days >= 4 -> LIMIT (-15 bps pullback) + percentage-scaled ATR(14) SL/TP.
        * Whole-share US ETFs on non-Pluang paper venues -> BRACKET / NATIVE_BRACKET / GTC.
        * Crypto, fractional ETFs, or Pluang manual tickets -> SIMPLE / SYNTHETIC_GUARDRAIL / GTC.
    - Bucket 3 proactive SELL -> MARKET (recheck_days <= 3) or LIMIT (+10 bps) / SIMPLE / DAY.
    """
    sym = ticker.upper()
    info = registry.get(sym, {})
    tier = str(info.get("bucket_tier", "BUCKET_3")).upper()
    supports_bracket = bool(info.get("supports_bracket", False))
    pol = compute_spot_policy(recheck_days)

    if action == "HOLD" or quote <= 0:
        return {
            "order_type": "LIMIT",
            "order_class": "SIMPLE",
            "time_in_force": "DAY",
            "limit_price": None,
            "stop_loss_price": None,
            "take_profit_price": None,
            "atr_14_used": None,
            "bracket_mode": "NONE",
            "risk_reward_ratio": None,
            "leverage_used": 1.0,
            "extended_hours": False,
        }

    if is_emergency_recall and action == "SELL":
        return {
            "order_type": "MARKET",
            "order_class": "SIMPLE",
            "time_in_force": "DAY",
            "limit_price": None,
            "stop_loss_price": None,
            "take_profit_price": None,
            "atr_14_used": None,
            "bracket_mode": "NONE",
            "risk_reward_ratio": None,
            "leverage_used": 1.0,
            "extended_hours": False,
        }

    if tier in ("BUCKET_2", "LEGACY_IDR"):
        lim = round(
            quote * (1.0 + BUCKET2_LIMIT_OFFSET_PCT) if action == "BUY" else quote * (1.0 - BUCKET2_LIMIT_OFFSET_PCT),
            2,
        )
        return {
            "order_type": "LIMIT",
            "order_class": "SIMPLE",
            "time_in_force": "DAY",
            "limit_price": max(0.01, lim),
            "stop_loss_price": None,
            "take_profit_price": None,
            "atr_14_used": None,
            "bracket_mode": "NONE",
            "risk_reward_ratio": None,
            "leverage_used": 1.0,
            "extended_hours": False,
        }

    if action == "SELL":
        if pol.prefer_market_entry:
            return {
                "order_type": "MARKET",
                "order_class": "SIMPLE",
                "time_in_force": "DAY",
                "limit_price": None,
                "stop_loss_price": None,
                "take_profit_price": None,
                "atr_14_used": None,
                "bracket_mode": "NONE",
                "risk_reward_ratio": None,
                "leverage_used": 1.0,
                "extended_hours": False,
            }
        lim = max(0.01, round(quote * (1.0 + BUCKET3_SELL_IMPROVEMENT_PCT), 2))
        return {
            "order_type": "LIMIT",
            "order_class": "SIMPLE",
            "time_in_force": "DAY",
            "limit_price": lim,
            "stop_loss_price": None,
            "take_profit_price": None,
            "atr_14_used": None,
            "bracket_mode": "NONE",
            "risk_reward_ratio": None,
            "leverage_used": 1.0,
            "extended_hours": False,
        }

    # Bucket 3 BUY: scale ATR proportionally to live spot price
    mock_px = float(info.get("mock_price_usd") or 0.0)
    mock_atr = float(info.get("mock_atr_14_usd") or 0.0)
    if mock_px > 0 and mock_atr > 0:
        atr_14 = max(0.01, round(quote * (mock_atr / mock_px), 4))
    else:
        atr_14 = max(0.01, round(float(compute_percentage_atr_brackets(sym, quote)["atr_abs"]), 4))

    entry_ref = max(
        0.02,
        round(quote if pol.prefer_market_entry else quote * (1.0 - BUCKET3_BUY_PULLBACK_PCT), 2),
    )

    raw_sl = entry_ref - (sl_atr_mult * atr_14)
    max_dd = min(50.0, max(1.0, max_position_drawdown_pct))
    dd_floor_sl = entry_ref * (1.0 - max_dd / 100.0)
    stop_loss_px = min(round(entry_ref - 0.01, 2), max(0.01, round(max(raw_sl, dd_floor_sl), 2)))

    raw_tp = entry_ref + (tp_atr_mult * atr_14)
    min_rr_tp = entry_ref + 1.5 * max(0.01, entry_ref - stop_loss_px)
    take_profit_px = max(round(entry_ref + 0.01, 2), round(max(raw_tp, min_rr_tp), 2))

    risk = max(1e-6, entry_ref - stop_loss_px)
    rr_ratio = round((take_profit_px - entry_ref) / risk, 2)

    is_pluang_manual = broker_profile in (BrokerProfile.PLUANG, BrokerProfile.MANUAL_TICKET)
    is_native_bracket = (
        (not pol.prefer_market_entry)
        and (not is_pluang_manual)
        and supports_bracket
        and math.floor(units) >= 1
    )

    return {
        "order_type": "MARKET" if pol.prefer_market_entry else "LIMIT",
        "order_class": "BRACKET" if is_native_bracket else "SIMPLE",
        "time_in_force": "GTC",
        "limit_price": None if pol.prefer_market_entry else entry_ref,
        "stop_loss_price": stop_loss_px,
        "take_profit_price": take_profit_px,
        "atr_14_used": round(atr_14, 4),
        "bracket_mode": "NATIVE_BRACKET" if is_native_bracket else "SYNTHETIC_GUARDRAIL",
        "risk_reward_ratio": rr_ratio,
        "leverage_used": 1.0,
        "extended_hours": False,
    }


def _make_trade_instruction(
    *,
    action: str,
    asset: str,
    ticker: str,
    asset_class: Optional[AssetClass],
    units: float,
    total_value: float,
    fx_rate: float,
    registry: dict[str, dict[str, Any]],
    est_fee: float = 0.0,
    tax_ppn_usd: float = 0.0,
    tax_pph_usd: float = 0.0,
    exchange_fee_usd: float = 0.0,
    spread_cost_usd: float = 0.0,
    fx_conversion_fee_usd: float = 0.0,
    net_value: float = 0.0,
    mid_price: Optional[float] = None,
    exec_price: Optional[float] = None,
    pct_of_position: Optional[float] = None,
    pluang_alt: str = "-",
    tax_regime_note: str = "",
    note: str = "",
    is_emergency_recall: bool = False,
    max_position_drawdown_pct: float = DEFAULT_MAX_POSITION_DRAWDOWN_PCT,
    recheck_days: int = 7,
    broker_profile: Optional[BrokerProfile] = None,
) -> TradeInstruction:
    dur, dur_warn = _duration_meta(ticker, registry)
    mech = compute_bracket_and_limit_levels(
        action=action,
        ticker=ticker,
        quote=float(mid_price or 0.0),
        units=units,
        registry=registry,
        is_emergency_recall=is_emergency_recall,
        max_position_drawdown_pct=max_position_drawdown_pct,
        recheck_days=recheck_days,
        broker_profile=broker_profile,
    )
    return TradeInstruction(
        action=action,  # type: ignore[arg-type]
        asset=asset,
        pluang_ticker=ticker,
        asset_class=asset_class,
        units=units,
        total_value=round(total_value, 4),
        total_value_idr=round(total_value * fx_rate, 2),
        est_fee=round(est_fee, 4),
        tax_ppn_usd=round(tax_ppn_usd, 4),
        tax_pph_usd=round(tax_pph_usd, 4),
        exchange_fee_usd=round(exchange_fee_usd, 4),
        spread_cost_usd=round(spread_cost_usd, 4),
        fx_conversion_fee_usd=round(fx_conversion_fee_usd, 4),
        net_value=round(net_value, 4),
        mid_price=mid_price,
        exec_price=exec_price,
        display_price=round(mid_price, 4) if mid_price is not None and mid_price > 0 else None,
        pct_of_position=round(pct_of_position, 2) if pct_of_position is not None else None,
        pluang_alt=pluang_alt,
        **mech,
        effective_duration_yrs=dur,
        duration_warning=dur_warn,
        tax_regime_note=tax_regime_note,
        note=note,
    )


def _snapshot_state(
    profile: UMKMProfile,
    solvency: SolvencyAssessment,
    liquid_cash_idr: float,
    broker_cash_usd: float,
    holdings_by_ticker_usd: dict[str, float],
    ticker_to_bucket: dict[str, Bucket],
) -> BucketStateSnapshot:
    fx = solvency.usd_idr_rate
    b1_floor = solvency.bucket_1_floor_idr
    breach = liquid_cash_idr + EPS < b1_floor
    rem = max(0.0, liquid_cash_idr - b1_floor)
    eff_burn = solvency.effective_monthly_burn_idr or profile.monthly_opex_idr
    b2_req = solvency.bucket_2_policy_requirement_idr or (profile.cash_sweep_months * eff_burn)
    b2_idr = 0.0 if breach else min(b2_req, rem)
    b3_idr = 0.0 if breach else max(0.0, liquid_cash_idr - b1_floor - b2_idr)
    holdings_usd = sum(max(0.0, v) for v in holdings_by_ticker_usd.values())
    deployable_pool_usd = max(0.0, broker_cash_usd + holdings_usd + (b2_idr + b3_idr) / fx)

    sleeve_usd: dict[str, float] = {b.value: 0.0 for b in Bucket}
    for t, mv in holdings_by_ticker_usd.items():
        b = ticker_to_bucket.get(t.upper())
        if b:
            sleeve_usd[b.value] += max(0.0, mv)

    weights: dict[str, float] = {}
    for k, v in sleeve_usd.items():
        pct = round((v / deployable_pool_usd * 100.0) if deployable_pool_usd > 0 else 0.0, 2)
        if pct > 0 or k in (
            Bucket.HEDGE.value,
            Bucket.GOLD.value,
            Bucket.USD_HEDGE.value,
            Bucket.RISK_ON.value,
        ):
            weights[k] = pct
    weights["Cash / Uninvested USD"] = round(
        max(0.0, 100.0 - sum(sleeve_usd.values()) / deployable_pool_usd * 100.0) if deployable_pool_usd > 0 else 100.0,
        2,
    )

    return BucketStateSnapshot(
        liquid_cash_idr=round(liquid_cash_idr, 2),
        bucket_1_floor_idr=round(b1_floor, 2),
        bucket_1_status="RUNWAY_BREACH" if breach else "HEALTHY",
        bucket_2_sweep_idr=round(b2_idr, 2),
        bucket_3_surplus_idr=round(b3_idr, 2),
        runway_months=round(liquid_cash_idr / eff_burn, 2) if eff_burn > 0 else 0.0,
        broker_cash_usd=round(broker_cash_usd, 2),
        holdings_value_usd=round(holdings_usd, 2),
        total_treasury_idr=round(liquid_cash_idr + (broker_cash_usd + holdings_usd) * fx, 2),
        sleeve_weights_pct=weights,
    )


def generate_rebalance_outcome(
    profile: UMKMProfile,
    solvency: SolvencyAssessment,
    valuation: Valuation,
    allocation_plan: AllocationPlan,
    registry: dict[str, dict[str, Any]],
    prices: dict[str, float],
    broker_profile: Optional[Union[BrokerProfile, str]] = None,
    recheck_days: Optional[int] = None,
) -> RebalanceOutcome:
    """
    Execute the complete deterministic 4-phase rebalancing & solvency waterfall.
    """
    eff_recheck_days = recheck_days if recheck_days is not None else getattr(profile, "recheck_days", 7)
    spot_pol = compute_spot_policy(eff_recheck_days)
    prof = (
        broker_profile
        if isinstance(broker_profile, BrokerProfile)
        else (
            BrokerProfile(str(broker_profile).strip().upper())
            if broker_profile
            else get_runtime_settings().broker_fee_profile
        )
    )
    fx = solvency.usd_idr_rate or valuation.usdidr or DEFAULT_FALLBACK_USDIDR
    positions_by_ticker: dict[str, PositionValuation] = {
        pos.ticker.upper(): pos for pos in valuation.positions if pos.units > EPS
    }
    ticker_to_bucket = _build_ticker_to_bucket(registry, positions_by_ticker)
    initial_holdings_usd = {t: pos.market_value for t, pos in positions_by_ticker.items()}
    before_state = _snapshot_state(
        profile=profile,
        solvency=solvency,
        liquid_cash_idr=profile.liquid_cash_idr,
        broker_cash_usd=valuation.cash_usd,
        holdings_by_ticker_usd=initial_holdings_usd,
        ticker_to_bucket=ticker_to_bucket,
    )

    notes: list[str] = []
    sell_instructions: list[TradeInstruction] = []
    buy_instructions: list[TradeInstruction] = []
    hold_instructions: list[TradeInstruction] = []

    # ======================================================================= #
    # PHASE 0: SOLVENCY GATE & EMERGENCY RUNWAY RECALL
    # ======================================================================= #
    if solvency.runway_breach:
        deficit_usd = solvency.runway_deficit_usd
        broker_cash_swept_usd = min(deficit_usd, valuation.cash_usd)
        remaining_usd_needed = max(0.0, deficit_usd - broker_cash_swept_usd)
        notes.append(
            f"RUNWAY_BREACH circuit breaker active: recalling ${deficit_usd:,.2f} "
            f"(Rp {solvency.runway_deficit_idr:,.0f}) to restore Bucket 1 Operational Runway."
        )

        ranked_positions: list[tuple[float, int, str, PositionValuation]] = []
        for ticker, pos in positions_by_ticker.items():
            mid_px = prices.get(ticker) or pos.price
            if not mid_px or mid_px <= 0:
                continue
            ac = pos.asset_class or AssetClass(registry.get(ticker, {}).get("asset_class", "US_EQUITY"))
            fric_pct = one_way_liquidation_friction_pct(ac, prof)
            prio = LIQUIDITY_RECALL_PRIORITY.get(ticker, 50)
            ranked_positions.append((fric_pct, prio, ticker, pos))

        ranked_positions.sort(key=lambda item: (item[0], item[1], item[2]))
        post_holdings_usd = dict(initial_holdings_usd)

        for fric_pct, _, ticker, pos in ranked_positions:
            b = ticker_to_bucket.get(ticker)
            bucket_label = b.value if b else "Legacy Treasury Holding"
            if ticker.upper() == "RDPU":
                alt_label = "Legacy Indonesian Money Market Fund (RDPU • Sell-Only Liquidation)"
            else:
                alt_label = TRANSLATION_TABLE[b]["id_ticket_alt"] if b else "-"
            ac = pos.asset_class or AssetClass(registry.get(ticker, {}).get("asset_class", "US_EQUITY"))
            mid_px = float(prices.get(ticker) or pos.price or 0.0)

            if remaining_usd_needed <= EPS:
                hold_instructions.append(
                    _make_trade_instruction(
                        action="HOLD",
                        asset=bucket_label,
                        ticker=ticker,
                        asset_class=ac,
                        units=pos.units,
                        total_value=pos.market_value,
                        fx_rate=fx,
                        registry=registry,
                        mid_price=mid_px,
                        pluang_alt=alt_label,
                        note="Retained — lower-friction assets satisfied Emergency Runway Recall.",
                        recheck_days=spot_pol.recheck_days,
                        broker_profile=prof,
                    )
                )
                continue

            full_sell = calculate_net_execution("SELL", ac, mid_px, units=pos.units, broker_profile=prof)
            _, sched = resolve_fee_schedule(ac, "SELL", prof)
            net_per_unit = full_sell.exec_price * max(1e-9, (1.0 - sched.total_fee_pct))

            if full_sell.net_value <= remaining_usd_needed or (full_sell.net_value - remaining_usd_needed) < DUST_USD:
                units_to_sell = pos.units
            elif ac == AssetClass.IDX_EQUITY and pos.units >= 100.0:
                lots_needed = math.ceil((remaining_usd_needed / net_per_unit) / 100.0)
                lot_units = float(max(1, lots_needed) * 100)
                units_to_sell = pos.units if (lot_units >= pos.units or (pos.units - lot_units) < 100.0) else lot_units
            else:
                precision = UNIT_PRECISION.get(ac, 6)
                raw_units = remaining_usd_needed / net_per_unit
                step = 10 ** (-precision)
                units_to_sell = min(pos.units, round(raw_units + step, precision))

            exec_res = calculate_net_execution("SELL", ac, mid_px, units=units_to_sell, broker_profile=prof)
            pct_sold = (units_to_sell / pos.units * 100.0) if pos.units > 0 else 100.0
            sell_instructions.append(
                _make_trade_instruction(
                    action="SELL",
                    asset=bucket_label,
                    ticker=ticker,
                    asset_class=ac,
                    units=units_to_sell,
                    total_value=exec_res.gross_value,
                    fx_rate=fx,
                    registry=registry,
                    est_fee=exec_res.fee_usd,
                    tax_ppn_usd=exec_res.tax_ppn_usd,
                    tax_pph_usd=exec_res.tax_pph_usd,
                    exchange_fee_usd=exec_res.exchange_fee_usd,
                    spread_cost_usd=exec_res.spread_cost_usd,
                    net_value=exec_res.net_value,
                    mid_price=exec_res.mid_price,
                    exec_price=exec_res.exec_price,
                    pct_of_position=pct_sold,
                    pluang_alt=alt_label,
                    tax_regime_note=exec_res.tax_regime_note,
                    note=f"EMERGENCY RECALL ({fric_pct:.2f}% friction rank) -> restores Bucket 1 IDR runway",
                    is_emergency_recall=True,
                    recheck_days=spot_pol.recheck_days,
                    broker_profile=prof,
                )
            )
            remaining_usd_needed = max(0.0, remaining_usd_needed - exec_res.net_value)
            leftover_units = max(0.0, pos.units - units_to_sell)
            post_holdings_usd[ticker] = leftover_units * mid_px

        total_recalled_usd = broker_cash_swept_usd + sum(i.net_value for i in sell_instructions)
        idr_delta = round(min(solvency.runway_deficit_idr, total_recalled_usd * fx), 2)
        recalled_to_idr_usd = idr_delta / fx
        post_broker_cash_usd = max(
            0.0,
            valuation.cash_usd
            - broker_cash_swept_usd
            + sum(i.net_value for i in sell_instructions)
            - max(0.0, recalled_to_idr_usd - broker_cash_swept_usd),
        )

        fee_summary = _summarize_fees(
            sell_instructions,
            fx_rate=fx,
            est_benefit_usd=recalled_to_idr_usd,
            ev_gate_passed=True,
            anti_churn_status="BYPASSED_EMERGENCY",
            ev_badge_text="EMERGENCY RECALL • Solvency Override Active",
            broker_profile=prof,
            min_ev_mult=spot_pol.ev_friction_multiplier,
        )
        after_state = _snapshot_state(
            profile=profile,
            solvency=solvency,
            liquid_cash_idr=profile.liquid_cash_idr + idr_delta,
            broker_cash_usd=post_broker_cash_usd,
            holdings_by_ticker_usd=post_holdings_usd,
            ticker_to_bucket=ticker_to_bucket,
        )
        ordered = sell_instructions + hold_instructions
        return RebalanceOutcome(
            mode="EMERGENCY_RECALL",
            instructions=ordered,
            fee_summary=fee_summary,
            before_state=before_state,
            after_state=after_state,
            idr_cash_delta=idr_delta,
            notes=notes,
        )

    # ======================================================================= #
    # PHASE 1: OVERWEIGHT SELLS + PRIMARY -> ALT/OWNED CASCADE + CRYPTO CAP
    # ======================================================================= #
    deployable_usd = solvency.total_deployable_usd
    band_usd = max(spot_pol.no_trade_band_pct * deployable_usd, MIN_TRADE_USD)

    current_bucket_values: dict[Bucket, float] = {b: 0.0 for b in Bucket}
    unmapped_tickers: list[str] = []
    for ticker, pos in positions_by_ticker.items():
        b = ticker_to_bucket.get(ticker)
        if b is not None:
            current_bucket_values[b] += pos.market_value
        else:
            unmapped_tickers.append(ticker)

    remaining_units_by_ticker: dict[str, float] = {t: pos.units for t, pos in positions_by_ticker.items()}
    owned_ticker_set = set(positions_by_ticker.keys())
    desired_buys: list[tuple[Bucket, float, float]] = []
    pending_holds: list[TradeInstruction] = []

    for bucket in Bucket:
        target_pct = allocation_plan.target_allocations.get(bucket, 0.0)
        target_val = deployable_usd * (target_pct / 100.0)
        curr_val = current_bucket_values[bucket]
        diff = target_val - curr_val

        # Skip inactive sleeves (0% target and $0 held) so output has zero empty clutter rows
        if target_pct <= EPS and curr_val <= EPS:
            continue

        primary_ticker = TRANSLATION_TABLE[bucket]["primary"].upper()
        alt_display = TRANSLATION_TABLE[bucket]["id_ticket_alt"]

        if abs(diff) < band_usd:
            # Emit HOLD only for actually owned holdings in this sleeve (zero 0-unit ghost rows)
            for owned_tk, pos in positions_by_ticker.items():
                if ticker_to_bucket.get(owned_tk) == bucket and remaining_units_by_ticker.get(owned_tk, 0.0) > EPS:
                    rem_u = remaining_units_by_ticker[owned_tk]
                    px_u = prices.get(owned_tk) or pos.price or pos.avg_cost
                    ac_u = pos.asset_class or AssetClass(registry.get(owned_tk, {}).get("asset_class", "US_EQUITY"))
                    pending_holds.append(
                        _make_trade_instruction(
                            action="HOLD",
                            asset=bucket.value,
                            ticker=owned_tk,
                            asset_class=ac_u,
                            units=rem_u,
                            total_value=rem_u * px_u,
                            fx_rate=fx,
                            registry=registry,
                            mid_price=px_u,
                            pct_of_position=target_pct,
                            pluang_alt=alt_display,
                            note=f"Drift ${abs(diff):,.2f} within no-trade band (${band_usd:,.2f}).",
                            recheck_days=spot_pol.recheck_days,
                            broker_profile=prof,
                        )
                    )
            continue

        if diff > 0:
            desired_buys.append((bucket, diff, target_pct))
        else:
            sell_needed_usd = abs(diff)
            candidates = _candidates_for_bucket(
                bucket, registry, ticker_to_bucket, owned_tickers=owned_ticker_set
            )
            sold_any = False

            for idx, cand in enumerate(candidates):
                if sell_needed_usd <= EPS:
                    break
                avail_units = remaining_units_by_ticker.get(cand, 0.0)
                pos_c = positions_by_ticker.get(cand)
                mid_px = prices.get(cand) or (pos_c.price if pos_c else None)
                if avail_units <= EPS or not mid_px or mid_px <= 0:
                    continue

                ac = (pos_c.asset_class if pos_c and pos_c.asset_class else None) or AssetClass(
                    registry.get(cand, {}).get("asset_class", "US_EQUITY")
                )
                full_test = calculate_net_execution("SELL", ac, mid_px, units=avail_units, broker_profile=prof)
                max_gross = full_test.gross_value

                if sell_needed_usd >= max_gross or (max_gross - sell_needed_usd) < DUST_USD:
                    units_to_sell = avail_units
                    action_detail = "full position (dust-guarded)"
                elif ac == AssetClass.IDX_EQUITY and avail_units >= 100.0:
                    raw_lots = round(sell_needed_usd / (full_test.exec_price * 100.0))
                    lot_units = float(max(1, raw_lots) * 100)
                    if lot_units >= avail_units or (avail_units - lot_units) < 100.0:
                        units_to_sell = avail_units
                        action_detail = "full IDX lot position"
                    else:
                        units_to_sell = lot_units
                        action_detail = f"to hit {target_pct:.1f}% sleeve target (100-sh lots)"
                else:
                    precision = UNIT_PRECISION.get(ac, 6)
                    units_to_sell = min(avail_units, round(sell_needed_usd / full_test.exec_price, precision))
                    action_detail = f"to hit {target_pct:.1f}% sleeve target"

                if units_to_sell <= EPS:
                    continue

                exec_res = calculate_net_execution("SELL", ac, mid_px, units=units_to_sell, broker_profile=prof)
                pct_pos = (units_to_sell / avail_units * 100.0) if avail_units > 0 else 100.0
                cascade_tag = f" [alt-ticker cascade after {primary_ticker}]" if idx > 0 else ""

                sell_instructions.append(
                    _make_trade_instruction(
                        action="SELL",
                        asset=bucket.value,
                        ticker=cand,
                        asset_class=ac,
                        units=units_to_sell,
                        total_value=exec_res.gross_value,
                        fx_rate=fx,
                        registry=registry,
                        est_fee=exec_res.fee_usd,
                        tax_ppn_usd=exec_res.tax_ppn_usd,
                        tax_pph_usd=exec_res.tax_pph_usd,
                        exchange_fee_usd=exec_res.exchange_fee_usd,
                        spread_cost_usd=exec_res.spread_cost_usd,
                        net_value=exec_res.net_value,
                        mid_price=exec_res.mid_price,
                        exec_price=exec_res.exec_price,
                        pct_of_position=pct_pos,
                        pluang_alt=alt_display,
                        tax_regime_note=exec_res.tax_regime_note,
                        note=f"Trimming overweight sleeve {action_detail}{cascade_tag}",
                        recheck_days=spot_pol.recheck_days,
                        broker_profile=prof,
                    )
                )
                remaining_units_by_ticker[cand] = max(0.0, avail_units - units_to_sell)
                sell_needed_usd = max(0.0, sell_needed_usd - exec_res.gross_value)
                sold_any = True

            if not sold_any:
                for owned_tk, pos in positions_by_ticker.items():
                    if ticker_to_bucket.get(owned_tk) == bucket and remaining_units_by_ticker.get(owned_tk, 0.0) > EPS:
                        rem_u = remaining_units_by_ticker[owned_tk]
                        px_u = prices.get(owned_tk) or pos.price or pos.avg_cost
                        ac_u = pos.asset_class or AssetClass(registry.get(owned_tk, {}).get("asset_class", "US_EQUITY"))
                        pending_holds.append(
                            _make_trade_instruction(
                                action="HOLD",
                                asset=bucket.value,
                                ticker=owned_tk,
                                asset_class=ac_u,
                                units=rem_u,
                                total_value=rem_u * px_u,
                                fx_rate=fx,
                                registry=registry,
                                mid_price=px_u,
                                pluang_alt=alt_display,
                                note=f"No tradable price/balance available to trim {owned_tk} in {bucket.value}.",
                                recheck_days=spot_pol.recheck_days,
                                broker_profile=prof,
                            )
                        )

    # Enforce strict Crypto Sleeve Cap across ALL owned spot crypto holdings (excluding stablecoins & PAXG)
    crypto_tickers = [
        t
        for t, rem_u in remaining_units_by_ticker.items()
        if rem_u > EPS
        and t not in ("USDT", "USDC", "PAXG")
        and (
            (positions_by_ticker.get(t) and positions_by_ticker[t].asset_class == AssetClass.CRYPTO)
            or registry.get(t, {}).get("asset_class") == AssetClass.CRYPTO.value
        )
    ]
    remaining_crypto_usd = sum(
        remaining_units_by_ticker[t]
        * (prices.get(t) or (positions_by_ticker[t].price if t in positions_by_ticker else 0.0) or 0.0)
        for t in crypto_tickers
    )
    crypto_over_threshold = 0.01 if allocation_plan.crypto_cap_usd <= EPS else MIN_TRADE_USD
    if remaining_crypto_usd > allocation_plan.crypto_cap_usd + crypto_over_threshold:
        excess_crypto_usd = remaining_crypto_usd - allocation_plan.crypto_cap_usd
        for ct in crypto_tickers:
            if excess_crypto_usd <= EPS:
                break
            avail_u = remaining_units_by_ticker[ct]
            pos_ct = positions_by_ticker.get(ct)
            mid_px = prices.get(ct) or (pos_ct.price if pos_ct else 0.0) or 0.0
            if avail_u <= EPS or mid_px <= 0:
                continue
            full_test = calculate_net_execution("SELL", AssetClass.CRYPTO, mid_px, units=avail_u, broker_profile=prof)
            if excess_crypto_usd >= full_test.gross_value or (full_test.gross_value - excess_crypto_usd) < DUST_USD:
                u_sell = avail_u
            else:
                u_sell = min(avail_u, round(excess_crypto_usd / full_test.exec_price, UNIT_PRECISION[AssetClass.CRYPTO]))
            if u_sell <= EPS:
                continue
            exec_res = calculate_net_execution("SELL", AssetClass.CRYPTO, mid_px, units=u_sell, broker_profile=prof)
            merged = False
            for idx_s, existing in enumerate(sell_instructions):
                if existing.pluang_ticker == ct:
                    combined_units = round(existing.units + u_sell, UNIT_PRECISION[AssetClass.CRYPTO])
                    orig_units = positions_by_ticker[ct].units
                    comb_res = calculate_net_execution(
                        "SELL", AssetClass.CRYPTO, mid_px, units=combined_units, broker_profile=prof
                    )
                    sell_instructions[idx_s] = _make_trade_instruction(
                        action="SELL",
                        asset=existing.asset,
                        ticker=ct,
                        asset_class=AssetClass.CRYPTO,
                        units=combined_units,
                        total_value=comb_res.gross_value,
                        fx_rate=fx,
                        registry=registry,
                        est_fee=comb_res.fee_usd,
                        tax_ppn_usd=comb_res.tax_ppn_usd,
                        tax_pph_usd=comb_res.tax_pph_usd,
                        exchange_fee_usd=comb_res.exchange_fee_usd,
                        spread_cost_usd=comb_res.spread_cost_usd,
                        net_value=comb_res.net_value,
                        mid_price=comb_res.mid_price,
                        exec_price=comb_res.exec_price,
                        pct_of_position=(combined_units / orig_units * 100.0) if orig_units > 0 else 100.0,
                        pluang_alt=existing.pluang_alt,
                        tax_regime_note=comb_res.tax_regime_note,
                        note=f"{existing.note} + enforced Bucket 3 crypto cap (${allocation_plan.crypto_cap_usd:,.2f})",
                        recheck_days=spot_pol.recheck_days,
                        broker_profile=prof,
                    )
                    merged = True
                    break
            if not merged:
                orig_units = positions_by_ticker[ct].units
                sell_instructions.append(
                    _make_trade_instruction(
                        action="SELL",
                        asset=Bucket.CRYPTO.value,
                        ticker=ct,
                        asset_class=AssetClass.CRYPTO,
                        units=u_sell,
                        total_value=exec_res.gross_value,
                        fx_rate=fx,
                        registry=registry,
                        est_fee=exec_res.fee_usd,
                        tax_ppn_usd=exec_res.tax_ppn_usd,
                        tax_pph_usd=exec_res.tax_pph_usd,
                        exchange_fee_usd=exec_res.exchange_fee_usd,
                        spread_cost_usd=exec_res.spread_cost_usd,
                        net_value=exec_res.net_value,
                        mid_price=exec_res.mid_price,
                        exec_price=exec_res.exec_price,
                        pct_of_position=(u_sell / orig_units * 100.0) if orig_units > 0 else 100.0,
                        pluang_alt=TRANSLATION_TABLE[Bucket.CRYPTO]["id_ticket_alt"],
                        tax_regime_note=exec_res.tax_regime_note,
                        note=f"Trimming crypto exposure to Bucket 3 cap (${allocation_plan.crypto_cap_usd:,.2f})",
                        recheck_days=spot_pol.recheck_days,
                        broker_profile=prof,
                    )
                )
            remaining_units_by_ticker[ct] = max(0.0, avail_u - u_sell)
            excess_crypto_usd = max(0.0, excess_crypto_usd - exec_res.gross_value)

    # ======================================================================= #
    # PHASE 2: CASH POOL & PRO-RATA SCALED GLOBAL NON-IDR BUY ORDERS
    # ======================================================================= #
    existing_investable_cash_usd = valuation.cash_usd + solvency.deployable_from_idr_usd
    net_sell_proceeds_usd = sum(ins.net_value for ins in sell_instructions)
    available_cash_usd = max(0.0, existing_investable_cash_usd + net_sell_proceeds_usd)

    valid_buys: list[tuple[Bucket, float, float]] = []
    for bucket, raw_buy_usd, target_pct in desired_buys:
        prim = TRANSLATION_TABLE[bucket]["primary"].upper()
        # Hard Non-IDR Rule: NEVER generate BUY orders for legacy domestic assets (e.g. RDPU)
        if registry.get(prim, {}).get("legacy_liquidation_only", False):
            notes.append(f"Blocked BUY on legacy domestic asset {prim} (Bucket 2/3 strictly non-IDR).")
            continue
        # Clamp crypto buy strictly to remaining crypto_cap_usd headroom
        if bucket == Bucket.CRYPTO or registry.get(prim, {}).get("asset_class") == AssetClass.CRYPTO.value:
            curr_crypto_rem = sum(
                remaining_units_by_ticker.get(t, 0.0)
                * (prices.get(t) or (positions_by_ticker[t].price if t in positions_by_ticker else 0.0) or 0.0)
                for t in crypto_tickers
            )
            headroom = max(0.0, allocation_plan.crypto_cap_usd - curr_crypto_rem)
            raw_buy_usd = min(raw_buy_usd, headroom)
            if raw_buy_usd < MIN_ORDER_USD:
                continue

        px = prices.get(prim)
        if not px or px <= 0:
            notes.append(f"Price unavailable for {prim}; skipping BUY.")
        else:
            valid_buys.append((bucket, raw_buy_usd, target_pct))

    total_desired_buy_usd = sum(item[1] for item in valid_buys)
    scale = 1.0
    if total_desired_buy_usd > available_cash_usd + EPS:
        scale = (available_cash_usd / total_desired_buy_usd) if total_desired_buy_usd > 0 else 0.0
        notes.append(
            f"Scaled BUY allocations pro-rata by {scale * 100:.1f}% to fit available cash pool (${available_cash_usd:,.2f})."
        )

    is_pluang_manual = prof in (BrokerProfile.PLUANG, BrokerProfile.MANUAL_TICKET)
    spent_usd = 0.0
    for bucket, raw_buy_usd, target_pct in valid_buys:
        scaled_buy_usd = min(raw_buy_usd * scale, max(0.0, available_cash_usd - spent_usd))
        if scaled_buy_usd < MIN_ORDER_USD:
            continue

        prim = TRANSLATION_TABLE[bucket]["primary"].upper()
        alt_display = TRANSLATION_TABLE[bucket]["id_ticket_alt"]
        ac = AssetClass(registry.get(prim, {}).get("asset_class", "US_EQUITY"))
        mid_px = prices[prim]

        exec_res = calculate_net_execution("BUY", ac, mid_px, gross_cash=scaled_buy_usd, broker_profile=prof)
        precision = UNIT_PRECISION.get(ac, 6)
        rounded_units = round(exec_res.units, precision)
        if rounded_units <= 0:
            continue

        # Whole-share bracket rounding applies only to native-bracket brokers (Pluang supports fractional US ETFs)
        supports_bracket = bool(registry.get(prim, {}).get("supports_bracket", False))
        if supports_bracket and (not is_pluang_manual) and math.floor(rounded_units) >= 1:
            whole_units = float(math.floor(rounded_units))
            _, sched_b = resolve_fee_schedule(ac, "BUY", prof)
            whole_gross = min(
                scaled_buy_usd,
                round(whole_units * exec_res.exec_price * (1.0 + sched_b.total_fee_pct), 4),
            )
            exec_res = calculate_net_execution("BUY", ac, mid_px, gross_cash=whole_gross, broker_profile=prof)
            rounded_units = whole_units
            scaled_buy_usd = whole_gross

        scale_tag = f" (pro-rata {scale * 100:.0f}%)" if scale < 0.999 else ""
        dur_val, dur_warn = _duration_meta(prim, registry)
        dur_tag = f" [Duration {dur_val:.1f}y]" if dur_warn else ""
        buy_instructions.append(
            _make_trade_instruction(
                action="BUY",
                asset=bucket.value,
                ticker=prim,
                asset_class=ac,
                units=rounded_units,
                total_value=scaled_buy_usd,
                fx_rate=fx,
                registry=registry,
                est_fee=exec_res.fee_usd,
                tax_ppn_usd=exec_res.tax_ppn_usd,
                tax_pph_usd=exec_res.tax_pph_usd,
                exchange_fee_usd=exec_res.exchange_fee_usd,
                spread_cost_usd=exec_res.spread_cost_usd,
                net_value=exec_res.net_value,
                mid_price=exec_res.mid_price,
                exec_price=exec_res.exec_price,
                pct_of_position=target_pct,
                pluang_alt=alt_display,
                tax_regime_note=exec_res.tax_regime_note,
                note=f"Deploying excess surplus to hit {target_pct:.1f}% target{scale_tag}{dur_tag}",
                max_position_drawdown_pct=profile.effective_max_drawdown_pct(),
                recheck_days=spot_pol.recheck_days,
                broker_profile=prof,
            )
        )
        spent_usd += scaled_buy_usd

    for ticker in unmapped_tickers:
        pos = positions_by_ticker[ticker]
        pending_holds.append(
            _make_trade_instruction(
                action="HOLD",
                asset="Unmapped",
                ticker=ticker,
                asset_class=pos.asset_class,
                units=pos.units,
                total_value=pos.market_value,
                fx_rate=fx,
                registry=registry,
                mid_price=pos.price,
                note="Unmapped asset retained.",
                recheck_days=spot_pol.recheck_days,
                broker_profile=prof,
            )
        )

    # ======================================================================= #
    # PHASE 3: NO-CHURN EXPECTED VALUE (EV) GATE (SCALED BY recheck_days)
    # ======================================================================= #
    total_buy_spend_usd = sum(i.total_value for i in buy_instructions)
    cash_after_sells_usd = valuation.cash_usd + net_sell_proceeds_usd
    if total_buy_spend_usd <= cash_after_sells_usd + EPS:
        idr_converted_usd = 0.0
        post_broker_cash_usd = cash_after_sells_usd - total_buy_spend_usd
    else:
        idr_converted_usd = min(solvency.deployable_from_idr_usd, total_buy_spend_usd - cash_after_sells_usd)
        post_broker_cash_usd = max(0.0, cash_after_sells_usd + idr_converted_usd - total_buy_spend_usd)
    fx_conv_fee = round(idr_converted_usd * get_fx_conversion_fee_pct(prof), 4)

    active_trades = sell_instructions + buy_instructions
    if active_trades:
        reallocated_notional_usd = max(
            sum(i.total_value for i in buy_instructions),
            sum(i.total_value for i in sell_instructions),
        )
        base_edge = REGIME_EXPECTED_EDGE_PCT.get(allocation_plan.macro_regime, 0.01)
        conviction_factor = max(0.35, allocation_plan.conviction_score)
        est_benefit_usd = round(
            reallocated_notional_usd * base_edge * solvency.fx_vulnerability_multiplier * conviction_factor,
            4,
        )
        eff_ev_mult = spot_pol.ev_friction_multiplier
        fee_preview = _summarize_fees(
            active_trades,
            fx_rate=fx,
            est_benefit_usd=est_benefit_usd,
            ev_gate_passed=True,
            anti_churn_status="PASSED",
            ev_badge_text="",
            broker_profile=prof,
            min_ev_mult=eff_ev_mult,
            fx_conversion_fee_usd=fx_conv_fee,
        )
        required_benefit_usd = eff_ev_mult * fee_preview.est_round_trip_friction_usd
        is_pure_idle_cash_sweep = (
            len(sell_instructions) == 0
            and len(buy_instructions) > 0
            and len(positions_by_ticker) == 0
        )

        if not is_pure_idle_cash_sweep and fee_preview.est_round_trip_friction_usd > 0 and est_benefit_usd < required_benefit_usd:
            ev_note = (
                f"EV Gate HOLD: est. hedge benefit ${est_benefit_usd:,.2f} < "
                f"{eff_ev_mult:.2f}x round-trip friction (${required_benefit_usd:,.2f}; "
                f"ratio {fee_preview.ev_ratio:.2f}x, recheck_days={spot_pol.recheck_days})."
            )
            notes.append(ev_note)
            owned_holds: list[TradeInstruction] = []
            for owned_tk, pos in positions_by_ticker.items():
                if pos.units <= EPS and pos.market_value <= EPS:
                    continue
                b_owned = ticker_to_bucket.get(owned_tk)
                b_label = b_owned.value if b_owned else "Current Holding"
                alt_lbl = TRANSLATION_TABLE[b_owned]["id_ticket_alt"] if b_owned else "-"
                px_u = prices.get(owned_tk) or pos.price or pos.avg_cost
                ac_u = pos.asset_class or AssetClass(registry.get(owned_tk, {}).get("asset_class", "US_EQUITY"))
                owned_holds.append(
                    _make_trade_instruction(
                        action="HOLD",
                        asset=b_label,
                        ticker=owned_tk,
                        asset_class=ac_u,
                        units=pos.units,
                        total_value=pos.market_value,
                        fx_rate=fx,
                        registry=registry,
                        mid_price=px_u,
                        pluang_alt=alt_lbl,
                        note=ev_note,
                        recheck_days=spot_pol.recheck_days,
                        broker_profile=prof,
                    )
                )
            fee_summary = FeeSummary(
                est_round_trip_friction_usd=fee_preview.est_round_trip_friction_usd,
                est_hedge_benefit_usd=est_benefit_usd,
                ev_ratio=fee_preview.ev_ratio,
                ev_gate_passed=False,
                anti_churn_status="HOLD_TRIGGERED",
                ev_badge_text=HOLD_BADGE_TEXT,
                tax_regime_summary=fee_preview.tax_regime_summary,
            )
            return RebalanceOutcome(
                mode="HOLD_NO_ACTION",
                instructions=owned_holds,
                fee_summary=fee_summary,
                before_state=before_state,
                after_state=before_state,
                idr_cash_delta=0.0,
                notes=notes,
            )

        hold_instructions = pending_holds
        fee_summary = fee_preview
    else:
        hold_instructions = pending_holds
        fee_summary = FeeSummary(
            ev_ratio=0.0,
            ev_gate_passed=False,
            anti_churn_status="HOLD_TRIGGERED",
            ev_badge_text=HOLD_BADGE_TEXT,
        )

    # ======================================================================= #
    # PHASE 4: STRICT OUTPUT ORDERING (SELL -> BUY -> HOLD) & AFTER-STATE
    # ======================================================================= #
    ordered = sell_instructions + buy_instructions + hold_instructions
    if not sell_instructions and not buy_instructions:
        return RebalanceOutcome(
            mode="HOLD_NO_ACTION",
            instructions=ordered,
            fee_summary=FeeSummary(
                ev_ratio=fee_summary.ev_ratio,
                ev_gate_passed=False,
                anti_churn_status="HOLD_TRIGGERED",
                ev_badge_text=HOLD_BADGE_TEXT,
                tax_regime_summary=fee_summary.tax_regime_summary,
            ),
            before_state=before_state,
            after_state=before_state,
            idr_cash_delta=0.0,
            notes=notes or ["Portfolio weights already aligned within anti-churn friction bands."],
        )

    post_holdings_usd: dict[str, float] = {
        t: rem_u * (prices.get(t) or positions_by_ticker[t].price or 0.0)
        for t, rem_u in remaining_units_by_ticker.items()
        if rem_u > EPS
    }
    for b_ins in buy_instructions:
        t = b_ins.pluang_ticker.upper()
        post_holdings_usd[t] = post_holdings_usd.get(t, 0.0) + b_ins.net_value

    idr_delta = -round(idr_converted_usd * fx, 2)
    post_liquid_idr = max(solvency.bucket_1_floor_idr, round(profile.liquid_cash_idr + idr_delta, 2))
    after_state = _snapshot_state(
        profile=profile,
        solvency=solvency,
        liquid_cash_idr=post_liquid_idr,
        broker_cash_usd=post_broker_cash_usd,
        holdings_by_ticker_usd=post_holdings_usd,
        ticker_to_bucket=ticker_to_bucket,
    )

    return RebalanceOutcome(
        mode="PROACTIVE_HEDGE",
        instructions=ordered,
        fee_summary=fee_summary,
        before_state=before_state,
        after_state=after_state,
        idr_cash_delta=idr_delta,
        notes=notes,
    )


def _summarize_fees(
    trades: list[TradeInstruction],
    *,
    fx_rate: float,
    est_benefit_usd: float,
    ev_gate_passed: bool,
    anti_churn_status: str,
    ev_badge_text: str,
    broker_profile: BrokerProfile,
    min_ev_mult: float = EV_FRICTION_MULTIPLIER,
    fx_conversion_fee_usd: float = 0.0,
) -> FeeSummary:
    ppn = round(sum(i.tax_ppn_usd for i in trades), 4)
    pph = round(sum(i.tax_pph_usd for i in trades), 4)
    exch = round(sum(i.exchange_fee_usd for i in trades), 4)
    spread = round(sum(i.spread_cost_usd for i in trades), 4)
    fx_conv = round(sum(i.fx_conversion_fee_usd for i in trades) + fx_conversion_fee_usd, 4)
    one_way = round(sum(i.est_fee + i.spread_cost_usd for i in trades) + fx_conversion_fee_usd, 4)

    rt_legs = [
        i.total_value * (round_trip_cost_pct(i.asset_class, broker_profile) / 100.0)
        for i in trades
        if i.asset_class is not None
    ]
    est_rt = round(max(one_way * 1.6, sum(rt_legs) * 0.65), 4) if rt_legs else round(one_way * 2.0, 4)
    ratio = round(est_benefit_usd / est_rt, 2) if est_rt > 0 else 99.0
    badge = ev_badge_text or f"EV Ratio: {ratio:.2f}x (Min {min_ev_mult:.2f}x)"

    return FeeSummary(
        total_tax_ppn_usd=ppn,
        total_tax_pph_usd=pph,
        total_exchange_fee_usd=exch,
        total_spread_cost_usd=spread,
        total_fx_conversion_fee_usd=fx_conv,
        total_one_way_friction_usd=one_way,
        total_one_way_friction_idr=round(one_way * fx_rate, 2),
        est_round_trip_friction_usd=est_rt,
        est_hedge_benefit_usd=round(est_benefit_usd, 4),
        ev_ratio=ratio,
        ev_gate_passed=ev_gate_passed,
        anti_churn_status=anti_churn_status,  # type: ignore[arg-type]
        ev_badge_text=badge,
        tax_regime_summary=f"{broker_profile.value} | PMK No. 50 Tahun 2025 (Crypto: 0% PPN, 0.21% PPh 22 Final)",
    )


def generate_rebalance_instructions(
    valuation: Valuation,
    analyst_output: AnalystOutput,
    registry: dict[str, dict[str, Any]],
    prices: dict[str, float],
    profile: Optional[UMKMProfile] = None,
    solvency: Optional[SolvencyAssessment] = None,
    broker_profile: Optional[Union[BrokerProfile, str]] = None,
) -> list[TradeInstruction]:
    from app.models import Portfolio
    from app.solvency import assess_solvency

    fx = valuation.usdidr or prices.get("IDR=X") or DEFAULT_FALLBACK_USDIDR
    if profile is None:
        profile = UMKMProfile(
            profile_id="cli-default",
            business_name="Synthetic UMKM CLI Profile",
            sector="General Commerce",
            liquid_cash_idr=125_000_000.0,
            monthly_opex_idr=45_000_000.0,
            payables_30d_idr=20_000_000.0,
            revenue_stddev_idr=10_000_000.0,
            imported_cogs_pct=40.0,
        )
    if solvency is None:
        dummy_port = Portfolio(cash_usd=valuation.cash_usd, cash_idr=valuation.cash_idr)
        solvency = assess_solvency(profile, dummy_port, valuation, usd_idr_rate=fx)

    plan = AllocationPlan(
        macro_regime=analyst_output.macro_regime,
        conviction_score=analyst_output.conviction_score,
        target_allocations=dict(analyst_output.target_allocations),
        cash_reserve_pct=analyst_output.cash_pct,
        bucket_2_share_pct=0.0,
        bucket_3_share_pct=100.0,
        crypto_cap_usd=solvency.crypto_cap_usd,
        crypto_cap_pct_of_deployable=15.0,
        rationale=analyst_output.rationale,
    )
    outcome = generate_rebalance_outcome(
        profile=profile,
        solvency=solvency,
        valuation=valuation,
        allocation_plan=plan,
        registry=registry,
        prices=prices,
        broker_profile=broker_profile,
    )
    return outcome.instructions
