"""Unit tests for direct google-genai Interactions API tool-calling loop (gemini-3.5-flash-lite)."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from app.analyst_agent import (
    _ACTIVE_RUN_LOCK,
    _ACTIVE_RUN_REGISTRY,
    _RUN_CTX,
    TraceEmitter,
    TreasuryToolWorkspace,
    _run_gemini_interactions_loop,
)
from app.api import AppContext
from app.config import get_agent_model
from app.models import AgentTraceEventType


class FakeInteractionsClient:
    def __init__(self, responses: list[SimpleNamespace]):
        self._responses = list(responses)
        self.calls: list[dict] = []
        self.interactions = self

    def create(self, **kwargs):
        self.calls.append(kwargs)
        return self._responses.pop(0)


def test_default_model_is_gemini_35_flash_lite(monkeypatch):
    monkeypatch.delenv("PROFIT_BOOSTER_MODEL", raising=False)
    assert get_agent_model() == "gemini-3.5-flash-lite"


def test_interactions_loop_parallel_calls_thoughts_and_no_penalties(tmp_path: Path):
    ctx = AppContext(
        data_dir=tmp_path / "data",
        price_cache_path=tmp_path / "cache" / "prices.json",
        macro_cache_path=tmp_path / "cache" / "macro.json",
    )
    emitter = TraceEmitter(run_id="run_gi_test", storage=ctx.storage)
    ws = TreasuryToolWorkspace(
        run_id="run_gi_test",
        user_goal="Protect payroll and hedge import risk",
        storage=ctx.storage,
        emitter=emitter,
        agent_engine_label="GEMINI_INTERACTIONS",
        offline=True,
        broker_mode="MOCK",
        broker_fee_profile="MOCK",
        price_cache_path=ctx.price_cache_path,
        macro_cache_path=ctx.macro_cache_path,
    )

    turn1 = SimpleNamespace(
        id="int_1",
        steps=[
            SimpleNamespace(type="thought", text="Batching solvency and macro snapshot in parallel."),
            SimpleNamespace(type="function_call", id="fc_1", name="assess_umkm_solvency", args={"profile_id": "active"}),
            SimpleNamespace(type="function_call", id="fc_2", name="get_macro_snapshot", args={}),
        ],
        output_text=None,
    )
    turn2 = SimpleNamespace(
        id="int_2",
        steps=[
            SimpleNamespace(type="thought", text="All required context gathered."),
        ],
        output_text="Bucket 1 runway is healthy. Allocating surplus to hard-currency reserves.",
    )
    client = FakeInteractionsClient([turn1, turn2])

    tok = _RUN_CTX.set(ws)
    with _ACTIVE_RUN_LOCK:
        _ACTIVE_RUN_REGISTRY[ws.run_id] = ws
        _ACTIVE_RUN_REGISTRY["_latest"] = ws
    try:
        out_text = _run_gemini_interactions_loop(
            client=client,
            model="gemini-3.5-flash-lite",
            user_goal="Hedge import risk",
            emitter=emitter,
            timeout_sec=30.0,
            max_turns=8,
        )
    finally:
        _RUN_CTX.reset(tok)
        with _ACTIVE_RUN_LOCK:
            _ACTIVE_RUN_REGISTRY.pop(ws.run_id, None)
            _ACTIVE_RUN_REGISTRY.pop("_latest", None)

    assert len(client.calls) == 2
    assert out_text == "Bucket 1 runway is healthy. Allocating surplus to hard-currency reserves."
    # Chaining & tools passed on every turn
    assert client.calls[1]["previous_interaction_id"] == "int_1"
    assert len(client.calls[0]["tools"]) == 6
    assert len(client.calls[1]["tools"]) == 6
    # Parallel function_result items returned in turn 2 input
    assert len(client.calls[1]["input"]) == 2
    assert client.calls[1]["input"][0]["type"] == "function_result"
    assert client.calls[1]["input"][0]["call_id"] == "fc_1"
    assert client.calls[1]["input"][1]["call_id"] == "fc_2"
    # Model-specific constraints: thinking_level=medium, NO unsupported penalty params
    for call in client.calls:
        gc = call["generation_config"]
        assert gc == {"thinking_level": "medium", "max_output_tokens": 1024}
        for bad in ("temperature", "top_p", "top_k", "frequency_penalty", "presence_penalty"):
            assert bad not in gc
    # Thought steps captured into Glass Box trace
    thought_events = [e for e in emitter.events if e.event_type == AgentTraceEventType.THOUGHT]
    assert any("Batching solvency" in e.detail for e in thought_events)


def test_extract_call_args_and_defensive_tool_aliases(tmp_path: Path):
    from app.analyst_agent import _extract_call_args, tool_compute_target_allocation

    assert _extract_call_args(SimpleNamespace(arguments={"regime": "Risk-Off", "conviction_score": 0.7})) == {
        "regime": "Risk-Off",
        "conviction_score": 0.7,
    }
    assert _extract_call_args(SimpleNamespace(arguments='{"regime": "Neutral", "conviction_score": 0.5}')) == {
        "regime": "Neutral",
        "conviction_score": 0.5,
    }
    assert _extract_call_args(SimpleNamespace(args={"profile_id": "active"})) == {"profile_id": "active"}

    ctx = AppContext(
        data_dir=tmp_path / "data",
        price_cache_path=tmp_path / "cache" / "prices.json",
        macro_cache_path=tmp_path / "cache" / "macro.json",
    )
    emitter = TraceEmitter(run_id="run_alias_test", storage=ctx.storage)
    ws = TreasuryToolWorkspace(
        run_id="run_alias_test",
        user_goal="Alias test",
        storage=ctx.storage,
        emitter=emitter,
        agent_engine_label="GEMINI_INTERACTIONS",
        offline=True,
        broker_mode="MOCK",
        broker_fee_profile="MOCK",
        price_cache_path=ctx.price_cache_path,
        macro_cache_path=ctx.macro_cache_path,
    )
    tok = _RUN_CTX.set(ws)
    with _ACTIVE_RUN_LOCK:
        _ACTIVE_RUN_REGISTRY[ws.run_id] = ws
        _ACTIVE_RUN_REGISTRY["_latest"] = ws
    try:
        ws.assess_umkm_solvency("active")
        res_empty = tool_compute_target_allocation()
        assert "target_allocations" in res_empty
        res_alias = tool_compute_target_allocation(macro_regime="Risk-Off", conviction=0.72)
        assert res_alias["macro_regime"] == "Risk-Off"
        assert res_alias["conviction_score"] == 0.72
    finally:
        _RUN_CTX.reset(tok)
        with _ACTIVE_RUN_LOCK:
            _ACTIVE_RUN_REGISTRY.pop(ws.run_id, None)
            _ACTIVE_RUN_REGISTRY.pop("_latest", None)


def test_loop_breaks_immediately_after_stage_hitl_approval(tmp_path: Path):
    ctx = AppContext(
        data_dir=tmp_path / "data",
        price_cache_path=tmp_path / "cache" / "prices.json",
        macro_cache_path=tmp_path / "cache" / "macro.json",
    )
    emitter = TraceEmitter(run_id="run_break_test", storage=ctx.storage)
    ws = TreasuryToolWorkspace(
        run_id="run_break_test",
        user_goal="Break immediately test",
        storage=ctx.storage,
        emitter=emitter,
        agent_engine_label="GEMINI_INTERACTIONS",
        offline=True,
        broker_mode="MOCK",
        broker_fee_profile="MOCK",
        price_cache_path=ctx.price_cache_path,
        macro_cache_path=ctx.macro_cache_path,
    )
    turn1 = SimpleNamespace(
        id="int_stage_1",
        steps=[
            SimpleNamespace(
                type="function_call",
                id="fc_stage",
                name="stage_hitl_approval",
                arguments={"rationale": "Bucket 1 runway is protected. Surplus stays in short-duration reserves."},
            )
        ],
        output_text=None,
    )
    # Provide a sentinel turn2 that must NEVER be called
    turn2 = SimpleNamespace(id="int_should_not_run", steps=[], output_text="SHOULD NOT RUN")
    client = FakeInteractionsClient([turn1, turn2])

    tok = _RUN_CTX.set(ws)
    with _ACTIVE_RUN_LOCK:
        _ACTIVE_RUN_REGISTRY[ws.run_id] = ws
        _ACTIVE_RUN_REGISTRY["_latest"] = ws
    try:
        out = _run_gemini_interactions_loop(
            client=client,
            model="gemini-3.5-flash-lite",
            user_goal="Stage immediately",
            emitter=emitter,
            timeout_sec=30.0,
            max_turns=8,
        )
    finally:
        _RUN_CTX.reset(tok)
        with _ACTIVE_RUN_LOCK:
            _ACTIVE_RUN_REGISTRY.pop(ws.run_id, None)
            _ACTIVE_RUN_REGISTRY.pop("_latest", None)

    assert out is None
    assert len(client.calls) == 1  # Zero extra LLM call after stage_hitl_approval!
    assert ws.staged_proposal is not None
    assert "Bucket 1 runway is protected." in ws.staged_proposal.rationale


def test_preset_3_resets_macro_cache_without_preset_1_bleed(tmp_path: Path):
    import json
    from app.scenarios import apply_scenario_to_runtime

    data_dir = tmp_path / "data"
    price_cache = tmp_path / "cache" / "prices.json"
    macro_cache = tmp_path / "cache" / "macro.json"
    ctx = AppContext(data_dir=data_dir, price_cache_path=price_cache, macro_cache_path=macro_cache)

    apply_scenario_to_runtime("preset_1_roastery_hedge", storage=ctx.storage, price_cache_path=price_cache, macro_cache_path=macro_cache)
    p1_macro = json.loads(macro_cache.read_text(encoding="utf-8"))
    assert p1_macro["bi_jisdor"]["value"]["jisdor_usd_idr"] == 18400.0
    assert p1_macro["bps_cpi_id"]["value"]["ihk_yoy_pct"] == 3.24

    apply_scenario_to_runtime("preset_3_calm_hold", storage=ctx.storage, price_cache_path=price_cache, macro_cache_path=macro_cache)
    p3_macro = json.loads(macro_cache.read_text(encoding="utf-8"))
    assert p3_macro["bi_jisdor"]["value"]["jisdor_usd_idr"] == 17950.0
    assert p3_macro["bps_cpi_id"]["value"]["ihk_yoy_pct"] == 2.48
