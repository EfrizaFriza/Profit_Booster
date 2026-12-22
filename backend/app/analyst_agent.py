"""
Autonomous Tool-Calling Treasury Copilot Agent (`analyst_agent.py`).

Upgraded from Profit Booster v1.0 for Tech League 2026:
- Orchestrates 6 deterministic Python tools (zero LLM arithmetic):
    1. ``assess_umkm_solvency(profile_id)``
    2. ``get_macro_snapshot()``
    3. ``evaluate_macro_catalysts()``
    4. ``compute_target_allocation(regime, conviction_score, rationale)``
    5. ``generate_rebalance_proposal(broker_mode)``
    6. ``stage_hitl_approval()``
- Emits structured ``AgentTraceEvent`` objects at every step:
  ``TRIGGER -> THOUGHT -> SUBTASK_PLAN -> TOOL_CALL -> TOOL_RESULT -> GUARDRAIL_CHECK -> HITL_PAUSE``
- Primary engine: ``google-antigravity==0.1.21`` ``Agent(LocalAgentConfig(tools=[...]))``
  when ``OFFLINE_MODE=false`` and ``GEMINI_API_KEY`` is configured.
- Safe Fallback Chain: When ``OFFLINE_MODE=true``, no ``GEMINI_API_KEY`` is set, or
  quota/timeout occurs, transparently falls back to ``RuleBasedAgentRunner``
  (flagging ``agent_engine="RULE_FALLBACK"``) while executing the **exact same 6 Python
  tools** and emitting full tool-execution traces.
"""
from __future__ import annotations

import asyncio
import contextvars
import json
import logging
import os
import re
import threading
import time
import uuid
from dataclasses import dataclass
from typing import Any, Callable, Optional

from pydantic import ValidationError

from app.adapters.storage import StorageAdapter
from app.allocator import compute_allocation_plan
from app.config import (
    ASSET_REGISTRY,
    LLM_MAX_RETRIES,
    LLM_TIMEOUT_SEC,
    MACRO_CACHE_PATH,
    PRICE_CACHE_PATH,
    PROPOSAL_TTL_SECONDS,
    TRANSLATION_TABLE,
    AgentMode,
    Bucket,
    get_agent_model,
    get_llm_timeout_sec,
    get_runtime_settings,
)
from app.data_ingestion import MacroDataIngestor, evaluate_macro_catalysts_from_snapshot
from app.guardrails import compute_expiry_iso, validate_bracket_and_leverage_invariants
from app.models import (
    AgentTraceEvent,
    AgentTraceEventType,
    AllocationPlan,
    AnalysisResult,
    AnalystOutput,
    AuditLogEntry,
    ExecutionProposal,
    MacroCatalyst,
    MacroRegime,
    MacroSnapshot,
    ProposalStatus,
    SolvencyAssessment,
    UMKMProfile,
    Valuation,
    utc_now_iso,
)
from app.portfolio_manager import PortfolioManager, YFinancePriceProvider
from app.rebalancer import RebalanceOutcome, generate_rebalance_outcome
from app.solvency import assess_solvency

from app.consultation_brief import generate_consultation_brief
from app.spot_policy import compute_spot_policy

log = logging.getLogger(__name__)

# --------------------------------------------------------------------------- #
# Structured Regime Classifier (Preserved + Upgraded for CLI & Rule Fallback)
# --------------------------------------------------------------------------- #
SYSTEM_INSTRUCTIONS = """\
You are a disciplined Solvency-First Treasury Strategist advising Indonesian UMKMs.
Working-capital solvency (Bucket 1 IDR Runway) is protected by deterministic Python guardrails.
Classify the macro/FX regime for deployable excess surplus (Bucket 2 + Bucket 3) and output
a single JSON object with keys: "macro_regime", "target_allocations", "conviction_score", "rationale".
Do not use abbreviations with periods (write "US" not "U.S."). Output raw JSON only.
"""

AGENTIC_COPILOT_INSTRUCTIONS = """\
You are the Solvency-First Autonomous Treasury Copilot for Indonesian UMKMs.
You NEVER perform monetary, fee, tax, or allocation math yourself. Execute these 6 deterministic
Python tools with minimal latency by batching independent calls in parallel:
  - Turn 1 (parallel): call assess_umkm_solvency("active") AND get_macro_snapshot() together.
  - Turn 2 (parallel): call evaluate_macro_catalysts() AND compute_target_allocation(regime, conviction_score, rationale)
      (regime in: "Risk-On", "Risk-Off", "Inflationary-Shock", "Neutral"; conviction_score in [0.0, 1.0]; concise 2-sentence rationale, write "US" not "U.S.").
  - Turn 3 (parallel): call generate_rebalance_proposal("") AND stage_hitl_approval().
Never repeat or re-call an already completed tool. Never claim trades are already executed.
Your final response after calling stage_hitl_approval MUST be plain text ONLY (no Markdown headers ###, no bold **, no bullets, no horizontal rules), strictly 2 concise sentences summarizing the macro catalyst and solvency-protected treasury action.
"""

LLM_RESPONSE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "macro_regime": {"type": "string", "enum": [r.value for r in MacroRegime]},
        "target_allocations": {
            "type": "object",
            "properties": {b.value: {"type": "number", "minimum": 0, "maximum": 100} for b in Bucket},
            "required": [b.value for b in Bucket],
        },
        "conviction_score": {"type": "number", "minimum": 0, "maximum": 1},
        "rationale": {"type": "string"},
    },
    "required": ["macro_regime", "target_allocations", "conviction_score", "rationale"],
}


def build_prompt(snapshot: MacroSnapshot, current_weights: dict[str, float]) -> str:
    payload = {
        "macro_snapshot": snapshot.compact_for_llm(),
        "current_portfolio_weights_pct": {k: round(v, 2) for k, v in current_weights.items()},
        "allowed_buckets": [b.value for b in Bucket],
    }
    return (
        "Analyse the following macro & Indonesian FX snapshot and respond with the JSON object "
        "described in your instructions.\n\n" + json.dumps(payload, indent=2, default=str)
    )


_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)```", re.DOTALL | re.IGNORECASE)


def extract_json(raw: str) -> dict[str, Any]:
    text = raw.strip()
    m = _FENCE_RE.search(text)
    if m:
        text = m.group(1).strip()
    if not text.startswith("{"):
        start, end = text.find("{"), text.rfind("}")
        if start == -1 or end <= start:
            raise ValueError("No JSON object found in LLM response")
        text = text[start : end + 1]
    return json.loads(text)


def parse_analyst_payload(payload: Any) -> AnalystOutput:
    data = extract_json(payload) if isinstance(payload, str) else payload
    if not isinstance(data, dict):
        raise ValueError(f"Expected a JSON object, got {type(data).__name__}")
    return AnalystOutput.model_validate(data)


class LLMUnavailable(RuntimeError):
    pass


class GeminiInteractionsAnalyst:
    """Direct Google AI Studio (`google-genai` Interactions API) probe & helper."""

    def __init__(self, api_key: Optional[str] = None, offline: Optional[bool] = None):
        self.api_key = (api_key or os.getenv("GEMINI_API_KEY") or "").strip() or None
        self.offline = get_runtime_settings().offline_mode if offline is None else bool(offline)

    def is_configured(self) -> tuple[bool, str]:
        if self.offline:
            return False, "OFFLINE_MODE=true (zero outbound network policy)"
        try:
            import google.genai  # noqa: F401
        except ImportError:
            return False, "google-genai SDK not installed"
        if not self.api_key:
            return False, "GEMINI_API_KEY not set"
        return True, "ok"


AntigravityAnalyst = GeminiInteractionsAnalyst  # Backwards-compatible alias for api.py imports


GEMINI_INTERACTIONS_TOOL_DECLARATIONS: list[dict[str, Any]] = [
    {
        "type": "function",
        "name": "assess_umkm_solvency",
        "description": "Assess UMKM 3-Bucket solvency waterfall and operational IDR runway firewall.",
        "parameters": {
            "type": "object",
            "properties": {"profile_id": {"type": "string", "description": "Use 'active'."}},
        },
    },
    {
        "type": "function",
        "name": "get_macro_snapshot",
        "description": "Fetch or load cached US & Indonesian macro indicators (compact summary).",
        "parameters": {"type": "object", "properties": {}},
    },
    {
        "type": "function",
        "name": "evaluate_macro_catalysts",
        "description": "Extract cited macro & FX vulnerability catalysts with provenance.",
        "parameters": {"type": "object", "properties": {}},
    },
    {
        "type": "function",
        "name": "compute_target_allocation",
        "description": "Compute deterministic target allocation weights across global sovereign & FX sleeves.",
        "parameters": {
            "type": "object",
            "properties": {
                "regime": {"type": "string", "enum": ["Risk-On", "Risk-Off", "Inflationary-Shock", "Neutral"]},
                "conviction_score": {"type": "number"},
                "rationale": {"type": "string"},
            },
            "required": ["regime", "conviction_score"],
        },
    },
    {
        "type": "function",
        "name": "generate_rebalance_proposal",
        "description": "Generate deterministic SELL -> BUY -> HOLD rebalance orders with ATR brackets & friction math.",
        "parameters": {
            "type": "object",
            "properties": {"broker_mode": {"type": "string"}},
        },
    },
    {
        "type": "function",
        "name": "stage_hitl_approval",
        "description": "Persist the ExecutionProposal in PENDING_APPROVAL state for Human-in-the-Loop review.",
        "parameters": {
            "type": "object",
            "properties": {
                "rationale": {
                    "type": "string",
                    "description": "Plain-text 2-sentence treasury strategy rationale summarizing the macro catalyst and solvency-protected action; no Markdown.",
                }
            },
        },
    },
]


def _clean_rationale(text: str, max_len: int = 420) -> str:
    """Strip Markdown tokens, collapse whitespace, and truncate on a sentence or word boundary."""
    cleaned = re.sub(r"(?m)^\s{0,3}(?:#{1,6}\s+|[-*+]\s+|---+\s*$)", "", text)
    cleaned = re.sub(r"[*_`]+", "", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    if len(cleaned) <= max_len:
        return cleaned
    cut = cleaned[:max_len]
    last_dot = max(cut.rfind(". "), cut.rfind(".\n"))
    if last_dot >= max_len // 2:
        return cut[: last_dot + 1].strip()
    last_space = cut.rfind(" ")
    if last_space > 0:
        return cut[:last_space].rstrip(" ,;:-") + "."
    return cut


def _extract_call_args(step: Any) -> dict[str, Any]:
    """Extract function_call arguments from google-genai Interactions API steps (.arguments or .args)."""
    raw: Any = None
    for attr in ("arguments", "args"):
        val = getattr(step, attr, None)
        if val is not None:
            raw = val
            break
    if raw is None and hasattr(step, "model_dump"):
        dumped = step.model_dump()
        if isinstance(dumped, dict):
            raw = dumped.get("arguments") or dumped.get("args")
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw)
            return parsed if isinstance(parsed, dict) else {}
        except ValueError:
            return {}
    if isinstance(raw, dict):
        return dict(raw)
    return {}


def _run_gemini_interactions_loop(
    *,
    client: Any,
    model: str,
    user_goal: str,
    emitter: TraceEmitter,
    timeout_sec: float,
    max_turns: int = 8,
) -> Optional[str]:
    """Execute multi-turn tool-calling loop via google-genai Interactions API."""
    tool_dispatch: dict[str, Callable[..., Any]] = {
        "assess_umkm_solvency": tool_assess_umkm_solvency,
        "get_macro_snapshot": tool_get_macro_snapshot,
        "evaluate_macro_catalysts": tool_evaluate_macro_catalysts,
        "compute_target_allocation": tool_compute_target_allocation,
        "generate_rebalance_proposal": tool_generate_rebalance_proposal,
        "stage_hitl_approval": tool_stage_hitl_approval,
    }
    gen_cfg = {"thinking_level": "medium", "max_output_tokens": 1024}
    deadline = time.monotonic() + timeout_sec
    remaining_sec = max(5.0, min(30.0, timeout_sec))
    interaction = client.interactions.create(
        model=model,
        system_instruction=AGENTIC_COPILOT_INSTRUCTIONS,
        input=f"Execute treasury analysis and stage a HITL proposal for this UMKM goal: {user_goal}",
        tools=GEMINI_INTERACTIONS_TOOL_DECLARATIONS,
        generation_config=gen_cfg,
        timeout=remaining_sec,
    )
    turns = 1
    while turns < max_turns:
        if time.monotonic() >= deadline:
            raise TimeoutError(f"Exceeded {timeout_sec:.0f}s budget during Gemini Interactions turn {turns}")
        steps = list(getattr(interaction, "steps", None) or [])
        for step in steps:
            if getattr(step, "type", None) == "thought":
                text = getattr(step, "text", None) or getattr(step, "summary", None) or ""
                if str(text).strip():
                    emitter.emit(
                        AgentTraceEventType.THOUGHT,
                        "Gemini Reasoning Step",
                        str(text).strip()[:500],
                    )
        fn_calls = [s for s in steps if getattr(s, "type", None) == "function_call"]
        if not fn_calls:
            break
        fn_results: list[dict[str, Any]] = []
        staged_now = False
        for fc in fn_calls:
            fn_name = str(getattr(fc, "name", ""))
            call_id = str(getattr(fc, "id", ""))
            fn_args = _extract_call_args(fc)
            fn = tool_dispatch.get(fn_name)
            if fn is None:
                compact_out: Any = {"error": f"Unknown tool '{fn_name}'"}
            else:
                try:
                    compact_out = fn(**fn_args)
                    if fn_name == "stage_hitl_approval":
                        staged_now = True
                except TypeError as exc:
                    compact_out = {"error": f"Argument error calling {fn_name}: {exc}"}
            serialized = json.dumps(compact_out, default=str)[:2400]
            fn_results.append(
                {
                    "type": "function_result",
                    "name": fn_name,
                    "call_id": call_id,
                    "result": [{"type": "text", "text": serialized}],
                }
            )
        if staged_now:
            # Stop immediately once the proposal is staged — never send a post-stage LLM turn!
            return None
        remaining_sec = max(5.0, min(30.0, deadline - time.monotonic()))
        interaction = client.interactions.create(
            model=model,
            previous_interaction_id=getattr(interaction, "id", None),
            input=fn_results,
            tools=GEMINI_INTERACTIONS_TOOL_DECLARATIONS,
            generation_config=gen_cfg,
            timeout=remaining_sec,
        )
        turns += 1
    return getattr(interaction, "output_text", None)


class _LegacyAntigravityPlaceholder:
    """Removed legacy wrapper kept for reference only."""

    source = "antigravity-llm"

    def __init__(
        self,
        model: Optional[str] = None,
        api_key: Optional[str] = None,
        timeout: float = LLM_TIMEOUT_SEC,
        max_retries: int = LLM_MAX_RETRIES,
        offline: Optional[bool] = None,
    ):
        self.model = model or os.getenv("PROFIT_BOOSTER_MODEL") or None
        self.api_key = api_key or os.getenv("GEMINI_API_KEY") or None
        self.timeout = timeout
        self.max_retries = max_retries
        self.offline = get_runtime_settings().offline_mode if offline is None else bool(offline)

    def is_configured(self) -> tuple[bool, str]:
        if self.offline:
            return False, "OFFLINE_MODE=true (zero outbound network policy)"
        try:
            import google.antigravity  # noqa: F401
        except ImportError:
            return False, "google-antigravity SDK not installed"
        if not self.api_key and os.getenv("GOOGLE_GENAI_USE_VERTEXAI", "").lower() not in ("1", "true"):
            return False, "GEMINI_API_KEY not set"
        return True, "ok"

    def _build_config(self):
        from google.antigravity import AgentBehavior, CapabilitiesConfig, LocalAgentConfig

        kwargs: dict[str, Any] = dict(
            system_instructions=SYSTEM_INSTRUCTIONS,
            capabilities=CapabilitiesConfig(
                enabled_tools=[],
                enable_subagents=False,
                agent_behavior=AgentBehavior.MINIMAL,
            ),
            response_schema=LLM_RESPONSE_SCHEMA,
        )
        if self.model:
            kwargs["model"] = self.model
        if self.api_key:
            kwargs["api_key"] = self.api_key
        return LocalAgentConfig(**kwargs)

    async def _converse(self, prompt: str) -> list[tuple[int, Optional[AnalystOutput], Optional[str]]]:
        from google.antigravity import Agent

        attempts: list[tuple[int, Optional[AnalystOutput], Optional[str]]] = []
        async with Agent(self._build_config()) as agent:
            message = prompt
            for attempt in range(1, self.max_retries + 2):
                response = await agent.chat(message)
                text = await response.text()
                structured = await response.structured_output()
                try:
                    output = parse_analyst_payload(structured if structured else text)
                    attempts.append((attempt, output, None))
                    return attempts
                except (ValidationError, ValueError, json.JSONDecodeError) as exc:
                    err = str(exc)
                    attempts.append((attempt, None, err))
                    message = (
                        "Your previous answer failed validation with this error:\n"
                        f"{err}\n\nReturn ONLY the corrected JSON object."
                    )
        return attempts

    def analyze(self, snapshot: MacroSnapshot, current_weights: dict[str, float]) -> AnalysisResult:
        ok, reason = self.is_configured()
        if not ok:
            raise LLMUnavailable(reason)
        prompt = build_prompt(snapshot, current_weights)
        try:
            attempts = asyncio.run(asyncio.wait_for(self._converse(prompt), timeout=self.timeout))
        except asyncio.TimeoutError as exc:
            raise LLMUnavailable(f"LLM timed out after {self.timeout:.0f}s") from exc
        except LLMUnavailable:
            raise
        except Exception as exc:
            raise LLMUnavailable(f"{type(exc).__name__}: {exc}") from exc
        n, output, _ = attempts[-1]
        if output is None:
            raise LLMUnavailable(f"LLM failed schema validation after {n} attempts: {attempts[-1][2]}")
        notes = [f"validation retry: {e}" for _, _, e in attempts if e]
        return AnalysisResult(output=output, source="antigravity-llm", attempts=n, notes=notes)


def _get(dp_value: Any, *keys: str) -> Optional[float]:
    cur = dp_value
    for k in keys:
        if not isinstance(cur, dict) or cur.get(k) is None:
            return None
        cur = cur[k]
    try:
        return float(cur)
    except (TypeError, ValueError):
        return None


REGIME_ALLOCATIONS: dict[MacroRegime, dict[Bucket, float]] = {
    MacroRegime.RISK_ON: {
        Bucket.HEDGE: 25.0,
        Bucket.TIPS: 0.0,
        Bucket.GOLD: 14.0,
        Bucket.USD_HEDGE: 10.0,
        Bucket.JPY_HEDGE: 0.0,
        Bucket.CHF_HEDGE: 0.0,
        Bucket.EX_US_BONDS: 11.0,
        Bucket.RISK_ON: 24.0,
        Bucket.CRYPTO: 6.0,
    },
    MacroRegime.RISK_OFF: {
        Bucket.HEDGE: 34.0,
        Bucket.TIPS: 6.0,
        Bucket.GOLD: 24.0,
        Bucket.USD_HEDGE: 0.0,
        Bucket.JPY_HEDGE: 14.0,
        Bucket.CHF_HEDGE: 12.0,
        Bucket.EX_US_BONDS: 0.0,
        Bucket.RISK_ON: 0.0,
        Bucket.CRYPTO: 0.0,
    },
    MacroRegime.INFLATIONARY_SHOCK: {
        Bucket.HEDGE: 24.0,
        Bucket.TIPS: 12.0,
        Bucket.GOLD: 28.0,
        Bucket.USD_HEDGE: 22.0,
        Bucket.JPY_HEDGE: 0.0,
        Bucket.CHF_HEDGE: 4.0,
        Bucket.EX_US_BONDS: 0.0,
        Bucket.RISK_ON: 0.0,
        Bucket.CRYPTO: 0.0,
    },
    MacroRegime.NEUTRAL: {
        Bucket.HEDGE: 30.0,
        Bucket.TIPS: 0.0,
        Bucket.GOLD: 25.0,
        Bucket.USD_HEDGE: 15.0,
        Bucket.JPY_HEDGE: 0.0,
        Bucket.CHF_HEDGE: 0.0,
        Bucket.EX_US_BONDS: 0.0,
        Bucket.RISK_ON: 20.0,
        Bucket.CRYPTO: 0.0,
    },
}


class RuleBasedAnalyst:
    """Deterministic macro & FX regime classifier."""

    source = "rule-based"

    def analyze(self, snapshot: MacroSnapshot, current_weights: dict[str, float]) -> AnalysisResult:
        val = lambda dp: dp.value if dp.available else None  # noqa: E731
        cpi_yoy = _get(val(snapshot.cpi), "yoy_pct")
        id_cpi_yoy = _get(val(snapshot.bps_cpi_id), "ihk_yoy_pct")
        fx_chg_30d = _get(val(snapshot.bi_jisdor), "usd_idr_chg_30d_pct")
        y10_chg = _get(val(snapshot.treasury_10y), "change_1m_bp")
        y10 = _get(val(snapshot.treasury_10y), "yield_pct")
        p_cut = _get(val(snapshot.fedwatch), "p_cut_25bp")
        p_hike = _get(val(snapshot.fedwatch), "p_hike_25bp")
        spx_idx = _get(val(snapshot.cot), "sp500", "cot_index_52w")
        gold_idx = _get(val(snapshot.cot), "gold", "cot_index_52w")

        inputs = [cpi_yoy, y10_chg, p_cut, fx_chg_30d]
        missing = sum(1 for x in inputs if x is None)

        regime = MacroRegime.NEUTRAL
        agree = 1
        if (
            (cpi_yoy is not None and cpi_yoy >= 3.5 and ((y10_chg or 0) >= 25 or (fx_chg_30d or 0) >= 2.0))
            or (cpi_yoy is not None and cpi_yoy >= 4.0)
            or ((fx_chg_30d or 0) >= 3.0 and (id_cpi_yoy or 0) >= 3.0)
        ):
            regime = MacroRegime.INFLATIONARY_SHOCK
            agree = 1 + int((y10_chg or 0) >= 25) + int((fx_chg_30d or 0) >= 2.0) + int((gold_idx or 0) > 60)
        elif (y10_chg is not None and y10_chg > 30) or (p_hike or 0) > 0.5 or (spx_idx is not None and spx_idx < 15):
            regime = MacroRegime.RISK_OFF
            agree = 1 + int((y10_chg or 0) > 30) + int((p_hike or 0) > 0.5)
        elif p_cut is not None and p_cut >= 0.5 and (cpi_yoy is None or cpi_yoy < 3.2) and (fx_chg_30d or 0) < 1.5:
            regime = MacroRegime.RISK_ON
            agree = 1 + int((y10_chg or 0) < 0) + int((spx_idx or 0) > 50)

        conviction = min(0.88, 0.42 + 0.12 * agree) - 0.08 * missing
        conviction = round(max(0.15, conviction), 2)

        def fmt(x: Optional[float], spec: str, suffix: str = "") -> str:
            return "n/a" if x is None else f"{x:{spec}}{suffix}"

        signals = [
            f"US CPI {fmt(cpi_yoy, '.2f', '%')}",
            f"10Y yield {fmt(y10, '.2f', '%')} ({fmt(y10_chg, '+.0f', 'bp')} 1M)",
            f"USD/IDR 30d move {fmt(fx_chg_30d, '+.2f', '%')}",
        ]
        regime_text = {
            MacroRegime.RISK_ON: "easing rate expectations and stable Rupiah support growth allocation",
            MacroRegime.RISK_OFF: "tightening yields argue for short-duration Treasury and USD preservation",
            MacroRegime.INFLATIONARY_SHOCK: "re-accelerating inflation and Rupiah depreciation demand USD and Gold hedges",
            MacroRegime.NEUTRAL: "contained inflation and steady USD/IDR justify holding balanced neutral weights",
        }[regime]
        rationale = (
            f"Deterministic macro classifier reads {', '.join(signals)}, indicating {regime_text}. "
            f"Conviction is {conviction:.2f} across {len(inputs) - missing} of {len(inputs)} active macro feeds."
        )
        output = AnalystOutput(
            macro_regime=regime,
            target_allocations=dict(REGIME_ALLOCATIONS[regime]),
            conviction_score=conviction,
            rationale=rationale,
        )
        return AnalysisResult(output=output, source="rule-based")


MOCK_LLM_RAW_RESPONSE = """```json
{
  "macro_regime": "Inflationary-Shock",
  "target_allocations": {
    "Cash Sweep / Short-Term Bonds": 24,
    "Inflation-Protected Bonds": 12,
    "Gold / Safe Haven": 28,
    "USD FX Hedge": 22,
    "JPY Safe-Haven FX": 0,
    "CHF Safe-Haven FX": 4,
    "G7 Ex-US Sovereign Bonds": 0,
    "Global Growth / Risk-On": 0,
    "Capped Crypto Sleeve": 0
  },
  "conviction_score": 0.78,
  "rationale": "US CPI re-accelerating above 3.7% alongside USD/IDR depreciating toward Rp 18,400 signals an inflationary FX shock that threatens imported UMKM raw material costs. Shifting excess surplus into short-term US T-Bills, TIPS, USD bull reserves, and Gold protects purchasing power while avoiding long-duration sovereign bond losses and keeping Bucket 1 IDR runway untouched."
}
```"""


class MockLLMAnalyst:
    source = "mock"

    def __init__(self, raw: str = MOCK_LLM_RAW_RESPONSE):
        self.raw = raw

    def analyze(self, snapshot: MacroSnapshot, current_weights: dict[str, float]) -> AnalysisResult:
        build_prompt(snapshot, current_weights)
        return AnalysisResult(output=parse_analyst_payload(self.raw), source="mock")


def run_analysis(
    snapshot: MacroSnapshot,
    current_weights: dict[str, float],
    mode: str = "auto",
    offline: Optional[bool] = None,
) -> AnalysisResult:
    norm_mode = mode.strip().lower()
    if norm_mode == "mock":
        return MockLLMAnalyst().analyze(snapshot, current_weights)
    if norm_mode == "rule":
        return RuleBasedAnalyst().analyze(snapshot, current_weights)

    try:
        return AntigravityAnalyst(offline=offline).analyze(snapshot, current_weights)
    except LLMUnavailable as exc:
        log.info("LLM analyst bypassed/unavailable (%s) -> falling back to deterministic RuleBasedAnalyst", exc)
        result = RuleBasedAnalyst().analyze(snapshot, current_weights)
        result.notes.append(f"RULE_FALLBACK: {exc}")
        return result


# --------------------------------------------------------------------------- #
# Full 6-Tool Autonomous Agentic Orchestrator + Trace Emitter
# --------------------------------------------------------------------------- #
class TraceEmitter:
    """Persists ordered AgentTraceEvents to StorageAdapter and optional live callback."""

    def __init__(
        self,
        run_id: str,
        storage: StorageAdapter,
        on_event: Optional[Callable[[AgentTraceEvent], None]] = None,
    ):
        self.run_id = run_id
        self.storage = storage
        self.on_event = on_event
        existing = storage.get_trace_events(run_id)
        self._seq = len(existing)
        self.events: list[AgentTraceEvent] = list(existing)

    def emit(
        self,
        event_type: AgentTraceEventType,
        title: str,
        detail: str = "",
        *,
        tool_name: Optional[str] = None,
        payload: Optional[dict[str, Any]] = None,
        duration_ms: Optional[float] = None,
    ) -> AgentTraceEvent:
        self._seq += 1
        ev = AgentTraceEvent(
            event_id=f"ev_{uuid.uuid4().hex[:10]}",
            run_id=self.run_id,
            seq=self._seq,
            timestamp=utc_now_iso(),
            event_type=event_type,
            title=title,
            detail=detail,
            tool_name=tool_name,
            payload=payload or {},
            duration_ms=round(duration_ms, 2) if duration_ms is not None else None,
        )
        self.events.append(ev)
        self.storage.append_trace_event(ev)
        if self.on_event is not None:
            self.on_event(ev)
        return ev


class TreasuryToolWorkspace:
    """
    Stateful per-run tool workspace exposing the 6 deterministic Python tools
    callable either by ``google.antigravity.Agent`` or by ``RuleBasedAgentRunner``.
    """

    def __init__(
        self,
        *,
        run_id: str,
        user_goal: str,
        storage: StorageAdapter,
        emitter: TraceEmitter,
        agent_engine_label: str,
        offline: bool,
        broker_mode: str,
        broker_fee_profile: str,
        cap_override_pct: Optional[float] = None,
        price_cache_path=PRICE_CACHE_PATH,
        macro_cache_path=MACRO_CACHE_PATH,
        recheck_days: Optional[int] = None
    ):
        self.run_id = run_id
        self.user_goal = user_goal
        self.storage = storage
        self.emitter = emitter
        self.agent_engine_label = agent_engine_label
        self.offline = offline
        self.broker_mode = broker_mode
        self.broker_fee_profile = broker_fee_profile
        self.cap_override_pct = cap_override_pct
        self.price_cache_path = price_cache_path
        self.macro_cache_path = macro_cache_path
        self.recheck_days_override = recheck_days

        self.profile: Optional[UMKMProfile] = None
        self.pm: Optional[PortfolioManager] = None
        self.prices_flat: dict[str, float] = {}
        self.valuation: Optional[Valuation] = None
        self.solvency: Optional[SolvencyAssessment] = None
        self.snapshot: Optional[MacroSnapshot] = None
        self.catalysts: list[MacroCatalyst] = []
        self.allocation_plan: Optional[AllocationPlan] = None
        self.rebalance_outcome: Optional[RebalanceOutcome] = None
        self.staged_proposal: Optional[ExecutionProposal] = None

    def _load_pm_and_valuate(self) -> tuple[PortfolioManager, Valuation, dict[str, float]]:
        pm = PortfolioManager(
            price_provider=YFinancePriceProvider(cache_path=self.price_cache_path, offline=self.offline),
            offline=self.offline,
            storage=self.storage,
        )
        tickers = set(pm.portfolio.holdings.keys()) | set(ASSET_REGISTRY.keys())
        for m in TRANSLATION_TABLE.values():
            tickers.add(m["primary"])
        quotes, fx_q = pm.fetch_prices(tickers)
        val = pm.valuate(prices=quotes, fx=fx_q)
        flat = {k: v[0] for k, v in quotes.items()}
        if fx_q:
            flat["IDR=X"] = fx_q[0]
        self.pm = pm
        self.valuation = val
        self.prices_flat = flat
        return pm, val, flat

    # ------------------------- TOOL 1: Solvency ---------------------------- #
    def assess_umkm_solvency(self, profile_id: str = "active") -> dict[str, Any]:
        """Compute deterministic 3-Bucket UMKM Runway Firewall, Cash Sweep, Surplus, and FX Vulnerability."""
        t0 = time.perf_counter()
        args = {"profile_id": profile_id}
        self.emitter.emit(
            AgentTraceEventType.TOOL_CALL,
            "Calling assess_umkm_solvency",
            f"Evaluating 3-Bucket Operational Runway Firewall for profile '{profile_id}'.",
            tool_name="assess_umkm_solvency",
            payload={"args": args},
        )
        prof = self.storage.load_umkm_profile()
        self.profile = prof
        pm, val, _ = self._load_pm_and_valuate()
        sol = assess_solvency(prof, pm.portfolio, val)
        self.solvency = sol
        res = sol.model_dump(mode="json")
        dt_ms = (time.perf_counter() - t0) * 1000.0
        self.emitter.emit(
            AgentTraceEventType.TOOL_RESULT,
            f"Solvency result: {sol.circuit_breaker_state} ({sol.runway_months:.2f} mo runway)",
            (
                f"Bucket 1 Floor: Rp {sol.bucket_1_floor_idr:,.0f} | "
                f"Bucket 2 Sweep: Rp {sol.bucket_2_target_idr:,.0f} | "
                f"Bucket 3 New IDR: Rp {sol.bucket_3_new_idr_surplus:,.0f} (Total B3 Pool: ${sol.bucket_3_total_usd_pool:,.2f}) | "
                f"Deployable Pool: ${sol.total_deployable_usd:,.2f}"
            ),
            tool_name="assess_umkm_solvency",
            payload={"result": res},
            duration_ms=dt_ms,
        )
        if sol.natural_hedge_detected:
            self.emitter.emit(
                AgentTraceEventType.THOUGHT,
                "Natural FX Export Hedge Detected",
                " ".join(sol.natural_hedge_notes),
                payload={"net_fx_exposure": sol.net_fx_exposure, "notes": sol.natural_hedge_notes},
            )
        return res

    # ------------------------- TOOL 2: Macro Snapshot ---------------------- #
    def get_macro_snapshot(self) -> dict[str, Any]:
        """Ingest US FRED/COT/FedWatch and Indonesian BPS CPI, BI JISDOR, and central bank calendar feeds."""
        t0 = time.perf_counter()
        self.emitter.emit(
            AgentTraceEventType.TOOL_CALL,
            "Calling get_macro_snapshot",
            f"Ingesting US + Indonesian macro & FX feeds (offline={self.offline}).",
            tool_name="get_macro_snapshot",
            payload={"args": {"offline": self.offline}},
        )
        ingestor = MacroDataIngestor(offline=self.offline, cache_path=self.macro_cache_path)
        snap = ingestor.fetch_all()
        self.snapshot = snap
        compact = snap.compact_for_llm()
        dt_ms = (time.perf_counter() - t0) * 1000.0
        avail_count = sum(1 for _, dp in snap.field_items() if dp.available)
        stale_count = sum(1 for _, dp in snap.field_items() if dp.stale)
        self.emitter.emit(
            AgentTraceEventType.TOOL_RESULT,
            f"Macro snapshot loaded ({avail_count}/9 available, {stale_count} cached/stale)",
            "Retrieved FRED, CFTC COT, FedWatch, BPS IHK, BI JISDOR, and FOMC/BI RDG calendar.",
            tool_name="get_macro_snapshot",
            payload={"result": compact},
            duration_ms=dt_ms,
        )
        return compact

    # ------------------------- TOOL 3: Macro Catalysts --------------------- #
    def evaluate_macro_catalysts(self) -> dict[str, Any]:
        """Extract typed macro & FX risk catalysts with verifiable source_url citations."""
        t0 = time.perf_counter()
        self.emitter.emit(
            AgentTraceEventType.TOOL_CALL,
            "Calling evaluate_macro_catalysts",
            "Synthesizing cited USD/IDR, CPI, yield, and central bank calendar catalysts.",
            tool_name="evaluate_macro_catalysts",
            payload={"args": {}},
        )
        if self.snapshot is None:
            self.get_macro_snapshot()
        assert self.snapshot is not None
        cats = evaluate_macro_catalysts_from_snapshot(self.snapshot)
        self.catalysts = cats
        out = {"catalysts": [c.model_dump(mode="json") for c in cats]}
        dt_ms = (time.perf_counter() - t0) * 1000.0
        self.emitter.emit(
            AgentTraceEventType.TOOL_RESULT,
            f"Extracted {len(cats)} cited macro catalysts",
            "; ".join(f"[{c.severity}] {c.title}" for c in cats[:3]),
            tool_name="evaluate_macro_catalysts",
            payload={"result": out},
            duration_ms=dt_ms,
        )
        return out

    # ------------------------- TOOL 4: Target Allocator -------------------- #
    def compute_target_allocation(
        self,
        regime: str,
        conviction_score: float = 0.72,
        rationale: str = "",
    ) -> dict[str, Any]:
        """Compute deterministic Risk-Parity + FX-Vulnerability target weights and crypto caps."""
        t0 = time.perf_counter()
        args = {
            "regime": regime,
            "conviction_score": conviction_score,
            "cap_override_pct": self.cap_override_pct,
        }
        self.emitter.emit(
            AgentTraceEventType.TOOL_CALL,
            "Calling compute_target_allocation",
            f"Computing deterministic target sleeves for regime='{regime}'.",
            tool_name="compute_target_allocation",
            payload={"args": args},
        )
        if self.solvency is None:
            self.assess_umkm_solvency()
        assert self.solvency is not None
        try:
            parsed_regime = MacroRegime(regime)
        except ValueError:
            parsed_regime = MacroRegime.NEUTRAL

        plan = compute_allocation_plan(
            macro_regime=parsed_regime,
            conviction_score=conviction_score,
            solvency=self.solvency,
            snapshot=self.snapshot,
            rationale=rationale or None,
            cap_override_pct=self.cap_override_pct,
            recheck_days=self._effective_recheck_days()
        )
        self.allocation_plan = plan
        res = plan.model_dump(mode="json")
        dt_ms = (time.perf_counter() - t0) * 1000.0
        self.emitter.emit(
            AgentTraceEventType.TOOL_RESULT,
            f"Target allocation ready ({plan.macro_regime.value}, cash reserve {plan.cash_reserve_pct:.1f}%)",
            ", ".join(f"{b.value}: {w:.1f}%" for b, w in plan.target_allocations.items() if w > 0),
            tool_name="compute_target_allocation",
            payload={"result": res},
            duration_ms=dt_ms,
        )
        if plan.shariah_filter_applied:
            self.emitter.emit(
                AgentTraceEventType.GUARDRAIL_CHECK,
                "Shariah / Non-Interest Policy Filter Applied",
                "Zeroed interest-bearing sovereign bond ETFs (SGOV, STIP, IGOV) and redirected weights into Shariah-compliant physical Gold & FX reserves (GLD, UUP, FXF, FXY).",
                payload={"shariah_filter_applied": True, "zeroed_tickers": ["SGOV", "STIP", "IGOV"]},
            )
        return res

    # ------------------------- TOOL 5: Rebalance Generator ----------------- #
    def generate_rebalance_proposal(self, broker_mode: str = "") -> dict[str, Any]:
        """Run 4-phase rebalancer (Solvency Gate -> Cascading SELL -> Pro-Rata BUY -> 2.5x EV Gate)."""
        t0 = time.perf_counter()
        eff_broker = (broker_mode or "").strip().upper()
        if not eff_broker or eff_broker in ("ACTIVE", "DEFAULT"):
            eff_broker = self.broker_mode.upper()
        self.emitter.emit(
            AgentTraceEventType.TOOL_CALL,
            "Calling generate_rebalance_proposal",
            f"Running 2-phase SELL->BUY cash-pool rebalancer & PMK 50/2025 friction engine ({eff_broker}).",
            tool_name="generate_rebalance_proposal",
            payload={"args": {"broker_mode": eff_broker, "fee_profile": self.broker_fee_profile}},
        )
        if self.solvency is None or self.profile is None or self.valuation is None or self.pm is None:
            self.assess_umkm_solvency()
        if self.allocation_plan is None:
            self.compute_target_allocation(MacroRegime.NEUTRAL.value, 0.65)
        assert self.profile and self.solvency and self.valuation and self.pm and self.allocation_plan

        outcome = generate_rebalance_outcome(
            profile=self.profile,
            solvency=self.solvency,
            valuation=self.valuation,
            allocation_plan=self.allocation_plan,
            registry=self.pm.registry,
            prices=self.prices_flat,
            broker_profile=self.broker_fee_profile,
            recheck_days=self._effective_recheck_days()
        )
        self.rebalance_outcome = outcome
        summary = {
            "mode": outcome.mode,
            "instruction_count": len(outcome.instructions),
            "sells": sum(1 for i in outcome.instructions if i.action == "SELL"),
            "buys": sum(1 for i in outcome.instructions if i.action == "BUY"),
            "holds": sum(1 for i in outcome.instructions if i.action == "HOLD"),
            "fee_summary": outcome.fee_summary.model_dump(mode="json"),
            "instructions": [i.model_dump(mode="json") for i in outcome.instructions],
            "notes": outcome.notes,
        }
        dt_ms = (time.perf_counter() - t0) * 1000.0
        self.emitter.emit(
            AgentTraceEventType.TOOL_RESULT,
            f"Rebalance outcome: {outcome.mode} ({summary['sells']} SELL, {summary['buys']} BUY, {summary['holds']} HOLD)",
            f"Total one-way friction: ${outcome.fee_summary.total_one_way_friction_usd:,.2f} (EV ratio {outcome.fee_summary.ev_ratio:.2f}x).",
            tool_name="generate_rebalance_proposal",
            payload={"result": summary},
            duration_ms=dt_ms,
        )
        return summary

    # ------------------------- TOOL 6: Stage HITL Gate --------------------- #
    def stage_hitl_approval(self) -> dict[str, Any]:
        """Persist ExecutionProposal in PENDING_APPROVAL state with TTL & idempotency key and pause for human review."""
        t0 = time.perf_counter()
        self.emitter.emit(
            AgentTraceEventType.TOOL_CALL,
            "Calling stage_hitl_approval",
            "Staging ExecutionProposal with 10-minute TTL and idempotency lock.",
            tool_name="stage_hitl_approval",
            payload={"args": {"ttl_seconds": PROPOSAL_TTL_SECONDS}},
        )
        if self.rebalance_outcome is None:
            self.generate_rebalance_proposal(self.broker_mode)
        if not self.catalysts and self.snapshot is not None:
            self.evaluate_macro_catalysts()
        assert self.profile and self.solvency and self.allocation_plan and self.rebalance_outcome

        created_at = utc_now_iso()
        expires_at = compute_expiry_iso(created_at, PROPOSAL_TTL_SECONDS)
        prop_id = f"prop_{uuid.uuid4().hex[:10]}"
        idem_key = f"idem_{prop_id}"
        spot_pol = compute_spot_policy(self._effective_recheck_days())
        
        if self.rebalance_outcome.mode == "HOLD_NO_ACTION":
            anti_churn_line = (
                f"Anti-Churn Gate: HOLD TRIGGERED — Drift inside band / below {spot_pol.ev_friction_multiplier:.2f}x friction hurdle; 0 orders staged"
            )
        elif self.rebalance_outcome.mode == "EMERGENCY_RECALL":
            anti_churn_line = (
                "Anti-Churn Gate: BYPASSED — Solvency Firewall Emergency Recall overrides turnover hurdle"
            )
        else:
            anti_churn_line = (
                f"EV Anti-Churn Gate: PASSED (ratio {self.rebalance_outcome.fee_summary.ev_ratio:.2f}x vs {spot_pol.ev_friction_multiplier:.2f}x min)"
            )

        mech_ok, mech_notes, mech_err = validate_bracket_and_leverage_invariants(
            self.rebalance_outcome.instructions
        )
        if not mech_ok:
            raise ValueError(f"Execution mechanics guardrail failed during staging: {mech_err}")

        guardrail_notes = [
            f"Bucket 1 Floor Rp {self.solvency.bucket_1_floor_idr:,.0f} -> post-trade IDR cash Rp {self.rebalance_outcome.after_state.liquid_cash_idr:,.0f} ({self.rebalance_outcome.after_state.bucket_1_status})",
            f"Crypto Sleeve Cap: {self.solvency.crypto_cap_formula_note}",
            *mech_notes,
            anti_churn_line,
            f"Idempotency Key '{idem_key}' & {PROPOSAL_TTL_SECONDS}s TTL armed",
        ]

        self.emitter.emit(
            AgentTraceEventType.GUARDRAIL_CHECK,
            "Pre-Stage Solvency, Friction & Risk Cap Guardrails Verified",
            " | ".join(guardrail_notes),
            payload={"checks": guardrail_notes},
        )
        
        brief_text, brief_src = generate_consultation_brief(
            profile=self.profile,
            solvency=self.solvency,
            valuation=self.valuation,
            allocation_plan=self.allocation_plan,
            rebalance_outcome=self.rebalance_outcome,
            macro_snapshot=self.snapshot,
            recheck_days=spot_pol.recheck_days,
            use_llm=False,
        )

        proposal = ExecutionProposal(
            proposal_id=prop_id,
            idempotency_key=idem_key,
            run_id=self.run_id,
            profile_id=self.profile.profile_id,
            business_name=self.profile.business_name,
            mode=self.rebalance_outcome.mode,  # type: ignore[arg-type]
            status=ProposalStatus.PENDING_APPROVAL,
            broker_mode=self.broker_mode,
            broker_fee_profile=self.broker_fee_profile,
            agent_engine=self.agent_engine_label,  # type: ignore[arg-type]
            user_goal=self.user_goal,
            created_at=created_at,
            expires_at=expires_at,
            ttl_seconds=PROPOSAL_TTL_SECONDS,
            usd_idr_snapshot=self.solvency.usd_idr_rate,
            price_snapshots=dict(self.prices_flat),
            macro_regime=self.allocation_plan.macro_regime,
            conviction_score=self.allocation_plan.conviction_score,
            rationale=self.allocation_plan.rationale,
            catalysts=self.catalysts,
            before_state=self.rebalance_outcome.before_state,
            after_state=self.rebalance_outcome.after_state,
            instructions=self.rebalance_outcome.instructions,
            fee_summary=self.rebalance_outcome.fee_summary,
            cap_override_pct=self.cap_override_pct,
            idr_cash_delta=self.rebalance_outcome.idr_cash_delta,
            guardrail_checks=guardrail_notes,
            recheck_days=spot_pol.recheck_days,
            consultation_brief=brief_text,
            consultation_brief_source=brief_src,
        )
        self.storage.save_proposal(proposal)
        self.staged_proposal = proposal
        dt_ms = (time.perf_counter() - t0) * 1000.0

        out = {
            "proposal_id": proposal.proposal_id,
            "idempotency_key": proposal.idempotency_key,
            "status": proposal.status.value,
            "mode": proposal.mode,
            "expires_at": proposal.expires_at,
        }
        self.emitter.emit(
            AgentTraceEventType.TOOL_RESULT,
            f"Staged proposal {proposal.proposal_id} ({proposal.status.value})",
            f"Expires at {proposal.expires_at}; awaiting human operator decision.",
            tool_name="stage_hitl_approval",
            payload={"result": out},
            duration_ms=dt_ms,
        )
        self.emitter.emit(
            AgentTraceEventType.HITL_PAUSE,
            "Paused at Human-in-the-Loop (HITL) Approval Gate",
            (
                f"Proposal {proposal.proposal_id} [{proposal.mode}] staged. Zero broker mutations executed — "
                f"awaiting explicit human Approve, Modify Cap, or Reject."
            ),
            payload={"proposal_id": proposal.proposal_id, "mode": proposal.mode, "expires_at": proposal.expires_at},
        )
        return out
    
    def _effective_recheck_days(self) -> int:
        if self.recheck_days_override is not None:
            return compute_spot_policy(self.recheck_days_override).recheck_days
        if self.profile is not None:
            return compute_spot_policy(getattr(self.profile, "recheck_days", 7)).recheck_days
        return 7


@dataclass
class CopilotRunResult:
    run_id: str
    agent_engine: str  # "ANTIGRAVITY_LLM" | "RULE_FALLBACK" | "MOCK_AGENT"
    fallback_reason: Optional[str]
    proposal: ExecutionProposal
    events: list[AgentTraceEvent]


class TreasuryAgentOrchestrator:
    """
    Top-level Autonomous Treasury Copilot runner supporting:
    - Live ``google-antigravity`` tool-calling LLM orchestration
    - Transparent ``RULE_FALLBACK`` & ``MOCK_AGENT`` execution emitting genuine 6-tool traces
    """

    def __init__(
        self,
        storage: StorageAdapter,
        *,
        price_cache_path=PRICE_CACHE_PATH,
        macro_cache_path=MACRO_CACHE_PATH,
    ):
        self.storage = storage
        self.price_cache_path = price_cache_path
        self.macro_cache_path = macro_cache_path

    def run(
        self,
        *,
        user_goal: str = "Protect UMKM operational payroll runway and hedge true excess IDR surplus against FX depreciation & inflation.",
        mode_override: Optional[str] = None,
        cap_override_pct: Optional[float] = None,
        on_event: Optional[Callable[[AgentTraceEvent], None]] = None,
        recheck_days: Optional[int] = None
    ) -> CopilotRunResult:
        cfg = get_runtime_settings()
        req_mode = (mode_override or cfg.agent_mode.value).strip().upper()
        run_id = f"run_{uuid.uuid4().hex[:10]}"
        emitter = TraceEmitter(run_id=run_id, storage=self.storage, on_event=on_event)

        # Determine active engine + fallback reason transparently
        agent_engine = "RULE_FALLBACK"
        fallback_reason: Optional[str] = None
        use_live_sdk = False

        if req_mode == AgentMode.MOCK.value:
            agent_engine = "MOCK_AGENT"
        elif req_mode == AgentMode.RULE.value:
            agent_engine = "RULE_FALLBACK"
            fallback_reason = "AGENT_MODE=RULE requested explicitly"
        else:
            probe = AntigravityAnalyst(offline=cfg.offline_mode)
            ok, reason = probe.is_configured()
            if ok:
                use_live_sdk = True
                agent_engine = "GEMINI_INTERACTIONS"
            else:
                agent_engine = "RULE_FALLBACK"
                fallback_reason = reason

        emitter.emit(
            AgentTraceEventType.TRIGGER,
            "Autonomous Treasury Copilot Invoked",
            f"Goal: \"{user_goal}\"",
            payload={
                "goal": user_goal,
                "execution_mode": cfg.execution_mode.value,
                "offline_mode": cfg.offline_mode,
                "requested_agent_mode": req_mode,
                "active_engine": agent_engine,
                "fallback_reason": fallback_reason,
                "cap_override_pct": cap_override_pct,
            },
        )

        subtasks = [
            "1. Verify UMKM Bucket 1 Operational Runway Firewall & compute deployable Bucket 2/3 surplus",
            "2. Ingest US (FRED, COT, FedWatch) & Indonesian (BPS IHK, BI JISDOR, RDG Calendar) macro feeds",
            "3. Extract cited inflation & FX vulnerability catalysts with source URLs",
            "4. Compute deterministic Risk-Parity target weights & Bucket 3 crypto cap",
            "5. Generate 2-phase friction-aware rebalance plan (PMK 50/2025 taxes + 2.5x EV anti-churn gate)",
            "6. Stage Human-in-the-Loop (HITL) proposal with 10m TTL & idempotency lock",
        ]
        emitter.emit(
            AgentTraceEventType.SUBTASK_PLAN,
            "Decomposed Goal into 6 Deterministic Tool Subtasks",
            " -> ".join(s.split(". ", 1)[1] for s in subtasks),
            payload={"subtasks": subtasks},
        )

        workspace = TreasuryToolWorkspace(
            run_id=run_id,
            user_goal=user_goal,
            storage=self.storage,
            emitter=emitter,
            agent_engine_label=agent_engine,
            offline=cfg.offline_mode,
            broker_mode=cfg.execution_mode.value,
            broker_fee_profile=cfg.broker_fee_profile.value,
            cap_override_pct=cap_override_pct,
            price_cache_path=self.price_cache_path,
            macro_cache_path=self.macro_cache_path,
            recheck_days=recheck_days
        )

        if use_live_sdk:
            t_llm_start = time.perf_counter()
            try:
                self._run_with_antigravity_sdk(workspace, emitter, user_goal)
                elapsed_ms = (time.perf_counter() - t_llm_start) * 1000.0
                emitter.emit(
                    AgentTraceEventType.THOUGHT,
                    "Gemini Interactions Run Completed",
                    f"Completed via {get_agent_model()} in {elapsed_ms / 1000.0:.2f}s.",
                    payload={"llm_elapsed_ms": round(elapsed_ms, 1), "model": get_agent_model()},
                    duration_ms=elapsed_ms,
                )
            except Exception as exc:
                elapsed_ms = (time.perf_counter() - t_llm_start) * 1000.0
                if workspace.staged_proposal is not None:
                    log.warning(
                        "Post-stage error ignored (%s: %s); returning already-staged proposal %s.",
                        type(exc).__name__,
                        exc,
                        workspace.staged_proposal.proposal_id,
                    )
                else:
                    last_tool = next(
                        (ev.tool_name for ev in reversed(emitter.events) if ev.tool_name),
                        "initialization",
                    )
                    timeout_sec = get_llm_timeout_sec()
                    if isinstance(exc, (TimeoutError, asyncio.TimeoutError)):
                        fallback_reason = (
                            f"Live SDK fallback (TimeoutError: LLM exceeded {timeout_sec}s budget "
                            f"after {last_tool}; resumed remaining tools deterministically)"
                        )
                    else:
                        fallback_reason = f"Live SDK fallback ({type(exc).__name__}: {exc})"
                    log.warning("%s", fallback_reason)
                    agent_engine = "RULE_FALLBACK"
                    workspace.agent_engine_label = agent_engine
                    emitter.emit(
                        AgentTraceEventType.THOUGHT,
                        "Switching to Deterministic Rule-Based Orchestrator",
                        fallback_reason,
                        payload={"fallback_reason": fallback_reason, "llm_elapsed_ms": round(elapsed_ms, 1)},
                        duration_ms=elapsed_ms,
                    )
                    self._run_deterministic_pipeline(workspace, emitter, use_mock=(req_mode == "MOCK"))
        else:
            self._run_deterministic_pipeline(workspace, emitter, use_mock=(agent_engine == "MOCK_AGENT"))

        assert workspace.staged_proposal is not None
        proposal = workspace.staged_proposal

        self.storage.append_audit_log(
            AuditLogEntry(
                audit_id=f"aud_{uuid.uuid4().hex[:10]}",
                actor="AGENT",
                action="PROPOSAL_STAGED",
                proposal_id=proposal.proposal_id,
                run_id=run_id,
                status=proposal.status.value,
                summary=(
                    f"Staged {proposal.mode} proposal ({proposal.proposal_id}) via {agent_engine}; "
                    f"awaiting HITL approval before {proposal.expires_at}."
                ),
                metadata={
                    "mode": proposal.mode,
                    "agent_engine": agent_engine,
                    "fallback_reason": fallback_reason,
                    "macro_regime": proposal.macro_regime.value,
                },
            )
        )

        return CopilotRunResult(
            run_id=run_id,
            agent_engine=agent_engine,
            fallback_reason=fallback_reason,
            proposal=proposal,
            events=emitter.events,
        )

    def _run_with_antigravity_sdk(
        self,
        workspace: TreasuryToolWorkspace,
        emitter: TraceEmitter,
        user_goal: str,
    ) -> None:
        """Execute tool-calling loop using direct google-genai Interactions API (gemini-3.5-flash-lite)."""
        from google import genai

        model = get_agent_model()
        api_key = os.getenv("GEMINI_API_KEY")
        timeout_sec = get_llm_timeout_sec()
        client = genai.Client(api_key=api_key, http_options={"timeout": min(30_000, timeout_sec * 1000)})

        token = _RUN_CTX.set(workspace)
        with _ACTIVE_RUN_LOCK:
            _ACTIVE_RUN_REGISTRY[workspace.run_id] = workspace
            _ACTIVE_RUN_REGISTRY["_latest"] = workspace
        try:
            final_text = _run_gemini_interactions_loop(
                client=client,
                model=model,
                user_goal=user_goal,
                emitter=emitter,
                timeout_sec=float(timeout_sec),
                max_turns=8,
            )
            if workspace.staged_proposal is None:
                workspace.stage_hitl_approval()
            if final_text and str(final_text).strip() and workspace.staged_proposal is not None:
                updated = workspace.staged_proposal.model_copy(
                    update={"rationale": _clean_rationale(str(final_text))}
                )
                workspace.staged_proposal = updated
                self.storage.save_proposal(updated)
        finally:
            _RUN_CTX.reset(token)
            with _ACTIVE_RUN_LOCK:
                _ACTIVE_RUN_REGISTRY.pop(workspace.run_id, None)
                if _ACTIVE_RUN_REGISTRY.get("_latest") is workspace:
                    _ACTIVE_RUN_REGISTRY.pop("_latest", None)

    def _run_deterministic_pipeline(
        self,
        workspace: TreasuryToolWorkspace,
        emitter: TraceEmitter,
        *,
        use_mock: bool = False,
    ) -> None:
        """Deterministic tool-calling orchestrator executing all 6 Python tools in order."""
        if workspace.solvency is None:
            emitter.emit(
                AgentTraceEventType.THOUGHT,
                "Step 1 Reasoning — Solvency First",
                "Evaluating UMKM operational IDR cash against 2-month OPEX + 30d payables + 1.5x volatility firewall before considering any market exposure.",
            )
            workspace.assess_umkm_solvency("active")

        assert workspace.solvency is not None
        if workspace.solvency.runway_breach:
            emitter.emit(
                AgentTraceEventType.THOUGHT,
                "Circuit Breaker Triggered — RUNWAY_BREACH Detected",
                (
                    f"Liquid IDR cash is Rp {workspace.solvency.runway_deficit_idr:,.0f} below Bucket 1 floor. "
                    f"Halting all BUY allocations and switching to lowest-friction Emergency Runway Recall."
                ),
            )

        if workspace.snapshot is None:
            workspace.get_macro_snapshot()
        if not workspace.catalysts:
            workspace.evaluate_macro_catalysts()

        assert workspace.snapshot is not None and workspace.valuation is not None
        curr_weights = {p.ticker: p.weight_pct for p in workspace.valuation.positions}
        analyst = MockLLMAnalyst() if use_mock else RuleBasedAnalyst()
        analysis = analyst.analyze(workspace.snapshot, curr_weights)

        emitter.emit(
            AgentTraceEventType.THOUGHT,
            f"Macro Regime Classified: {analysis.output.macro_regime.value} (conviction {analysis.output.conviction_score:.2f})",
            analysis.output.rationale,
        )

        if workspace.allocation_plan is None:
            workspace.compute_target_allocation(
                regime=analysis.output.macro_regime.value,
                conviction_score=analysis.output.conviction_score,
                rationale=analysis.output.rationale,
            )

        if workspace.rebalance_outcome is None:
            workspace.generate_rebalance_proposal(workspace.broker_mode)

        if workspace.staged_proposal is None:
            workspace.stage_hitl_approval()


# --------------------------------------------------------------------------- #
# Pure Top-Level Agent Tool Callables (Zero Closures / Zero RLock References)
# --------------------------------------------------------------------------- #
_RUN_CTX: contextvars.ContextVar[Optional[TreasuryToolWorkspace]] = contextvars.ContextVar(
    "treasury_run_ctx", default=None
)
_ACTIVE_RUN_REGISTRY: dict[str, TreasuryToolWorkspace] = {}
_ACTIVE_RUN_LOCK = threading.Lock()


def _get_active_workspace() -> TreasuryToolWorkspace:
    ws = _RUN_CTX.get()
    if ws is not None:
        return ws
    with _ACTIVE_RUN_LOCK:
        ws = _ACTIVE_RUN_REGISTRY.get("_latest")
        if ws is not None:
            return ws
    raise RuntimeError("No active TreasuryToolWorkspace bound to current agent execution context.")


def tool_assess_umkm_solvency(profile_id: str = "active", **kwargs: Any) -> dict[str, Any]:
    """Assess UMKM 3-Bucket solvency waterfall and operational IDR runway firewall."""
    return _get_active_workspace().assess_umkm_solvency(profile_id)


def tool_get_macro_snapshot(**kwargs: Any) -> dict[str, Any]:
    """Fetch or load cached US & Indonesian macro indicators (compact LLM summary; full provenance stored in trace)."""
    raw = _get_active_workspace().get_macro_snapshot()
    return {
        k: (v.get("value") if isinstance(v, dict) and "value" in v else v)
        for k, v in raw.items()
        if k in ("treasury_10y", "cpi", "fed_funds", "bps_cpi_id", "bi_jisdor", "fedwatch", "econ_calendar")
    }


def tool_evaluate_macro_catalysts(**kwargs: Any) -> list[dict[str, Any]]:
    """Extract cited macro & FX vulnerability catalysts with source provenance URLs."""
    return _get_active_workspace().evaluate_macro_catalysts()


def tool_compute_target_allocation(
    regime: Optional[str] = None,
    conviction_score: Optional[float] = None,
    rationale: str = "",
    **kwargs: Any,
) -> dict[str, Any]:
    """Compute deterministic target allocation weights across global sovereign & FX sleeves."""
    ws = _get_active_workspace()
    eff_regime = regime or kwargs.get("macro_regime")
    eff_conv = conviction_score if conviction_score is not None else kwargs.get("conviction", kwargs.get("confidence"))
    if eff_regime is None or eff_conv is None:
        if ws.snapshot is None:
            ws.get_macro_snapshot()
        curr_w = {p.ticker: p.weight_pct for p in ws.valuation.positions} if ws.valuation else {}
        fallback = RuleBasedAnalyst().analyze(ws.snapshot, curr_w)
        if eff_regime is None:
            eff_regime = fallback.output.macro_regime.value
        if eff_conv is None:
            eff_conv = fallback.output.conviction_score
        if not rationale:
            rationale = fallback.output.rationale
    return ws.compute_target_allocation(str(eff_regime), float(eff_conv), str(rationale or ""))


def tool_generate_rebalance_proposal(broker_mode: str = "", **kwargs: Any) -> dict[str, Any]:
    """Generate deterministic SELL -> BUY -> HOLD rebalance orders (compact LLM summary; full orders stored in trace)."""
    raw = _get_active_workspace().generate_rebalance_proposal(broker_mode)
    return {
        "mode": raw.get("mode"),
        "sells": raw.get("sells"),
        "buys": raw.get("buys"),
        "holds": raw.get("holds"),
        "instruction_summary": [
            f"{i.get('action')} {i.get('pluang_ticker')} ${i.get('total_value', 0):.2f} ({i.get('order_type', 'LIMIT')})"
            for i in (raw.get("instructions") or [])
        ],
        "one_way_friction_usd": (raw.get("fee_summary") or {}).get("total_one_way_friction_usd"),
        "ev_ratio": (raw.get("fee_summary") or {}).get("ev_ratio"),
    }


def tool_stage_hitl_approval(rationale: str = "", **kwargs: Any) -> dict[str, Any]:
    """Persist the ExecutionProposal in PENDING_APPROVAL state for Human-in-the-Loop review."""
    ws = _get_active_workspace()
    res = ws.stage_hitl_approval()
    if rationale and str(rationale).strip() and ws.staged_proposal is not None:
        updated = ws.staged_proposal.model_copy(update={"rationale": _clean_rationale(str(rationale))})
        ws.staged_proposal = updated
        ws.storage.save_proposal(updated)
    return res


def get_agent_tools() -> list[Callable[..., Any]]:
    """Return deepcopy-safe top-level tool functions for LocalAgentConfig(tools=[...])."""
    return [
        tool_assess_umkm_solvency,
        tool_get_macro_snapshot,
        tool_evaluate_macro_catalysts,
        tool_compute_target_allocation,
        tool_generate_rebalance_proposal,
        tool_stage_hitl_approval,
    ]
