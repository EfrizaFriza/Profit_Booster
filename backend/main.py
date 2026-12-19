"""
Headless CLI Runner for the UMKM Solvency-First Treasury Copilot (v2.0).

Supports:
  --mode {auto,rule,mock}
  --offline                (strict zero-network isolation)
  --scenario SCENARIO_ID   (optional synthetic UMKM preset loader)
  --apply                  (commits instructions to local runtime portfolio)
"""
from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

# Ensure `backend/` is on sys.path whether invoked from repo root or `backend/`
BACKEND_ROOT = Path(__file__).resolve().parent
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from dotenv import load_dotenv

load_dotenv()

from app.allocator import compute_allocation_plan
from app.analyst_agent import run_analysis
from app.config import ASSET_REGISTRY, TRANSLATION_TABLE, UMKM_PROFILE_PATH, get_runtime_settings
from app.data_ingestion import MacroDataIngestor
from app.models import UMKMProfile
from app.portfolio_manager import PortfolioManager, _load_json
from app.rebalancer import generate_rebalance_outcome
from app.scenarios import apply_scenario_to_runtime, get_scenario_payload
from app.solvency import assess_solvency

logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
log = logging.getLogger(__name__)


def _load_or_seed_profile() -> UMKMProfile:
    raw = _load_json(UMKM_PROFILE_PATH, None)
    if raw:
        return UMKMProfile.model_validate(raw)
    sc = get_scenario_payload("preset_1_roastery_hedge")
    return UMKMProfile.model_validate(sc["umkm_profile"])


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="UMKM Solvency-First Treasury Copilot CLI")
    parser.add_argument("--mode", choices=["auto", "rule", "mock"], default="auto")
    parser.add_argument("--offline", action="store_true", help="Enforce zero network calls (cached/fixture snapshots)")
    parser.add_argument("--scenario", type=str, default=None, help="Load synthetic UMKM preset ID before running")
    parser.add_argument("--apply", action="store_true", help="Commit generated trades to runtime portfolio")
    args = parser.parse_args(argv)

    runtime = get_runtime_settings()
    effective_offline = bool(args.offline or runtime.offline_mode)

    if args.scenario:
        apply_scenario_to_runtime(args.scenario)

    profile = _load_or_seed_profile()
    pm = PortfolioManager(offline=effective_offline)
    ingestor = MacroDataIngestor(offline=effective_offline)

    tickers_to_fetch = set(pm.portfolio.holdings.keys()) | set(ASSET_REGISTRY.keys())
    for mapping in TRANSLATION_TABLE.values():
        tickers_to_fetch.add(mapping["primary"])

    print(f"=== UMKM Treasury Copilot (offline={effective_offline}, mode={args.mode}) ===")
    price_quotes, fx_quote = pm.fetch_prices(tickers_to_fetch)
    valuation = pm.valuate(prices=price_quotes, fx=fx_quote)
    solvency = assess_solvency(profile, pm.portfolio, valuation)

    print(f"UMKM       : {profile.business_name} ({profile.sector})")
    print(f"Liquid IDR : Rp {solvency.liquid_cash_idr:,.0f} | Bucket 1 Floor: Rp {solvency.bucket_1_floor_idr:,.0f}")
    print(f"Status     : {solvency.circuit_breaker_state} | Runway: {solvency.runway_months:.2f} mo")
    print(f"Bucket 2   : Rp {solvency.bucket_2_target_idr:,.0f} | Bucket 3 Surplus: Rp {solvency.bucket_3_surplus_idr:,.0f}")
    print(f"Deployable : ${solvency.total_deployable_usd:,.2f} (USD/IDR Rp {solvency.usd_idr_rate:,.0f})")

    snapshot = ingestor.fetch_all()
    current_weights = {p.ticker: p.weight_pct for p in valuation.positions}
    analysis = run_analysis(snapshot, current_weights, mode=args.mode, offline=effective_offline)
    plan = compute_allocation_plan(
        macro_regime=analysis.output.macro_regime,
        conviction_score=analysis.output.conviction_score,
        solvency=solvency,
        snapshot=snapshot,
        rationale=analysis.output.rationale,
    )

    print(f"\n=== Regime: {plan.macro_regime.value} ({analysis.source}, conviction={plan.conviction_score:.2f}) ===")
    print(f"Rationale  : {plan.rationale}")

    prices_flat = {k: v[0] for k, v in price_quotes.items()}
    outcome = generate_rebalance_outcome(
        profile=profile,
        solvency=solvency,
        valuation=valuation,
        allocation_plan=plan,
        registry=pm.registry,
        prices=prices_flat,
    )

    print(f"\n=== Execution Plan [{outcome.mode}] (SELL -> BUY -> HOLD) ===")
    for ins in outcome.instructions:
        print(
            f"{ins.action:4s} | {ins.pluang_ticker:5s} | {ins.asset:22s} | "
            f"Units: {ins.units:10.6f} | USD: ${ins.total_value:9,.2f} | Fee: ${ins.est_fee:6.2f} | {ins.note}"
        )

    if args.apply:
        executable = [i for i in outcome.instructions if i.action in ("BUY", "SELL")]
        if executable:
            extra_usd = abs(outcome.idr_cash_delta) / solvency.usd_idr_rate if outcome.idr_cash_delta < 0 else 0.0
            recall_usd = outcome.idr_cash_delta / solvency.usd_idr_rate if outcome.idr_cash_delta > 0 else 0.0
            records = pm.apply_executions(
                executable,
                extra_usd_from_idr=extra_usd,
                recall_usd_to_idr=recall_usd,
            )
            print(f"\nCommitted {len(records)} trades to runtime portfolio.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
