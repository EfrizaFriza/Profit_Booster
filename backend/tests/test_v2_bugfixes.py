"""
Regression tests for the 7 v2.1 live-testing bug fixes:
1. Top-level agent tool callables pass copy.deepcopy(fn) cleanly (no RLock pickle error).
2. Staging a new PENDING_APPROVAL proposal or loading a scenario supersedes prior pending proposals.
3. Post-execution liquid_cash_idr is rounded to whole integer Rupiah (no fractional .59 leaks).
4. SELL RDPU in Preset 2 displays the RDPU legacy label instead of SGOV.
5. Simulated price drift (+2.5%) propagates through HybridBrokerAdapter and triggers ABORTED_DRIFT.
6. HOLD_BADGE_TEXT uses the updated No-Trade Band / Anti-Churn Gate copy.
"""
from __future__ import annotations

import copy
from pathlib import Path

from fastapi.testclient import TestClient

from app.adapters.brokers import HybridBrokerAdapter, LiveQuotedPaperAdapter, MockBrokerAdapter
from app.analyst_agent import get_agent_tools
from app.api import AppContext, create_app
from app.models import ProposalStatus
from app.rebalancer import HOLD_BADGE_TEXT


def _make_client(tmp_path: Path) -> tuple[TestClient, AppContext]:
    ctx = AppContext(
        data_dir=tmp_path / "data",
        price_cache_path=tmp_path / "cache" / "prices.json",
        macro_cache_path=tmp_path / "cache" / "macro.json",
    )
    return TestClient(create_app(ctx)), ctx


def test_agent_tools_are_deepcopy_safe():
    tools = get_agent_tools()
    assert len(tools) == 6
    for fn in tools:
        copied = copy.deepcopy(fn)
        assert callable(copied)
        assert copied.__name__ == fn.__name__


def test_duplicate_pending_proposals_are_superseded(tmp_path: Path):
    client, ctx = _make_client(tmp_path)
    assert client.post("/api/scenarios/preset_1_roastery_hedge/load").status_code == 200

    r1 = client.post("/api/agent/run", json={"goal": "Run 1"}).json()
    p1_id = r1["proposal"]["proposal_id"]
    assert ctx.storage.get_proposal(p1_id).status == ProposalStatus.PENDING_APPROVAL

    # Second run supersedes the first PENDING_APPROVAL proposal
    r2 = client.post("/api/agent/run", json={"goal": "Run 2"}).json()
    p2_id = r2["proposal"]["proposal_id"]
    assert p1_id != p2_id
    assert ctx.storage.get_proposal(p1_id).status == ProposalStatus.SUPERSEDED
    assert ctx.storage.get_proposal(p2_id).status == ProposalStatus.PENDING_APPROVAL

    # Loading a new scenario supersedes p2 as well
    assert client.post("/api/scenarios/preset_2_equipment_recall/load").status_code == 200
    assert ctx.storage.get_proposal(p2_id).status == ProposalStatus.SUPERSEDED


def test_preset_1_liquid_cash_idr_rounded_to_integer_after_execution(tmp_path: Path):
    client, _ = _make_client(tmp_path)
    client.post("/api/scenarios/preset_1_roastery_hedge/load")
    run_res = client.post("/api/agent/run", json={"goal": "Hedge import risk"}).json()
    prop_id = run_res["proposal"]["proposal_id"]
    approve_res = client.post(f"/api/proposals/{prop_id}/approve", json={"reason": "OK"})
    assert approve_res.status_code == 200
    prof = client.get("/api/umkm/profile").json()["profile"]
    assert prof["liquid_cash_idr"] == float(round(prof["liquid_cash_idr"]))


def test_preset_2_sell_rdpu_displays_legacy_rdpu_label(tmp_path: Path):
    client, _ = _make_client(tmp_path)
    client.post("/api/scenarios/preset_2_equipment_recall/load")
    run_res = client.post("/api/agent/run", json={"goal": "Emergency recall"}).json()
    rdpu_sells = [
        ins
        for ins in run_res["proposal"]["instructions"]
        if ins["action"] == "SELL" and ins["pluang_ticker"] == "RDPU"
    ]
    assert len(rdpu_sells) >= 1
    assert "RDPU" in rdpu_sells[0]["pluang_alt"]
    assert "Legacy Indonesian Money Market Fund" in rdpu_sells[0]["pluang_alt"]
    assert "SGOV" not in rdpu_sells[0]["pluang_alt"]


def test_hybrid_broker_propagates_simulated_drift(tmp_path: Path):
    singleton = MockBrokerAdapter(price_cache_path=tmp_path / "prices.json")
    etf = LiveQuotedPaperAdapter(price_cache_path=tmp_path / "prices.json", drift_source=singleton)
    hybrid = HybridBrokerAdapter(None, etf, degraded_reason="offline")
    base_px = hybrid.get_quote("SGOV")["mid_price"]
    singleton.set_simulated_drift(True, 0.025)
    drifted = hybrid.get_quote("SGOV")
    assert drifted["simulated_drift_applied"] is True
    assert drifted["mid_price"] > base_px * 1.02


def test_hold_badge_text_updated():
    assert HOLD_BADGE_TEXT == "HOLD • No-Trade Band / Anti-Churn Gate (0 Trades)"
