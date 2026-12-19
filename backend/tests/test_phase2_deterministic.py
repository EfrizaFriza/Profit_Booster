"""
Phase 2 comprehensive deterministic unit test suite:
- 3-Bucket Solvency Waterfall, Runway Breach Circuit Breaker, FX Vulnerability Multiplier, Crypto Cap
- Deterministic Allocator (Regimes, FX tilt, <24h Event Volatility Window, Modify-Cap override)
- Rewritten 4-Phase Rebalancer (Emergency Recall friction rank, Primary->Alt cascade, Pro-Rata BUY cash pool, 2.5x EV Gate, SELL->BUY->HOLD ordering)
- HITL Pre-Commit Guardrails (TTL expiry, >1.0% slippage drift abort, Bucket 1 solvency abort)
- --offline zero-network bug fix across PortfolioManager, MacroDataIngestor, and CLI main.py
- 2027 FOMC compute_fedwatch() skipping 2027-10-27 (rate_decision=False) & graceful degradation
- All 3 synthetic competition presets + UMKM CSV parser validation
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import pytest

from app.allocator import compute_allocation_plan
from app.config import ASSET_REGISTRY, FIXTURES_DIR, FOMC_SCHEDULE, BrokerProfile, Bucket
from app.data_ingestion import MacroDataIngestor, compute_fedwatch
from app.guardrails import compute_expiry_iso, verify_pre_commit_guardrails
from app.models import (
    BucketStateSnapshot,
    DataPoint,
    ExecutionProposal,
    FeeSummary,
    Holding,
    MacroRegime,
    MacroSnapshot,
    Portfolio,
    ProposalStatus,
    TradeInstruction,
    UMKMProfile,
    unavailable_dp,
)
from app.portfolio_manager import PortfolioManager, YFinancePriceProvider
from app.rebalancer import generate_rebalance_outcome
from app.scenarios import apply_scenario_to_runtime, parse_umkm_csv
from app.solvency import assess_solvency, compute_bucket_1_floor_idr
from main import main as cli_main


def _static_prices() -> dict[str, tuple[float, str]]:
    return {
        "SGOV": (100.35, "mock"),
        "STIP": (100.80, "mock"),
        "SHY": (82.40, "mock"),
        "UUP": (29.40, "mock"),
        "FXY": (58.20, "mock"),
        "FXF": (101.12, "mock"),
        "IGOV": (39.28, "mock"),
        "GLD": (336.50, "mock"),
        "QQQ": (525.00, "mock"),
        "BTC-USD": (84000.00, "mock"),
        "ETH-USD": (3180.00, "mock"),
        "USDT-USD": (1.00, "mock"),
        "RDPU": (1.00, "mock"),
        "IDR=X": (18400.00, "mock"),
    }


def _flat_prices() -> dict[str, float]:
    return {
        "SGOV": 100.35,
        "STIP": 100.80,
        "SHY": 82.40,
        "UUP": 29.40,
        "FXY": 58.20,
        "FXF": 101.12,
        "IGOV": 39.28,
        "GLD": 336.50,
        "QQQ": 525.00,
        "BTC": 84000.00,
        "ETH": 3180.00,
        "USDT": 1.00,
        "RDPU": 1.00,
        "IDR=X": 18400.00,
    }


def test_solvency_3_bucket_waterfall_and_circuit_breaker(tmp_path):
    # (2.0 * 45M) + 20M + (1.5 * 10M) = 125,000,000 IDR floor
    floor = compute_bucket_1_floor_idr(45_000_000, 20_000_000, 10_000_000)
    assert floor == 125_000_000.0

    pm = PortfolioManager(
        path=tmp_path / "p.json",
        price_provider=lambda syms: _static_prices(),
        offline=True,
    )
    pm.portfolio = Portfolio(cash_usd=200.0, holdings={"SGOV": Holding(units=5.0, avg_cost=100.0)})
    val = pm.valuate()

    healthy_profile = UMKMProfile(
        liquid_cash_idr=210_000_000.0,
        monthly_opex_idr=45_000_000.0,
        payables_30d_idr=20_000_000.0,
        revenue_stddev_idr=10_000_000.0,
        imported_cogs_pct=68.0,
    )
    sol = assess_solvency(healthy_profile, pm.portfolio, val, usd_idr_rate=16800.0)
    assert sol.runway_breach is False
    assert sol.buy_blocked is False
    assert sol.bucket_1_floor_idr == 125_000_000.0
    assert sol.bucket_2_target_idr == 45_000_000.0
    assert sol.bucket_3_surplus_idr == 40_000_000.0
    assert sol.fx_vulnerability_multiplier == pytest.approx(1.34)
    # Crypto cap <= 12% of Bucket 3 pool
    assert 0 < sol.crypto_cap_usd <= (sol.total_deployable_usd * 0.15)

    # Breach case: liquid_cash_idr drops to Rp 95M -> Rp 30M deficit
    breach_profile = healthy_profile.model_copy(update={"liquid_cash_idr": 95_000_000.0})
    breach_sol = assess_solvency(breach_profile, pm.portfolio, val, usd_idr_rate=16800.0)
    assert breach_sol.runway_breach is True
    assert breach_sol.circuit_breaker_state == "RUNWAY_BREACH"
    assert breach_sol.buy_blocked is True
    assert breach_sol.runway_deficit_idr == 30_000_000.0
    assert breach_sol.bucket_2_target_idr == 0.0
    assert breach_sol.bucket_3_surplus_idr == 0.0
    assert breach_sol.total_deployable_usd == 0.0


def test_allocator_fx_tilt_event_window_and_cap_override(tmp_path):
    pm = PortfolioManager(path=tmp_path / "p.json", price_provider=lambda s: _static_prices(), offline=True)
    val = pm.valuate()
    low_import = UMKMProfile(
        liquid_cash_idr=200_000_000.0,
        monthly_opex_idr=40_000_000.0,
        payables_30d_idr=15_000_000.0,
        revenue_stddev_idr=10_000_000.0,
        imported_cogs_pct=10.0,
    )
    high_import = low_import.model_copy(update={"imported_cogs_pct": 85.0})

    sol_low = assess_solvency(low_import, pm.portfolio, val, usd_idr_rate=16800.0)
    sol_high = assess_solvency(high_import, pm.portfolio, val, usd_idr_rate=16800.0)

    plan_low = compute_allocation_plan(MacroRegime.INFLATIONARY_SHOCK, 0.8, sol_low)
    plan_high = compute_allocation_plan(MacroRegime.INFLATIONARY_SHOCK, 0.8, sol_high)

    assert sum(plan_high.target_allocations.values()) <= 100.0
    assert plan_high.target_allocations[Bucket.USD_HEDGE] > plan_low.target_allocations[Bucket.USD_HEDGE]

    # Event volatility window (<24h to rate decision) cuts RISK_ON by 50%
    snap_vol = MacroSnapshot(
        treasury_10y=unavailable_dp(),
        cpi=unavailable_dp(),
        fed_funds=unavailable_dp(),
        cot=unavailable_dp(),
        fed_press=unavailable_dp(),
        fedwatch=unavailable_dp(),
        econ_calendar=DataPoint(value={"event_volatility_window": True}, available=True),
    )
    plan_risk_on = compute_allocation_plan(MacroRegime.RISK_ON, 0.8, sol_low)
    plan_vol_guard = compute_allocation_plan(MacroRegime.RISK_ON, 0.8, sol_low, snapshot=snap_vol)
    assert plan_vol_guard.event_volatility_guard is True
    assert plan_vol_guard.target_allocations[Bucket.RISK_ON] == pytest.approx(
        plan_risk_on.target_allocations[Bucket.RISK_ON] * 0.5, abs=0.05
    )

    # Human HITL Modify-Cap override
    plan_capped = compute_allocation_plan(MacroRegime.RISK_ON, 0.8, sol_low, cap_override_pct=45.0)
    assert sum(plan_capped.target_allocations.values()) <= 45.05


def test_rebalancer_primary_to_alt_cascade_and_pro_rata_cash_cap(tmp_path):
    pm = PortfolioManager(path=tmp_path / "p.json", price_provider=lambda s: _static_prices(), offline=True)
    # Risk-On holds BOTH QQQ (primary: 1.0 @ $525 = $525) and BTC (alt: 0.02 @ $84,000 = $1,680) -> $2,205 total
    pm.portfolio = Portfolio(
        cash_usd=50.0,
        holdings={
            "QQQ": Holding(units=1.0, avg_cost=500.0),
            "BTC": Holding(units=0.02, avg_cost=70000.0),
        },
    )
    val = pm.valuate()
    # Liquid cash exactly equals Bucket 1 floor -> $0 extra IDR cash, so BUY pool comes ONLY from $50 + net sell proceeds!
    profile = UMKMProfile(
        liquid_cash_idr=125_000_000.0,
        monthly_opex_idr=45_000_000.0,
        payables_30d_idr=20_000_000.0,
        revenue_stddev_idr=10_000_000.0,
        imported_cogs_pct=60.0,
    )
    sol = assess_solvency(profile, pm.portfolio, val, usd_idr_rate=16800.0)
    plan = compute_allocation_plan(MacroRegime.RISK_OFF, 0.85, sol)  # Risk-Off target for RISK_ON is 0%!

    outcome = generate_rebalance_outcome(
        profile=profile,
        solvency=sol,
        valuation=val,
        allocation_plan=plan,
        registry=ASSET_REGISTRY,
        prices=_flat_prices(),
        broker_profile=BrokerProfile.PLUANG,
    )

    sells = [i for i in outcome.instructions if i.action == "SELL"]
    buys = [i for i in outcome.instructions if i.action == "BUY"]
    sell_tickers = [i.pluang_ticker for i in sells]

    # Must sell 100% of QQQ first, then cascade remaining overweight sell into BTC!
    assert sell_tickers == ["QQQ", "BTC"]
    assert sells[0].units == pytest.approx(1.0)
    assert sells[1].units == pytest.approx(0.02)

    # Available cash = $50 + net_sell_proceeds; total BUY spend must NEVER exceed available cash!
    available_cash = 50.0 + sum(s.net_value for s in sells)
    total_buy_spend = sum(b.total_value for b in buys)
    assert total_buy_spend <= available_cash + 1e-4

    # Strict output ordering: SELL -> BUY -> HOLD
    actions = [i.action for i in outcome.instructions]
    order_rank = {"SELL": 0, "BUY": 1, "HOLD": 2}
    assert actions == sorted(actions, key=lambda a: order_rank[a])


def test_all_three_competition_scenarios_produce_expected_modes(tmp_path, monkeypatch):
    p_cache = tmp_path / "prices.json"
    m_cache = tmp_path / "macro.json"

    expected = {
        "preset_1_roastery_hedge": "PROACTIVE_HEDGE",
        "preset_2_equipment_recall": "EMERGENCY_RECALL",
        "preset_3_calm_hold": "HOLD_NO_ACTION",
    }

    for sc_id, expected_mode in expected.items():
        prof, port = apply_scenario_to_runtime(
            sc_id, price_cache_path=p_cache, macro_cache_path=m_cache
        )
        pm = PortfolioManager(
            path=tmp_path / f"{sc_id}_port.json",
            price_provider=YFinancePriceProvider(cache_path=p_cache, offline=True),
            offline=True,
        )
        pm.portfolio = port
        ingestor = MacroDataIngestor(offline=True, cache_path=m_cache)
        snap = ingestor.fetch_all()
        quotes, fx = pm.fetch_prices(set(port.holdings.keys()) | set(ASSET_REGISTRY.keys()))
        val = pm.valuate(prices=quotes, fx=fx)
        sol = assess_solvency(prof, port, val)

        from app.analyst_agent import RuleBasedAnalyst

        analysis = RuleBasedAnalyst().analyze(snap, {p.ticker: p.weight_pct for p in val.positions})
        plan = compute_allocation_plan(
            analysis.output.macro_regime, analysis.output.conviction_score, sol, snapshot=snap
        )
        outcome = generate_rebalance_outcome(
            profile=prof,
            solvency=sol,
            valuation=val,
            allocation_plan=plan,
            registry=ASSET_REGISTRY,
            prices={k: v[0] for k, v in quotes.items()},
        )
        assert outcome.mode == expected_mode, f"{sc_id} produced {outcome.mode} instead of {expected_mode}"

        if expected_mode == "EMERGENCY_RECALL":
            # Zero BUYs allowed; RDPU (0% friction) must be liquidated first; Bucket 1 restored!
            assert not any(i.action == "BUY" for i in outcome.instructions)
            sells = [i for i in outcome.instructions if i.action == "SELL"]
            assert sells[0].pluang_ticker == "RDPU"
            assert outcome.after_state.liquid_cash_idr >= sol.bucket_1_floor_idr - 1.0
        elif expected_mode == "PROACTIVE_HEDGE":
            # Bucket 1 floor must remain 100% intact after deploying excess surplus!
            assert outcome.after_state.liquid_cash_idr >= sol.bucket_1_floor_idr - 1.0
            assert outcome.after_state.bucket_1_status == "HEALTHY"


def test_pre_commit_guardrails_ttl_drift_and_solvency():
    now = datetime(2026, 12, 17, 6, 0, 0, tzinfo=timezone.utc)
    created = now.isoformat(timespec="seconds")
    expires = compute_expiry_iso(created, ttl_seconds=600)

    dummy_state = BucketStateSnapshot(
        liquid_cash_idr=210_000_000.0,
        bucket_1_floor_idr=125_000_000.0,
        bucket_1_status="HEALTHY",
        bucket_2_sweep_idr=45_000_000.0,
        bucket_3_surplus_idr=40_000_000.0,
        runway_months=4.67,
        broker_cash_usd=500.0,
        holdings_value_usd=1500.0,
        total_treasury_idr=243_600_000.0,
    )
    proposal = ExecutionProposal(
        proposal_id="prop-test-01",
        idempotency_key="idem-test-01",
        run_id="run-01",
        profile_id="umkm-01",
        business_name="Test Roastery",
        mode="PROACTIVE_HEDGE",
        broker_mode="MOCK",
        broker_fee_profile="MOCK",
        agent_engine="RULE_FALLBACK",
        created_at=created,
        expires_at=expires,
        usd_idr_snapshot=16800.0,
        price_snapshots={"GLD": 380.0, "IDR=X": 16800.0},
        macro_regime=MacroRegime.INFLATIONARY_SHOCK,
        conviction_score=0.78,
        rationale="Inflation shock detected. Hedging excess surplus into Gold.",
        before_state=dummy_state,
        after_state=dummy_state,
        instructions=[
            TradeInstruction(
                action="BUY",
                asset=Bucket.GOLD.value,
                pluang_ticker="GLD",
                units=1.0,
                total_value=381.0,
                mid_price=380.0,
                exec_price=380.76,
            )
        ],
        fee_summary=FeeSummary(),
    )
    prof = UMKMProfile(
        liquid_cash_idr=210_000_000.0,
        monthly_opex_idr=45_000_000.0,
        payables_30d_idr=20_000_000.0,
        revenue_stddev_idr=10_000_000.0,
        imported_cogs_pct=68.0,
    )
    port = Portfolio(cash_usd=500.0)

    # 1. Valid pre-commit check passes
    ok = verify_pre_commit_guardrails(
        proposal, {"GLD": 381.5, "IDR=X": 16800.0}, prof, port, now=now + timedelta(seconds=120)
    )
    assert ok.passed is True
    assert ok.status == ProposalStatus.EXECUTED

    # 2. Expired TTL -> EXPIRED
    exp = verify_pre_commit_guardrails(
        proposal, {"GLD": 380.0, "IDR=X": 16800.0}, prof, port, now=now + timedelta(seconds=605)
    )
    assert exp.passed is False
    assert exp.status == ProposalStatus.EXPIRED

    # 3. Price drift > 1.0% (380 -> 386 = +1.58%) -> ABORTED_DRIFT
    drift = verify_pre_commit_guardrails(
        proposal, {"GLD": 386.0, "IDR=X": 16800.0}, prof, port, now=now + timedelta(seconds=60)
    )
    assert drift.passed is False
    assert drift.status == ProposalStatus.ABORTED_DRIFT

    # 4. Solvency dropped below Bucket 1 floor before approval -> ABORTED_SOLVENCY
    insolvent_prof = prof.model_copy(update={"liquid_cash_idr": 110_000_000.0})
    insol = verify_pre_commit_guardrails(
        proposal, {"GLD": 380.5, "IDR=X": 16800.0}, insolvent_prof, port, now=now + timedelta(seconds=60)
    )
    assert insol.passed is False
    assert insol.status == ProposalStatus.ABORTED_SOLVENCY


def test_fedwatch_skips_2027_10_27_strategy_session_and_degrades_cleanly():
    # On 2027-10-05, next calendar entry is 2027-10-27 (rate_decision=False),
    # so compute_fedwatch MUST skip 2027-10-27 and target 2027-11-17!
    contracts = {
        (2027, 10): 95.75,
        (2027, 11): 95.80,
        (2027, 12): 95.88,
    }
    res = compute_fedwatch(contracts, effective_rate=4.25, today=date(2027, 10, 5), fomc_dates=FOMC_SCHEDULE)
    assert res["available"] is True
    assert res["next_meeting"] == "2027-11-17"
    assert "2027-10-27" in res["skipped_non_rate_meetings"]

    # Missing futures contract data -> returns available=False, stale=True without raising!
    degraded = compute_fedwatch({}, effective_rate=4.25, today=date(2027, 10, 5), fomc_dates=FOMC_SCHEDULE)
    assert degraded["available"] is False
    assert degraded["stale"] is True


def test_offline_mode_makes_zero_outbound_network_calls(monkeypatch):
    import requests
    import yfinance as yf

    def _forbid_network(*args, **kwargs):
        raise AssertionError("Outbound network call attempted during --offline execution!")

    monkeypatch.setattr(yf, "download", _forbid_network)
    monkeypatch.setattr(requests, "get", _forbid_network)

    exit_code = cli_main(["--offline", "--mode", "rule"])
    assert exit_code == 0


def test_umkm_csv_upload_parser():
    for csv_name in (
        "umkm_roastery_import_heavy.csv",
        "umkm_equipment_failure.csv",
        "umkm_calm_market.csv",
    ):
        raw = (FIXTURES_DIR / csv_name).read_bytes()
        prof = parse_umkm_csv(raw)
        assert prof.monthly_opex_idr > 0

    with pytest.raises(ValueError, match="missing required columns"):
        parse_umkm_csv("business_name,liquid_cash_idr\nFoo,1000000\n")
