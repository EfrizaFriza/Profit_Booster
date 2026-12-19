"""
Phase 3 integration & concurrency test suite:
- Broker adapters: MockBrokerAdapter idempotency + drift injector, ManualTicketAdapter RDPU ticket,
  AlpacaPaperAdapter live-URL guard & missing-key error, IndodaxAdapter HMAC-SHA512 & non-custodial withdraw refusal
- MacroSourceAdapters: BPSInflationAdapter, BIRateJisdorAdapter, EconomicCalendarAdapter (<24h volatility flag)
- Agentic 6-Tool Orchestrator + SSE Trace Stream (/api/agent/runs/{run_id}/stream)
- Concurrent multi-thread double-approve idempotency on /api/proposals/{id}/approve
- TTL auto-expiry, live >1% drift guardrail abort, Modify-Cap re-run, Reject, CSV multipart upload, Audit Log
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from app.adapters.brokers import AlpacaPaperAdapter, IndodaxAdapter, ManualTicketAdapter
from app.adapters.macro_sources import (
    BIRateJisdorAdapter,
    BPSInflationAdapter,
    EconomicCalendarAdapter,
)
from app.api import AppContext, create_app
from app.config import FIXTURES_DIR, Bucket
from app.models import ProposalStatus, TradeInstruction


def _make_client(tmp_path) -> tuple[TestClient, AppContext]:
    ctx = AppContext(
        data_dir=tmp_path / "data",
        price_cache_path=tmp_path / "cache" / "prices.json",
        macro_cache_path=tmp_path / "cache" / "macro.json",
    )
    app = create_app(ctx)
    return TestClient(app), ctx


def test_indodax_hmac_sha512_and_non_custodial_withdraw_prohibition():
    adapter = IndodaxAdapter(api_key="test_trade_only_key", secret_key="test_secret_123")
    body, sig = adapter.sign_payload({"method": "getInfo", "timestamp": 1700000000000})
    assert "method=getInfo" in body
    assert len(sig) == 128  # SHA-512 hex digest

    # Strictly prohibit every withdrawal vector
    with pytest.raises(PermissionError, match="NON_CUSTODIAL_VIOLATION"):
        adapter.withdraw()
    with pytest.raises(PermissionError, match="NON_CUSTODIAL_VIOLATION"):
        adapter.sign_payload({"method": "withdrawCoin", "currency": "btc"})
    with pytest.raises(PermissionError, match="NON_CUSTODIAL_VIOLATION"):
        adapter.sign_payload({"method": "withdrawIdr", "amount": 1000000})


def test_alpaca_paper_safety_guards_and_manual_ticket_adapter(monkeypatch):
    monkeypatch.delenv("ALPACA_API_KEY", raising=False)
    monkeypatch.delenv("ALPACA_SECRET_KEY", raising=False)
    with pytest.raises(RuntimeError, match="ALPACA_API_KEY"):
        AlpacaPaperAdapter()

    with pytest.raises(ValueError, match="paper-api.alpaca.markets"):
        AlpacaPaperAdapter(
            api_key="k",
            secret_key="s",
            base_url="https://api.alpaca.markets",
        )

    ticket_broker = ManualTicketAdapter()
    ins = TradeInstruction(
        action="BUY",
        asset=Bucket.HEDGE.value,
        pluang_ticker="SGOV",
        units=5.0,
        total_value=502.5,
        pluang_alt="Reksadana Pasar Uang (RDPU) / SBN",
    )
    receipt = ticket_broker.place_order(ins, idempotency_key="idem_ticket_1")
    assert receipt.status == "TICKET_READY"
    assert receipt.manual_ticket is not None
    assert "13:00 WIB" in receipt.manual_ticket["cutoff_reminder_wib"]
    # Idempotent replay returns identical ticket order_id
    replay = ticket_broker.place_order(ins, idempotency_key="idem_ticket_1")
    assert replay.order_id == receipt.order_id


def test_indonesian_and_calendar_macro_adapters():
    bps = BPSInflationAdapter(offline=True, cache={"bps_cpi_id": {"value": {"ihk_yoy_pct": 3.18}}})
    dp_bps = bps.fetch()
    assert dp_bps.available is True
    assert dp_bps.stale is True
    assert dp_bps.source_url is not None

    bi = BIRateJisdorAdapter(
        offline=True,
        cache={"bi_jisdor": {"value": {"bi_rate_pct": 6.25, "jisdor_usd_idr": 16850.0}}},
    )
    dp_bi = bi.fetch(fed_funds_rate=4.38)
    assert dp_bi.available is True
    assert dp_bi.value["bi_fed_spread_bp"] == pytest.approx(187.0)

    # < 24h before 2027-01-27 18:00 UTC FOMC decision -> raises event_volatility_window=True
    cal = EconomicCalendarAdapter(
        today=date(2027, 1, 27),
        now_dt=datetime(2027, 1, 27, 6, 0, tzinfo=timezone.utc),
    )
    dp_cal = cal.fetch()
    assert dp_cal.value["event_volatility_window"] is True
    assert "2027-10-27" in dp_cal.value["skipped_non_rate_sessions"]


def test_end_to_end_api_all_3_scenarios_sse_trace_and_concurrent_idempotency(tmp_path):
    client, ctx = _make_client(tmp_path)

    # 1. Health endpoint reflects offline safe defaults
    health = client.get("/api/health").json()
    assert health["status"] == "ok"
    assert health["offline_mode"] is True
    assert health["execution_mode"] == "MOCK"
    assert health["active_agent_engine"] == "RULE_FALLBACK"

    # 2. List scenarios & run Preset 1 (Proactive Hedge)
    scenarios = client.get("/api/scenarios").json()["scenarios"]
    assert len(scenarios) == 3

    load_r1 = client.post("/api/scenarios/preset_1_roastery_hedge/load")
    assert load_r1.status_code == 200
    assert load_r1.json()["solvency"]["circuit_breaker_state"] == "HEALTHY"

    run_r1 = client.post("/api/agent/run", json={"goal": "Hedge roastery import COGS risk"}).json()
    run_id = run_r1["run_id"]
    prop_1 = run_r1["proposal"]
    assert prop_1["mode"] == "PROACTIVE_HEDGE"
    assert prop_1["status"] == "PENDING_APPROVAL"

    # Verify all 6 deterministic tools were called and logged in trace events
    tool_calls = [e["tool_name"] for e in run_r1["events"] if e["event_type"] == "TOOL_CALL"]
    assert tool_calls == [
        "assess_umkm_solvency",
        "get_macro_snapshot",
        "evaluate_macro_catalysts",
        "compute_target_allocation",
        "generate_rebalance_proposal",
        "stage_hitl_approval",
    ]

    # Verify SSE streaming endpoint streams trace events and terminates with event: done
    with client.stream("GET", f"/api/agent/runs/{run_id}/stream") as sse_resp:
        assert sse_resp.status_code == 200
        body = "".join(sse_resp.iter_text())
        assert "event: trace" in body
        assert "assess_umkm_solvency" in body
        assert "HITL_PAUSE" in body
        assert "event: done" in body

    # 3. Concurrent multi-thread double-approve idempotency stress test!
    prop_id = prop_1["proposal_id"]

    def _approve_worker(_: int):
        r = client.post(f"/api/proposals/{prop_id}/approve", json={"reason": "Concurrent click"})
        assert r.status_code == 200
        return r.json()

    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(_approve_worker, range(6)))

    fresh_commits = [r for r in results if r["idempotent_replay"] is False]
    replays = [r for r in results if r["idempotent_replay"] is True]
    assert len(fresh_commits) == 1
    assert len(replays) == 5
    first_order_ids = [rec["order_id"] for rec in fresh_commits[0]["proposal"]["receipts"]]
    assert len(first_order_ids) > 0
    for rep in replays:
        assert [rec["order_id"] for rec in rep["proposal"]["receipts"]] == first_order_ids

    # Post-execution Bucket 1 floor remained strictly untouched
    post_port = client.get("/api/portfolio").json()
    assert post_port["solvency"]["liquid_cash_idr"] >= post_port["solvency"]["bucket_1_floor_idr"] - 1.0

    # 4. Preset 2 (Urgent Equipment Failure -> Emergency Recall)
    client.post("/api/scenarios/preset_2_equipment_recall/load")
    run_r2 = client.post("/api/agent/run", json={"goal": "Handle emergency boiler repair cash shortfall"}).json()
    prop_2 = run_r2["proposal"]
    assert prop_2["mode"] == "EMERGENCY_RECALL"
    assert not any(i["action"] == "BUY" for i in prop_2["instructions"])
    app_r2 = client.post(f"/api/proposals/{prop_2['proposal_id']}/approve").json()
    assert app_r2["proposal"]["status"] == "EXECUTED"
    restored_sol = client.get("/api/portfolio").json()["solvency"]
    assert restored_sol["circuit_breaker_state"] == "HEALTHY"

    # 5. Preset 3 (Calm Market Week -> Friction-Aware HOLD)
    client.post("/api/scenarios/preset_3_calm_hold/load")
    run_r3 = client.post("/api/agent/run", json={"goal": "Weekly treasury review"}).json()
    prop_3 = run_r3["proposal"]
    assert prop_3["mode"] == "HOLD_NO_ACTION"
    assert all(i["action"] == "HOLD" for i in prop_3["instructions"])


def test_api_drift_simulator_abort_ttl_expiry_modify_cap_reject_and_csv(tmp_path):
    client, ctx = _make_client(tmp_path)

    # 1. Interactive Drift Simulator (>1.0% slippage) -> ABORTED_DRIFT
    client.post("/api/scenarios/preset_1_roastery_hedge/load")
    prop_drift = client.post("/api/agent/run").json()["proposal"]
    drift_toggle = client.post("/api/demo/drift", json={"enabled": True, "drift_pct": 0.025}).json()
    assert drift_toggle["enabled"] is True

    drift_res = client.post(f"/api/proposals/{prop_drift['proposal_id']}/approve").json()
    assert drift_res["aborted"] is True
    assert drift_res["proposal"]["status"] == ProposalStatus.ABORTED_DRIFT.value
    assert len(drift_res["proposal"]["receipts"]) == 0
    client.post("/api/demo/drift", json={"enabled": False})

    # 2. Modify-Cap re-runs deterministic allocator with human cap override
    prop_orig = client.post("/api/agent/run").json()["proposal"]
    mod_res = client.post(
        f"/api/proposals/{prop_orig['proposal_id']}/modify-cap",
        json={"max_deployed_cap_pct": 40.0, "reason": "Conservative pre-Ramadan buffer"},
    ).json()
    assert mod_res["superseded_proposal_id"] == prop_orig["proposal_id"]
    assert mod_res["proposal"]["cap_override_pct"] == 40.0
    assert mod_res["proposal"]["status"] == "PENDING_APPROVAL"

    # 3. Reject leaves portfolio untouched
    rej_res = client.post(
        f"/api/proposals/{mod_res['proposal']['proposal_id']}/reject",
        json={"reason": "Hold cash for supplier negotiation"},
    ).json()
    assert rej_res["proposal"]["status"] == "REJECTED"

    # 4. TTL Expiry -> EXPIRED
    prop_ttl = client.post("/api/agent/run").json()["proposal"]

    def _backdate(cur):
        past = (datetime.now(timezone.utc) - timedelta(minutes=15)).isoformat(timespec="seconds")
        return cur.model_copy(update={"expires_at": past}), None

    ctx.storage.mutate_proposal_atomic(prop_ttl["proposal_id"], _backdate)
    listed = client.get("/api/proposals").json()["proposals"]
    expired_item = next(p for p in listed if p["proposal_id"] == prop_ttl["proposal_id"])
    assert expired_item["status"] == "EXPIRED"

    # 5. CSV multipart upload + Audit Log check
    csv_bytes = (FIXTURES_DIR / "umkm_equipment_failure.csv").read_bytes()
    up_res = client.post(
        "/api/umkm/upload-csv",
        files={"file": ("umkm_equipment_failure.csv", csv_bytes, "text/csv")},
    )
    assert up_res.status_code == 200
    assert up_res.json()["solvency"]["runway_breach"] is True

    audit = client.get("/api/audit-log").json()["entries"]
    assert len(audit) >= 6
