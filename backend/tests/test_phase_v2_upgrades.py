"""
v2.0 Upgrade Verification Suite (Patch Phases A through E):

1. Global Non-IDR Sovereign & Reserve Hedge Universe:
   - Zero domestic RDPU/SBN BUY orders across all macro regimes (RDPU is legacy liquidation only).
   - Shariah / Non-Interest Filter (`shariah_mode=True` / `shariah_compliant_only=True`) zeroes
     SGOV, STIP, IGOV and redirects allocations into GLD, UUP, FXF, FXY with trace verification.
   - IGOV (7.37y duration) avoided during Inflationary-Shock; carries duration warning when active.
   - FXY (JPY) & FXF (CHF) activated during Risk-Off and boosted by multi-currency net FX exposure.
2. Institutional Execution Mechanics (`Limit` + ATR `Bracket Orders`):
   - `stop_loss_price < limit_price < take_profit_price`, `leverage_used == 1.0`, `R:R >= 1.5x`.
   - Whole-share flooring (`units == floor(units) >= 1`) for `NATIVE_BRACKET` US ETFs.
   - `SYNTHETIC_GUARDRAIL` fallback for crypto (`BTC`) and sub-1-share orders.
   - Zero stop-loss on Bucket 2 (`SGOV`, `STIP`) cash sweeps.
   - `MARKET` orders on `EMERGENCY_RECALL` sells.
   - `MockBrokerAdapter` armed child SL/TP order IDs & `AlpacaPaperAdapter` bracket payload builder.
3. Progressive Disclosure — Simple Mode vs. Advanced CFO Mode:
   - Natural FX Hedge cancelling USD COGS with USD Export revenue (`net_fx_exposure["USD"] == 0%`).
   - CCC days scaling Bucket 1 multiplier across `1.5x`, `2.0x`, `2.5x`, `3.0x`.
   - Scheduled 90d lump-sums expanding Bucket 2 target.
   - Monthly debt service + minimum bank covenant raising Bucket 1 floor.
   - `0%` CFO crypto cap clamping `crypto_cap_usd == 0.0` and blocking BTC buys.
   - 30d Accounts Receivable haircut cushion never bypassing Bucket 1 hard cash floor.
4. Smart Messy-CSV Upload & Template Download:
   - `GET /api/umkm/csv-template` (`?mode=simple` & `?mode=advanced`) + Stage 1 `STRICT` fast-path.
   - Stage 2 offline `HEURISTIC_MAPPER` on both `messy_pos_cashflow_id.csv` (`CASHFLOW_LEDGER`)
     and `messy_neraca_ringkas_id.csv` (`SUMMARY_SHEET`), verifying zero silent overwrite prior to
     `POST /api/umkm/confirm-csv` and `UMKM_CSV_IMPORTED` audit trail entry upon confirmation.
5. Preset 3 `HOLD_NO_ACTION` Badge & Anti-Churn Trace Sanity + Clean Sleeve Labels Everywhere.
"""
from __future__ import annotations

import math
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.adapters.brokers import AlpacaPaperAdapter, MockBrokerAdapter
from app.allocator import compute_allocation_plan
from app.api import AppContext, create_app
from app.config import ASSET_REGISTRY, FIXTURES_DIR, REPO_ROOT, BrokerProfile, Bucket
from app.guardrails import validate_bracket_and_leverage_invariants
from app.models import (
    AdvancedCFOInputs,
    AgentTraceEventType,
    AssetClass,
    Holding,
    MacroRegime,
    Portfolio,
    TradeInstruction,
    UMKMProfile,
)
from app.portfolio_manager import PortfolioManager
from app.rebalancer import (
    HOLD_BADGE_TEXT,
    compute_bracket_and_limit_levels,
    generate_rebalance_outcome,
)
from app.solvency import assess_solvency, ccc_to_runway_multiplier


MOCK_QUOTES: dict[str, float] = {
    "SGOV": 100.35,
    "STIP": 100.80,
    "SHY": 82.40,
    "GLD": 336.50,
    "UUP": 29.40,
    "FXY": 58.20,
    "FXF": 101.12,
    "IGOV": 39.28,
    "QQQ": 525.00,
    "BTC": 84200.00,
    "ETH": 2980.00,
    "USDT": 1.00,
    "RDPU": 1.00,
    "IDR=X": 18400.0,
}


def _make_client(tmp_path: Path) -> tuple[TestClient, AppContext]:
    ctx = AppContext(
        data_dir=tmp_path / "data",
        price_cache_path=tmp_path / "cache" / "prices.json",
        macro_cache_path=tmp_path / "cache" / "macro.json",
    )
    app = create_app(ctx)
    return TestClient(app), ctx


def _valuate_portfolio(portfolio: Portfolio, tmp_path: Path):
    yf_prices = {
        "SGOV": (100.35, "mock"),
        "STIP": (100.80, "mock"),
        "SHY": (82.40, "mock"),
        "GLD": (336.50, "mock"),
        "UUP": (29.40, "mock"),
        "FXY": (58.20, "mock"),
        "FXF": (101.12, "mock"),
        "IGOV": (39.28, "mock"),
        "QQQ": (525.00, "mock"),
        "BTC-USD": (84200.00, "mock"),
        "ETH-USD": (2980.00, "mock"),
        "USDT-USD": (1.00, "mock"),
        "RDPU": (1.00, "mock"),
        "IDR=X": (18400.0, "mock"),
    }
    pm = PortfolioManager(
        path=tmp_path / "p.json",
        price_provider=lambda syms: yf_prices,
        offline=True,
    )
    pm.portfolio = portfolio
    return pm, pm.valuate()


# --------------------------------------------------------------------------- #
# 1. Global Non-IDR Universe & Shariah / Duration / Safe-Haven FX Rules
# --------------------------------------------------------------------------- #
def test_global_non_idr_universe_never_buys_rdpu_and_enforces_regime_tilts(tmp_path: Path):
    profile = UMKMProfile(
        liquid_cash_idr=260_000_000,
        monthly_opex_idr=40_000_000,
        payables_30d_idr=15_000_000,
        revenue_stddev_idr=8_000_000,
        imported_cogs_pct=65.0,
    )
    # Include legacy RDPU in starting holdings to ensure it is never topped up with BUY orders
    portfolio = Portfolio(
        cash_usd=2_500.0,
        holdings={"RDPU": Holding(units=200.0, avg_cost=1.0), "SGOV": Holding(units=5.0, avg_cost=100.20)},
    )
    pm, val = _valuate_portfolio(portfolio, tmp_path)
    sol = assess_solvency(profile, portfolio, val, usd_idr_rate=18400.0)
    assert sol.runway_breach is False

    for regime in (
        MacroRegime.INFLATIONARY_SHOCK,
        MacroRegime.RISK_OFF,
        MacroRegime.RISK_ON,
        MacroRegime.NEUTRAL,
    ):
        plan = compute_allocation_plan(regime, 0.80, sol)
        outcome = generate_rebalance_outcome(
            profile=profile,
            solvency=sol,
            valuation=val,
            allocation_plan=plan,
            registry=pm.registry,
            prices=MOCK_QUOTES,
            broker_profile=BrokerProfile.MOCK,
        )
        buys = [i for i in outcome.instructions if i.action == "BUY"]
        assert all(i.pluang_ticker != "RDPU" for i in buys), f"RDPU buy generated in {regime}"

        if regime == MacroRegime.INFLATIONARY_SHOCK:
            assert plan.target_allocations[Bucket.EX_US_BONDS] == 0.0  # IGOV avoided on inflation/yield shock
            assert plan.target_allocations[Bucket.TIPS] > 0.0
            assert plan.target_allocations[Bucket.GOLD] > 0.0
            assert plan.target_allocations[Bucket.USD_HEDGE] > 0.0

        if regime == MacroRegime.RISK_OFF:
            assert plan.target_allocations[Bucket.JPY_HEDGE] > 0.0  # FXY activated
            assert plan.target_allocations[Bucket.CHF_HEDGE] > 0.0  # FXF activated

        if regime == MacroRegime.RISK_ON:
            assert plan.target_allocations[Bucket.EX_US_BONDS] > 0.0
            assert plan.duration_warning_active is True
            assert "7.37y" in plan.duration_warning_note


def test_shariah_filter_zeroes_interest_bearing_bonds_and_emits_trace(tmp_path: Path):
    client, _ = _make_client(tmp_path)
    client.post("/api/scenarios/preset_1_roastery_hedge/load")

    prof_resp = client.get("/api/umkm/profile").json()["profile"]
    prof_resp["input_mode"] = "ADVANCED_CFO"
    prof_resp["advanced_cfo"] = {
        "shariah_compliant_only": True,
        "cogs_fx_breakdown": {"USD": 50.0, "JPY": 20.0, "CNY": 0.0, "EUR": 10.0},
        "export_fx_revenue": {"USD": 0.0, "JPY": 0.0, "CNY": 0.0, "EUR": 0.0},
        "max_crypto_pct_of_bucket3": 12.0,
        "max_position_drawdown_pct": 8.0,
    }
    upd = client.put("/api/umkm/profile", json=prof_resp)
    assert upd.status_code == 200
    assert upd.json()["solvency"]["shariah_compliant_only"] is True

    run_res = client.post("/api/agent/run", json={"goal": "Shariah-compliant FX & gold reserve hedge"}).json()
    proposal = run_res["proposal"]
    events = run_res["events"]

    # Zero BUY orders on interest-bearing bond ETFs (SGOV, STIP, IGOV)
    buy_tickers = {ins["pluang_ticker"] for ins in proposal["instructions"] if ins["action"] == "BUY"}
    assert buy_tickers.isdisjoint({"SGOV", "STIP", "IGOV"})
    assert buy_tickers.intersection({"GLD", "UUP", "FXF", "FXY"})

    # Explicit Shariah GUARDRAIL_CHECK event emitted in trace
    shariah_events = [
        e
        for e in events
        if e["event_type"] == AgentTraceEventType.GUARDRAIL_CHECK.value and "Shariah" in e["title"]
    ]
    assert len(shariah_events) == 1
    assert shariah_events[0]["payload"]["zeroed_tickers"] == ["SGOV", "STIP", "IGOV"]


# --------------------------------------------------------------------------- #
# 2. Institutional Execution Mechanics: Limit + ATR Bracket Orders
# --------------------------------------------------------------------------- #
def test_limit_and_atr_bracket_order_mechanics_whole_share_crypto_and_adapters():
    # A. Whole-share Bucket 3 US ETF (GLD, 3.8 shares -> floored in rebalancer; here units=3.0 >= 1)
    gld_mech = compute_bracket_and_limit_levels(
        action="BUY",
        ticker="GLD",
        quote=336.50,
        units=3.0,
        registry=ASSET_REGISTRY,
        max_position_drawdown_pct=8.0,
    )
    assert gld_mech["order_type"] == "LIMIT"
    assert gld_mech["order_class"] == "BRACKET"
    assert gld_mech["bracket_mode"] == "NATIVE_BRACKET"
    assert gld_mech["time_in_force"] == "GTC"
    assert gld_mech["leverage_used"] == 1.0
    assert gld_mech["extended_hours"] is False
    assert gld_mech["stop_loss_price"] < gld_mech["limit_price"] < gld_mech["take_profit_price"]
    assert gld_mech["risk_reward_ratio"] >= 1.5

    # B. Sub-1-share US ETF & Crypto (BTC) fallback to SIMPLE + SYNTHETIC_GUARDRAIL while keeping SL/TP
    sub_share_mech = compute_bracket_and_limit_levels(
        action="BUY",
        ticker="QQQ",
        quote=525.00,
        units=0.45,
        registry=ASSET_REGISTRY,
    )
    assert sub_share_mech["order_class"] == "SIMPLE"
    assert sub_share_mech["bracket_mode"] == "SYNTHETIC_GUARDRAIL"
    assert sub_share_mech["stop_loss_price"] < sub_share_mech["limit_price"] < sub_share_mech["take_profit_price"]

    btc_mech = compute_bracket_and_limit_levels(
        action="BUY",
        ticker="BTC",
        quote=84200.00,
        units=0.02,
        registry=ASSET_REGISTRY,
        max_position_drawdown_pct=5.0,
    )
    assert btc_mech["order_class"] == "SIMPLE"
    assert btc_mech["bracket_mode"] == "SYNTHETIC_GUARDRAIL"
    assert btc_mech["stop_loss_price"] < btc_mech["limit_price"] < btc_mech["take_profit_price"]
    # Drawdown clamp of 5% guarantees SL >= 95% of limit_price
    assert btc_mech["stop_loss_price"] >= round(btc_mech["limit_price"] * 0.95, 2) - 0.01

    # C. Bucket 2 Cash Sweep (SGOV, STIP) NEVER carries a stop-loss
    for b2_sym in ("SGOV", "STIP"):
        b2_mech = compute_bracket_and_limit_levels(
            action="BUY",
            ticker=b2_sym,
            quote=MOCK_QUOTES[b2_sym],
            units=12.0,
            registry=ASSET_REGISTRY,
        )
        assert b2_mech["order_type"] == "LIMIT"
        assert b2_mech["order_class"] == "SIMPLE"
        assert b2_mech["bracket_mode"] == "NONE"
        assert b2_mech["stop_loss_price"] is None
        assert b2_mech["take_profit_price"] is None

    # D. EMERGENCY_RECALL SELL always uses MARKET / SIMPLE / DAY
    recall_mech = compute_bracket_and_limit_levels(
        action="SELL",
        ticker="SGOV",
        quote=100.35,
        units=10.0,
        registry=ASSET_REGISTRY,
        is_emergency_recall=True,
    )
    assert recall_mech["order_type"] == "MARKET"
    assert recall_mech["order_class"] == "SIMPLE"
    assert recall_mech["time_in_force"] == "DAY"
    assert recall_mech["limit_price"] is None

    # E. Rebalancer whole-share flooring + MockBrokerAdapter armed child IDs + AlpacaPaperAdapter bracket JSON
    gld_ins = TradeInstruction(
        action="BUY",
        asset=Bucket.GOLD.value,
        pluang_ticker="GLD",
        asset_class=AssetClass.US_EQUITY,
        units=3.0,
        total_value=round(3.0 * gld_mech["limit_price"], 2),
        mid_price=336.50,
        **gld_mech,
    )
    ok, _, err = validate_bracket_and_leverage_invariants([gld_ins])
    assert ok is True and err is None

    mock_broker = MockBrokerAdapter()
    receipt = mock_broker.place_order(gld_ins, idempotency_key="idem_bracket_test")
    assert receipt.bracket_status == "ARMED"
    assert receipt.child_stop_loss_id and receipt.child_stop_loss_id.startswith("mock_sl_")
    assert receipt.child_take_profit_id and receipt.child_take_profit_id.startswith("mock_tp_")

    alpaca = AlpacaPaperAdapter(api_key="paper_k", secret_key="paper_s")
    _, payload = alpaca.build_order_request(gld_ins, idempotency_key="idem_alpaca_bracket")
    assert payload["order_class"] == "bracket"
    assert payload["type"] == "limit"
    assert payload["time_in_force"] == "gtc"
    assert payload["extended_hours"] is False
    assert payload["qty"] == "3"
    assert float(payload["stop_loss"]["stop_price"]) < float(payload["limit_price"])
    assert float(payload["take_profit"]["limit_price"]) > float(payload["limit_price"])


# --------------------------------------------------------------------------- #
# 3. Advanced CFO Mode Math (Natural Hedge, CCC, Covenants, 90d Outflows, 0% Crypto, AR)
# --------------------------------------------------------------------------- #
def test_advanced_cfo_mode_natural_hedge_ccc_covenants_lump_sums_and_ar_firewall(tmp_path: Path):
    # Verify deterministic CCC -> runway multiplier ladder
    assert ccc_to_runway_multiplier(20) == 1.5
    assert ccc_to_runway_multiplier(45) == 2.0
    assert ccc_to_runway_multiplier(75) == 2.5
    assert ccc_to_runway_multiplier(110) == 3.0

    portfolio = Portfolio(cash_usd=2_000.0, holdings={"SGOV": Holding(units=10.0, avg_cost=100.20)})
    pm, val = _valuate_portfolio(portfolio, tmp_path)

    adv_profile = UMKMProfile(
        input_mode="ADVANCED_CFO",
        liquid_cash_idr=320_000_000,
        monthly_opex_idr=40_000_000,
        payables_30d_idr=15_000_000,
        revenue_stddev_idr=10_000_000,
        imported_cogs_pct=40.0,
        cash_sweep_months=1.0,
        advanced_cfo=AdvancedCFOInputs(
            accounts_receivable_30d_idr=50_000_000,
            ar_collection_haircut_pct=80.0,
            monthly_debt_service_idr=10_000_000,       # Effective burn = 50M
            min_bank_covenant_idr=25_000_000,          # Added directly to Bucket 1 floor
            scheduled_90d_outflows_idr=30_000_000,     # Added directly to Bucket 2 target
            cash_conversion_cycle_days=95,             # > 90d -> 3.0x runway multiplier
            cogs_fx_breakdown={"USD": 40.0, "JPY": 15.0, "CNY": 0.0, "EUR": 0.0},
            export_fx_revenue={"USD": 40.0, "JPY": 0.0, "CNY": 0.0, "EUR": 0.0},
            max_crypto_pct_of_bucket3=0.0,             # Conservative CFO sets 0% crypto cap
            max_position_drawdown_pct=6.0,
        ),
    )
    sol = assess_solvency(adv_profile, portfolio, val, usd_idr_rate=18400.0)

    # Effective burn = 40M + 10M = 50M; CCC 95d -> 3.0x
    # Bucket 1 floor = (3.0 * 50M) + 15M payables + (1.5 * 10M stddev) + 25M covenant = 205M IDR
    assert sol.effective_monthly_burn_idr == 50_000_000.0
    assert sol.target_runway_months == 3.0
    assert sol.bucket_1_floor_idr == 205_000_000.0
    assert sol.runway_breach is False

    # Bucket 2 policy = (1.0 * 50M) + 30M scheduled 90d lump-sum = 80M IDR
    assert sol.bucket_2_policy_requirement_idr == 80_000_000.0
    assert sol.bucket_2_target_idr == 80_000_000.0
    # Remaining surplus for Bucket 3 = 320M - 205M - 80M = 35M IDR
    assert sol.bucket_3_new_idr_surplus == 35_000_000.0

    # Natural FX Hedge: 40% USD COGS - 40% USD Exports == 0% Net USD Exposure!
    assert sol.natural_hedge_detected is True
    assert sol.net_fx_exposure["USD"] == 0.0
    assert sol.net_fx_exposure["JPY"] == 15.0
    assert any("Natural FX Hedge (USD)" in n for n in sol.natural_hedge_notes)

    # 0% CFO crypto cap clamps crypto_cap_usd to $0.00 and blocks BTC in Risk-On plan
    assert sol.crypto_cap_usd == 0.0
    risk_on_plan = compute_allocation_plan(MacroRegime.RISK_ON, 0.85, sol)
    assert risk_on_plan.target_allocations[Bucket.CRYPTO] == 0.0
    # JPY net exposure tilts FXY > 0 even in Risk-On
    assert risk_on_plan.target_allocations[Bucket.JPY_HEDGE] > 0.0

    # Uncollected AR (50M * 80% = 40M -> Projected 30d = 360M) NEVER bypasses Bucket 1 hard cash floor!
    cash_short_profile = adv_profile.model_copy(update={"liquid_cash_idr": 180_000_000})
    sol_breach = assess_solvency(cash_short_profile, portfolio, val, usd_idr_rate=18400.0)
    assert sol_breach.adjusted_ar_inflow_idr == 40_000_000.0
    assert sol_breach.projected_30d_liquidity_idr == 220_000_000.0  # > 205M floor if AR were counted
    assert sol_breach.runway_breach is True  # Hard cash 180M < 205M floor -> still triggers RUNWAY_BREACH!
    assert sol_breach.crypto_cap_usd == 0.0


# --------------------------------------------------------------------------- #
# 4. Smart Messy-CSV Mapper & Template Download (Zero Silent Overwrite)
# --------------------------------------------------------------------------- #
def test_smart_messy_csv_upload_templates_and_human_confirmation_flow(tmp_path: Path):
    client, _ = _make_client(tmp_path)

    # 1. Template download endpoints (?mode=simple & ?mode=advanced)
    tpl_simple = client.get("/api/umkm/csv-template?mode=simple")
    assert tpl_simple.status_code == 200
    assert "liquid_cash_idr,monthly_opex_idr" in tpl_simple.text

    tpl_adv = client.get("/api/umkm/csv-template?mode=advanced")
    assert tpl_adv.status_code == 200
    assert "accounts_receivable_30d_idr" in tpl_adv.text
    assert "ADVANCED_CFO" in tpl_adv.text

    # Stage 1 STRICT fast-path applies canonical template immediately
    strict_res = client.post(
        "/api/umkm/upload-csv",
        files={"file": ("template.csv", tpl_adv.content, "text/csv")},
    )
    assert strict_res.status_code == 200
    assert strict_res.json()["status"] == "READY_TO_APPLY"
    assert strict_res.json()["parser_used"] == "STRICT"
    active_before_messy = client.get("/api/umkm/profile").json()["profile"]
    assert active_before_messy["liquid_cash_idr"] == 210_000_000.0

    # 2. Stage 2 Messy Summary Sheet (`fixtures/messy_neraca_ringkas_id.csv`)
    summary_bytes = (FIXTURES_DIR / "messy_neraca_ringkas_id.csv").read_bytes()
    sum_res = client.post(
        "/api/umkm/upload-csv",
        files={"file": ("messy_neraca_ringkas_id.csv", summary_bytes, "text/csv")},
    )
    assert sum_res.status_code == 200
    sum_body = sum_res.json()
    assert sum_body["status"] == "NEEDS_CONFIRMATION"
    assert sum_body["parser_used"] == "HEURISTIC_MAPPER"
    assert sum_body["detected_format"] == "SUMMARY_SHEET"
    ext_sum = sum_body["extracted_profile"]
    assert ext_sum["business_name"] == "PT Kopi & Kakao Priangan"
    assert ext_sum["liquid_cash_idr"] == 195_000_000.0  # BCA 135M + Mandiri 60M
    assert ext_sum["monthly_opex_idr"] == 42_000_000.0
    assert ext_sum["payables_30d_idr"] == 18_000_000.0
    assert ext_sum["revenue_stddev_idr"] == 9_500_000.0
    assert ext_sum["imported_cogs_pct"] == 55.0
    assert ext_sum["input_mode"] == "ADVANCED_CFO"
    assert ext_sum["advanced_cfo"]["accounts_receivable_30d_idr"] == 25_000_000.0
    assert ext_sum["advanced_cfo"]["monthly_debt_service_idr"] == 6_000_000.0
    assert ext_sum["advanced_cfo"]["min_bank_covenant_idr"] == 10_000_000.0
    assert ext_sum["advanced_cfo"]["scheduled_90d_outflows_idr"] == 15_000_000.0

    # CRITICAL: Active stored profile MUST NOT be overwritten before human confirmation!
    still_before = client.get("/api/umkm/profile").json()["profile"]
    assert still_before["liquid_cash_idr"] == 210_000_000.0
    assert still_before["business_name"] == "Kopi Nusantara Roastery"

    # 3. Stage 2 Messy POS Cashflow Ledger (`fixtures/messy_pos_cashflow_id.csv`)
    ledger_bytes = (FIXTURES_DIR / "messy_pos_cashflow_id.csv").read_bytes()
    led_res = client.post(
        "/api/umkm/upload-csv",
        files={"file": ("messy_pos_cashflow_id.csv", ledger_bytes, "text/csv")},
    )
    assert led_res.status_code == 200
    led_body = led_res.json()
    assert led_body["status"] == "NEEDS_CONFIRMATION"
    assert led_body["parser_used"] == "HEURISTIC_MAPPER"
    assert led_body["detected_format"] == "CASHFLOW_LEDGER"
    ext_led = led_body["extracted_profile"]
    assert ext_led["liquid_cash_idr"] == 196_000_000.0  # Latest ending balance
    assert ext_led["monthly_opex_idr"] == pytest.approx((44_000_000 + 43_000_000 + 51_000_000) / 3.0, rel=1e-3)
    assert ext_led["imported_cogs_pct"] > 50.0  # (26+24+30)/(44+43+51) = 80/138 = 57.97%

    # Again verify zero silent overwrite before confirmation
    assert client.get("/api/umkm/profile").json()["profile"]["liquid_cash_idr"] == 210_000_000.0

    # 4. Human confirms the mapped profile via POST /api/umkm/confirm-csv
    confirm_res = client.post(
        "/api/umkm/confirm-csv",
        json={
            "profile": ext_sum,
            "parser_used": sum_body["parser_used"],
            "detected_format": sum_body["detected_format"],
        },
    )
    assert confirm_res.status_code == 200
    assert confirm_res.json()["status"] == "APPLIED"
    assert client.get("/api/umkm/profile").json()["profile"]["business_name"] == "PT Kopi & Kakao Priangan"

    logs = client.get("/api/audit-log").json()["entries"]
    assert any(entry["action"] == "UMKM_CSV_IMPORTED" for entry in logs)


# --------------------------------------------------------------------------- #
# 5. Preset 3 HOLD_NO_ACTION Badge & Trace Sanity + Clean Sleeve Labels
# --------------------------------------------------------------------------- #
def test_preset_3_hold_badge_trace_and_zero_legacy_sleeve_labels(tmp_path: Path):
    client, _ = _make_client(tmp_path)
    load_r3 = client.post("/api/scenarios/preset_3_calm_hold/load")
    assert load_r3.status_code == 200

    run_r3 = client.post("/api/agent/run", json={"goal": "Routine drift check"}).json()
    prop_3 = run_r3["proposal"]
    assert prop_3["mode"] == "HOLD_NO_ACTION"
    assert prop_3["fee_summary"]["anti_churn_status"] == "HOLD_TRIGGERED"
    assert prop_3["fee_summary"]["ev_badge_text"] == HOLD_BADGE_TEXT
    assert any(
        "Anti-Churn Gate: HOLD TRIGGERED — Drift inside band / below 2.50x friction hurdle; 0 orders staged" in chk
        for chk in prop_3["guardrail_checks"]
    )

    # Programmatically guarantee zero occurrences of legacy "Short Equities/Hedge" in backend/app & frontend/src
    forbidden = "Short Equities/Hedge"
    scan_roots = [REPO_ROOT / "backend" / "app", REPO_ROOT / "frontend" / "src", REPO_ROOT / "fixtures"]
    offending_files: list[str] = []
    for root in scan_roots:
        for fp in root.rglob("*"):
            if fp.is_file() and fp.suffix in {".py", ".ts", ".tsx", ".json", ".css", ".html"}:
                txt = fp.read_text(encoding="utf-8", errors="ignore")
                if forbidden in txt:
                    offending_files.append(str(fp.relative_to(REPO_ROOT)))
    assert offending_files == [], f"Found legacy '{forbidden}' label in: {offending_files}"
