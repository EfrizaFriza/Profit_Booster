from fastapi.testclient import TestClient

from app.api import AppContext, create_app
from app.config import ASSET_REGISTRY, AssetClass
from app.guardrails import validate_bracket_and_leverage_invariants
from app.models import TradeInstruction


def test_market_order_with_synthetic_sl_tp_passes_guardrails():
    ins = TradeInstruction(
        action="BUY",
        asset="Gold / Safe Haven",
        pluang_ticker="GLD",
        asset_class=AssetClass.US_EQUITY,
        units=0.5,
        total_value=165.0,
        mid_price=336.50,
        order_type="MARKET",
        order_class="SIMPLE",
        limit_price=None,
        stop_loss_price=326.80,
        take_profit_price=351.05,
        bracket_mode="SYNTHETIC_GUARDRAIL",
    )
    ok, _, err = validate_bracket_and_leverage_invariants([ins])
    assert ok, err


def test_multi_user_isolation_and_cfo_consultation_brief(tmp_path, monkeypatch):
    monkeypatch.setenv("OFFLINE_MODE", "true")
    monkeypatch.setenv("STORAGE_MODE", "JSON")
    monkeypatch.setenv("AGENT_MODE", "RULE")
    monkeypatch.setenv("EXECUTION_MODE", "MANUAL_TICKET")

    ctx = AppContext(
        data_dir=tmp_path / "data",
        price_cache_path=tmp_path / "prices.json",
        macro_cache_path=tmp_path / "macro.json",
    )
    client = TestClient(create_app(ctx))

    scenarios = client.get("/api/scenarios").json()["scenarios"]
    assert len(scenarios) >= 2
    sc_1_id = scenarios[0]["scenario_id"]
    sc_2_id = scenarios[1]["scenario_id"]

    h_a = {"X-Session-ID": "judge_alpha"}
    h_b = {"X-Session-ID": "judge_beta"}

    # Judge A loads Preset 1; Judge B loads Preset 2 and enables drift simulator
    r1 = client.post(f"/api/scenarios/{sc_1_id}/load", headers=h_a)
    r2 = client.post(f"/api/scenarios/{sc_2_id}/load", headers=h_b)
    assert r1.status_code == 200 and r2.status_code == 200
    client.post("/api/demo/drift", json={"enabled": True, "drift_pct": 0.025}, headers=h_b)

    # Judge A's profile & drift state must be completely untouched by Judge B
    prof_a = client.get("/api/umkm/profile", headers=h_a).json()["profile"]
    prof_b = client.get("/api/umkm/profile", headers=h_b).json()["profile"]
    assert prof_a["business_name"] != prof_b["business_name"]
    assert client.get("/api/demo/drift", headers=h_a).json()["enabled"] is False
    assert client.get("/api/demo/drift", headers=h_b).json()["enabled"] is True

    # Run agent with recheck_days=1 and verify CFO Consultation Brief is attached
    run_res = client.post("/api/agent/run", json={"recheck_days": 1}, headers=h_a)
    assert run_res.status_code == 200
    prop = run_res.json()["proposal"]
    assert prop["recheck_days"] == 1
    assert "1. 3-BUCKET SOLVENCY" in prop["consultation_brief"]
    assert "5. PROPOSED MANUAL TICKET" in prop["consultation_brief"]
