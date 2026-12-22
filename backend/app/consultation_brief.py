"""
CFO Executive Consultation Brief builder for UMKM Solvency-First Treasury Copilot.

Produces a copy-paste-ready 5-section brief strictly from the current run's deterministic
tool outputs. A deterministic template is always built first (guaranteed fallback);
when live, `gemini-3.5-flash-lite` may refine readability and is rejected if it invents numbers.
"""
from __future__ import annotations

import json
import logging
import os
import re
from typing import Any

from app.spot_policy import compute_spot_policy

log = logging.getLogger("consultation_brief")

BRIEF_SYSTEM_PROMPT = """You write an executive 'CFO Treasury & Macro Decision Brief' for an Indonesian UMKM owner or finance admin reviewing a Human-in-the-Loop (HITL) treasury proposal.
Rules:
- Use ONLY the numbers present in FACTS and TEMPLATE below. Never invent, estimate, or alter any figure.
- Keep exactly five numbered sections in order:
  1. 3-Bucket Solvency & Portfolio Snapshot
  2. Macro & FX Data Summary (LIVE vs CACHED)
  3. Regime, Horizon (recheck_days) & Allocation Logic
  4. Friction, Tax (PMK 50/2025) & EV Gate Reasoning
  5. Proposed Manual Ticket (Pluang OJK Reference) & CFO Review Checklist
- Keep formatting concise with plain bullet lines. No greeting, no closing fluff.
"""


def _f(x: Any, nd: int = 2) -> str:
    try:
        return f"{float(x):,.{nd}f}"
    except (TypeError, ValueError):
        return "n/a"


def _flag(dp: Any) -> str:
    if dp is None or not getattr(dp, "available", False):
        return "UNAVAILABLE"
    return "CACHED" if getattr(dp, "stale", False) else "LIVE"


def _v(dp: Any) -> dict[str, Any]:
    val = getattr(dp, "value", None) if dp is not None and getattr(dp, "available", False) else None
    return val if isinstance(val, dict) else {}


def _pct(x: Any, nd: int = 2, sign: bool = False) -> str:
    if x is None:
        return "n/a"
    try:
        return f"{float(x):{'+' if sign else ''}.{nd}f}%"
    except (TypeError, ValueError):
        return "n/a"


def build_cfo_facts(
    *,
    profile: Any,
    solvency: Any,
    valuation: Any,
    allocation_plan: Any,
    rebalance_outcome: Any,
    macro_snapshot: Any = None,
    recheck_days: int = 7,
) -> dict[str, Any]:
    """Assemble strictly grounded facts from the current run's deterministic outputs."""
    pol = compute_spot_policy(recheck_days)
    fx = float(solvency.usd_idr_rate)
    total_portfolio_usd = float(valuation.total_value) if valuation else 0.0

    holdings = []
    if valuation:
        for p in valuation.positions:
            if p.units <= 0 and p.market_value <= 0:
                continue
            holdings.append(
                {
                    "ticker": p.ticker,
                    "units": round(p.units, 6),
                    "value_usd": round(p.market_value, 2),
                    "value_idr": round(p.market_value * fx, 0),
                    "pct_of_portfolio": round((p.market_value / total_portfolio_usd) * 100.0, 2)
                    if total_portfolio_usd > 0
                    else 0.0,
                }
            )

    macro: dict[str, Any] = {}
    if macro_snapshot is not None:
        for name, dp in macro_snapshot.field_items():
            if name == "fed_press":
                continue
            macro[name] = {"flag": _flag(dp), "value": _v(dp)}

    fs = rebalance_outcome.fee_summary
    required = pol.ev_friction_multiplier * fs.est_round_trip_friction_usd
    instructions = [
        {
            "action": i.action,
            "ticker": i.pluang_ticker,
            "sleeve": i.asset,
            "order_type": i.order_type,
            "order_class": i.order_class,
            "units": i.units,
            "usd": round(i.total_value, 2),
            "idr": round(i.total_value_idr, 0),
            "limit": i.limit_price,
            "stop_loss": i.stop_loss_price,
            "take_profit": i.take_profit_price,
        }
        for i in rebalance_outcome.instructions
    ]

    return {
        "business_name": profile.business_name,
        "usd_idr_rate": fx,
        "liquid_cash_idr": float(profile.liquid_cash_idr),
        "bucket_1_floor_idr": float(solvency.bucket_1_floor_idr),
        "bucket_1_status": solvency.circuit_breaker_state,
        "runway_months": float(solvency.runway_months),
        "bucket_2_sweep_idr": float(solvency.bucket_2_target_idr),
        "bucket_3_total_usd_pool": float(solvency.bucket_3_total_usd_pool),
        "total_treasury_idr": float(solvency.total_treasury_idr),
        "total_portfolio_usd": round(total_portfolio_usd, 2),
        "recheck_days": pol.recheck_days,
        "holdings": holdings,
        "macro": macro,
        "regime": allocation_plan.macro_regime.value,
        "conviction_score": allocation_plan.conviction_score,
        "policy": {
            "ev_friction_multiplier": pol.ev_friction_multiplier,
            "no_trade_band_pct": pol.no_trade_band_pct,
            "prefer_market_entry": pol.prefer_market_entry,
            "crypto_cap_scale": pol.crypto_cap_scale,
        },
        "target_weights": {b.value: w for b, w in allocation_plan.target_allocations.items() if w > 0},
        "cash_reserve_pct": allocation_plan.cash_reserve_pct,
        "mode": rebalance_outcome.mode,
        "ev": {
            "est_hedge_benefit_usd": fs.est_hedge_benefit_usd,
            "one_way_friction_usd": fs.total_one_way_friction_usd,
            "fx_conversion_fee_usd": getattr(fs, "total_fx_conversion_fee_usd", 0.0),
            "round_trip_friction_usd": fs.est_round_trip_friction_usd,
            "ev_ratio": fs.ev_ratio,
            "required_hurdle_usd": round(required, 4),
            "anti_churn_status": fs.anti_churn_status,
        },
        "instructions": instructions,
        "notes": list(rebalance_outcome.notes),
    }


def build_template_brief(facts: dict[str, Any]) -> str:
    """Deterministic, guaranteed-accurate 5-section CFO brief."""
    fx = facts["usd_idr_rate"]
    m = facts["macro"]
    pol = facts["policy"]
    e = facts["ev"]
    lines: list[str] = [
        f"=== CFO TREASURY & MACRO DECISION BRIEF — {facts['business_name']} ===",
        "",
        "1. 3-BUCKET SOLVENCY & PORTFOLIO SNAPSHOT",
        f"- Status: {facts['bucket_1_status']} ({facts['runway_months']:.2f} mo runway) | Active FX: Rp {fx:,.2f}/USD",
        f"- Bucket 1 IDR Runway Floor (0% risk): Rp {facts['bucket_1_floor_idr']:,.0f} vs Hard Bank Cash: Rp {facts['liquid_cash_idr']:,.0f}",
        f"- Bucket 2 Cash Sweep: Rp {facts['bucket_2_sweep_idr']:,.0f} | Bucket 3 Swing Pool: ${facts['bucket_3_total_usd_pool']:,.2f}",
        f"- Total Treasury Value: Rp {facts['total_treasury_idr']:,.0f} (Global Portfolio: ${facts['total_portfolio_usd']:,.2f})",
    ]
    if facts["holdings"]:
        for h in facts["holdings"]:
            lines.append(
                f"- Holding {h['ticker']}: {h['units']:.6g} units | ${h['value_usd']:,.2f} (Rp {h['value_idr']:,.0f}; {h['pct_of_portfolio']:.1f}%)"
            )
    else:
        lines.append("- Global Holdings: none (100% cash)")

    bj = m.get("bi_jisdor", {})
    bjv = bj.get("value", {})
    ty = m.get("treasury_10y", {})
    tv = ty.get("value", {})
    cp = m.get("cpi", {})
    bp = m.get("bps_cpi_id", {})
    lines += [
        "",
        "2. MACRO & FX DATA SUMMARY (LIVE vs CACHED)",
        f"- BI JISDOR: Rp {_f(bjv.get('jisdor_usd_idr'), 0)} (30d {_pct(bjv.get('usd_idr_chg_30d_pct'), 2, True)}) | BI Rate {_pct(bjv.get('bi_rate_pct'))} [{bj.get('flag', 'UNAVAILABLE')}]",
        f"- US 10Y Yield: {_pct(tv.get('yield_pct'))} (1M {_f(tv.get('change_1m_bp'), 1)}bp) [{ty.get('flag', 'UNAVAILABLE')}]",
        f"- US CPI YoY: {_pct(cp.get('value', {}).get('yoy_pct'))} [{cp.get('flag', 'UNAVAILABLE')}] | Indonesia BPS IHK YoY: {_pct(bp.get('value', {}).get('ihk_yoy_pct'))} [{bp.get('flag', 'UNAVAILABLE')}]",
        "",
        "3. REGIME, HORIZON (recheck_days) & ALLOCATION LOGIC",
        f"- Macro Regime: {facts['regime']} (conviction {_f(facts['conviction_score'])})",
        f"- Re-check Horizon: {facts['recheck_days']}d -> EV hurdle {pol['ev_friction_multiplier']:.2f}x, drift band {pol['no_trade_band_pct'] * 100:.1f}%, entry style {'MARKET (short horizon)' if pol['prefer_market_entry'] else 'LIMIT + ATR Bracket'}",
        "- Target Sleeves: "
        + (", ".join(f"{k} {v:.1f}%" for k, v in facts["target_weights"].items()) or "100% Cash Reserve")
        + f" | Cash Reserve {_f(facts['cash_reserve_pct'], 1)}%",
        "",
        "4. FRICTION, TAX (PMK 50/2025) & EV GATE REASONING",
        f"- Outcome {facts['mode']}: Est. benefit ${e['est_hedge_benefit_usd']:,.2f} vs 1-way friction ${e['one_way_friction_usd']:,.2f} "
        f"(FX conversion fee ${e['fx_conversion_fee_usd']:,.2f}; RT est. ${e['round_trip_friction_usd']:,.2f}; EV ratio {e['ev_ratio']:.2f}x vs {pol['ev_friction_multiplier']:.2f}x min).",
        "- Tax & Fee Basis: Pluang OJK reference (US ETF 0.30% + JFX/KBI 0.05% cap $0.10 + 11% VAT on fees + SEC/TAF/CAT $0.01 sell mins + 0.2775% IDR<->USD FX; Crypto PMK 50/2025 0% PPN delivery, 0.21% PPh 22 Final on sells).",
        "",
        "5. PROPOSED MANUAL TICKET (PLUANG OJK REFERENCE) & CFO REVIEW CHECKLIST",
    ]
    if not facts["instructions"]:
        lines.append("- No orders staged.")
    for i in facts["instructions"]:
        bracket_txt = ""
        if i["stop_loss"] is not None and i["take_profit"] is not None:
            entry_txt = f"Limit ${i['limit']:.2f}" if i["limit"] is not None else "Market"
            bracket_txt = f" | {entry_txt} / SL ${i['stop_loss']:.2f} / TP ${i['take_profit']:.2f}"
        lines.append(
            f"- {i['action']} {i['ticker']} ({i['order_type']}): {i['units']:.6g} units | ${i['usd']:,.2f} (Rp {i['idr']:,.0f}){bracket_txt}"
        )
    lines += [
        "CFO Pre-Approval Checklist:",
        "  1. Confirm Bucket 1 IDR bank balance covers upcoming payroll and 30-day supplier payables.",
        "  2. Verify live Pluang app quote and FX rate before submitting each manual order.",
        f"  3. Re-evaluate positions in {facts['recheck_days']} day(s) or immediately upon a Bucket 1 cash drop.",
    ]
    return "\n".join(lines)


_NUM_RE = re.compile(r"\d[\d,]*\.?\d*")


def _norm_nums(text: str) -> set[str]:
    out = set()
    for tok in _NUM_RE.findall(text):
        t = tok.replace(",", "").rstrip(".")
        if t:
            out.add(t.lstrip("0") or "0")
            try:
                out.add(f"{float(t):g}")
            except ValueError:
                pass
    return out


def validate_llm_brief(text: str, grounding: str) -> tuple[bool, str]:
    t = (text or "").strip()
    if len(t) < 350:
        return False, "too short"
    for n in range(1, 6):
        if not re.search(rf"(^|\n)\W*{n}\.", t):
            return False, f"missing section {n}"
    cand = {n for n in _norm_nums(t) if len(n.replace(".", "")) >= 3}
    known = _norm_nums(grounding)
    if cand and len(cand - known) / len(cand) > 0.15:
        return False, "contains ungrounded numbers"
    return True, "ok"


def generate_consultation_brief(
    *,
    profile: Any,
    solvency: Any,
    valuation: Any,
    allocation_plan: Any,
    rebalance_outcome: Any,
    macro_snapshot: Any = None,
    recheck_days: int = 7,
    use_llm: bool = False,
    timeout_sec: float = 20.0,
) -> tuple[str, str]:
    """Return `(brief_text, source)` where source is `'GEMINI'` or `'TEMPLATE'`. Never raises."""
    facts = build_cfo_facts(
        profile=profile,
        solvency=solvency,
        valuation=valuation,
        allocation_plan=allocation_plan,
        rebalance_outcome=rebalance_outcome,
        macro_snapshot=macro_snapshot,
        recheck_days=recheck_days,
    )
    template = build_template_brief(facts)
    if not use_llm or not os.getenv("GEMINI_API_KEY"):
        return template, "TEMPLATE"

    try:
        from google import genai
        from app.config import get_agent_model

        client = genai.Client(
            api_key=os.getenv("GEMINI_API_KEY"),
            http_options={"timeout": int(timeout_sec * 1000)},
        )
        facts_json = json.dumps(facts, default=str, sort_keys=True)
        prompt = (
            "FACTS (exact deterministic tool outputs):\n"
            + facts_json
            + "\n\nVERIFIED TEMPLATE (refine readability while keeping every single number identical):\n"
            + template
        )
        interaction = client.interactions.create(
            model=get_agent_model(),
            system_instruction=BRIEF_SYSTEM_PROMPT,
            input=prompt,
            generation_config={"max_output_tokens": 2048},
        )
        text = str(getattr(interaction, "output_text", None) or "").strip()
        ok, why = validate_llm_brief(text, facts_json + "\n" + template)
        if ok:
            return text, "GEMINI"
        log.warning("LLM CFO brief rejected (%s); falling back to template.", why)
    except Exception as exc:
        log.warning("LLM CFO brief failed (%s: %s); falling back to template.", type(exc).__name__, exc)
    return template, "TEMPLATE"
