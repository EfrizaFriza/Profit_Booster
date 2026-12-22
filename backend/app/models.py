"""
Shared Pydantic v2 schemas for the Solvency-First Autonomous Treasury Copilot (v2.0).

Covers:
1. UMKM operational profile & deterministic 3-Bucket Solvency assessment
2. Portfolio holdings, valuations (USD + IDR), and trade ledger records
3. Multi-source Macro snapshots (US FRED/COT/FedWatch + Indonesian BPS/BI/Calendar)
4. Deterministic Global Non-IDR Allocator & Friction-aware Rebalancer instructions
5. HITL ExecutionProposals, Pre-Commit Guardrails, BrokerOrderReceipts, Audit Logs & SSE AgentTraceEvents
"""
from __future__ import annotations

import re
from datetime import datetime
from enum import Enum
from typing import Any, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.config import (
    DEFAULT_CASH_SWEEP_MONTHS,
    DEFAULT_CRYPTO_CAP_BUCKET3_PCT,
    DEFAULT_MAX_POSITION_DRAWDOWN_PCT,
    DEFAULT_TARGET_RUNWAY_MONTHS,
    DEFAULT_VOLATILITY_BUFFER_K,
    MAX_CRYPTO_CAP_BUCKET3_PCT,
    PROPOSAL_TTL_SECONDS,
    AssetClass,
    Bucket,
)


def utc_now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


# --------------------------------------------------------------------------- #
# 1. UMKM Operational Profile & 3-Bucket Solvency Schemas
# --------------------------------------------------------------------------- #
SUPPORTED_FX_CURRENCIES = ("USD", "JPY", "CNY", "EUR")


class AdvancedCFOInputs(BaseModel):
    """Optional CFO-grade liquidity, covenant, multi-currency natural hedge & risk policy inputs."""

    model_config = ConfigDict(extra="ignore")

    # 1. Accounts Receivable (informational cushion only — never bypasses Bucket 1 cash floor)
    accounts_receivable_30d_idr: float = Field(default=0.0, ge=0.0)
    ar_collection_haircut_pct: float = Field(default=70.0, ge=0.0, le=100.0)

    # 2. Debt Service & Minimum Bank Covenants
    monthly_debt_service_idr: float = Field(default=0.0, ge=0.0)
    min_bank_covenant_idr: float = Field(default=0.0, ge=0.0)

    # 3. Scheduled 90-Day Lump-Sum Outflows (THR, PPh Badan, lease renewal -> expands Bucket 2)
    scheduled_90d_outflows_idr: float = Field(default=0.0, ge=0.0)

    # 4. Multi-Currency COGS Breakdown & Export Revenue Natural Hedge
    cogs_fx_breakdown: Optional[dict[str, float]] = Field(default=None)
    export_fx_revenue: dict[str, float] = Field(
        default_factory=lambda: {"USD": 0.0, "JPY": 0.0, "CNY": 0.0, "EUR": 0.0}
    )

    # 5. Cash Conversion Cycle (dynamically scales Bucket 1 runway multiplier 1.5x - 3.0x)
    cash_conversion_cycle_days: Optional[int] = Field(default=None, ge=0, le=365)

    # 6. CFO Risk Policy Overrides
    max_crypto_pct_of_bucket3: float = Field(default=DEFAULT_CRYPTO_CAP_BUCKET3_PCT, ge=0.0, le=MAX_CRYPTO_CAP_BUCKET3_PCT)
    max_position_drawdown_pct: float = Field(default=DEFAULT_MAX_POSITION_DRAWDOWN_PCT, ge=1.0, le=50.0)
    shariah_compliant_only: bool = Field(default=False)

    @field_validator("cogs_fx_breakdown")
    @classmethod
    def _validate_cogs_fx(cls, v: Optional[dict[str, float]]) -> Optional[dict[str, float]]:
        if v is None:
            return None
        cleaned: dict[str, float] = {}
        for ccy in SUPPORTED_FX_CURRENCIES:
            val = float(v.get(ccy, 0.0))
            if val < 0 or val > 100:
                raise ValueError(f"cogs_fx_breakdown['{ccy}'] must be within 0..100, got {val}")
            cleaned[ccy] = val
        if sum(cleaned.values()) > 100.0 + 1e-6:
            raise ValueError(f"cogs_fx_breakdown percentages must sum to <= 100, got {sum(cleaned.values()):.2f}")
        return cleaned

    @field_validator("export_fx_revenue")
    @classmethod
    def _validate_export_fx(cls, v: dict[str, float]) -> dict[str, float]:
        cleaned: dict[str, float] = {}
        for ccy in SUPPORTED_FX_CURRENCIES:
            val = float(v.get(ccy, 0.0))
            if val < 0 or val > 100:
                raise ValueError(f"export_fx_revenue['{ccy}'] must be within 0..100, got {val}")
            cleaned[ccy] = val
        if sum(cleaned.values()) > 100.0 + 1e-6:
            raise ValueError(f"export_fx_revenue percentages must sum to <= 100, got {sum(cleaned.values()):.2f}")
        return cleaned


class UMKMProfile(BaseModel):
    """Core working-capital and FX-exposure profile of an Indonesian UMKM (Simple + Advanced CFO Mode)."""

    model_config = ConfigDict(extra="ignore")

    profile_id: str = Field(default="umkm-roastery-01")
    business_name: str = Field(default="Kopi Nusantara Roastery")
    sector: str = Field(default="F&B / Specialty Coffee Roastery")
    input_mode: Literal["SIMPLE", "ADVANCED_CFO"] = Field(default="SIMPLE")

    # 5 core editable UMKM balance-sheet / cashflow fields (Simple Mode)
    liquid_cash_idr: float = Field(ge=0.0, description="Current liquid operational bank cash in IDR.")
    monthly_opex_idr: float = Field(gt=0.0, description="Monthly payroll, rent, utilities, and core OPEX in IDR.")
    payables_30d_idr: float = Field(ge=0.0, description="Supplier invoices & tax payables due within 30 days in IDR.")
    revenue_stddev_idr: float = Field(ge=0.0, description="Monthly revenue standard deviation / cashflow volatility in IDR.")
    imported_cogs_pct: float = Field(
        ge=0.0,
        le=100.0,
        description="Percentage (0-100) of COGS linked to USD or imported raw materials.",
    )

    # Policy parameters (Simple Mode defaults; overridden by advanced_cfo when input_mode == "ADVANCED_CFO")
    target_runway_months: float = Field(default=DEFAULT_TARGET_RUNWAY_MONTHS, ge=0.5, le=12.0)
    volatility_buffer_k: float = Field(default=DEFAULT_VOLATILITY_BUFFER_K, ge=0.0, le=5.0)
    cash_sweep_months: float = Field(default=DEFAULT_CASH_SWEEP_MONTHS, ge=0.0, le=6.0)
    max_crypto_pct_bucket3: float = Field(default=DEFAULT_CRYPTO_CAP_BUCKET3_PCT, ge=0.0, le=MAX_CRYPTO_CAP_BUCKET3_PCT)
    max_position_drawdown_pct: float = Field(default=DEFAULT_MAX_POSITION_DRAWDOWN_PCT, ge=1.0, le=50.0)
    shariah_compliant_only: bool = Field(default=False)
    advanced_cfo: Optional[AdvancedCFOInputs] = Field(default=None)
    updated_at: str = Field(default_factory=utc_now_iso)

    def effective_max_drawdown_pct(self) -> float:
        if self.input_mode == "ADVANCED_CFO" and self.advanced_cfo is not None:
            return self.advanced_cfo.max_position_drawdown_pct
        return self.max_position_drawdown_pct

    def effective_shariah_only(self) -> bool:
        if self.input_mode == "ADVANCED_CFO" and self.advanced_cfo is not None:
            return self.advanced_cfo.shariah_compliant_only
        return self.shariah_compliant_only
    recheck_days: int = Field(default=7, ge=1, le=60, description="Portfolio review cadence in days (1-60) governing Bucket 3 swing rules.")



UMKMFinancialInput = UMKMProfile


class SolvencyAssessment(BaseModel):
    """Deterministic output of the 3-Bucket Solvency Waterfall (zero LLM arithmetic)."""

    profile_id: str
    business_name: str
    input_mode: Literal["SIMPLE", "ADVANCED_CFO"] = "SIMPLE"
    usd_idr_rate: float
    liquid_cash_idr: float
    effective_monthly_burn_idr: float = 0.0
    min_bank_covenant_idr: float = 0.0
    scheduled_90d_outflows_idr: float = 0.0
    adjusted_ar_inflow_idr: float = 0.0
    projected_30d_liquidity_idr: float = 0.0
    liquidity_confidence_score: float = 0.85
    cash_conversion_cycle_days: Optional[int] = None

    # Bucket 1: Operational Runway Firewall (0% market risk, untouchable IDR)
    bucket_1_floor_idr: float
    bucket_1_funded_idr: float
    runway_months: float
    target_runway_months: float
    runway_breach: bool
    circuit_breaker_state: Literal["HEALTHY", "RUNWAY_BREACH"]
    runway_deficit_idr: float
    runway_deficit_usd: float
    buy_blocked: bool

    # Bucket 2: Near-Term Cash Sweep (30-90d liquidity buffer)
    bucket_2_target_idr: float
    bucket_2_target_usd: float
    bucket_2_policy_requirement_idr: float = 0.0

    # Bucket 3: Macro-Swing Inflation Hedge (explicitly separating new IDR surplus vs total Bucket 3 pool)
    bucket_3_surplus_idr: float
    bucket_3_surplus_usd: float
    bucket_3_new_idr_surplus: float = 0.0
    bucket_3_existing_holdings_usd: float = 0.0
    bucket_3_total_usd_pool: float = 0.0

    # FX Vulnerability, Multi-Currency Net Exposure & Risk Caps
    imported_cogs_pct: float
    cogs_fx_breakdown: dict[str, float] = Field(default_factory=dict)
    export_fx_revenue: dict[str, float] = Field(default_factory=dict)
    net_fx_exposure: dict[str, float] = Field(default_factory=dict)
    natural_hedge_detected: bool = False
    natural_hedge_notes: list[str] = Field(default_factory=list)
    fx_vulnerability_score: float = Field(ge=0.0, le=1.0)
    fx_vulnerability_multiplier: float = Field(ge=1.0, le=2.0)
    max_crypto_pct_bucket3: float
    max_position_drawdown_pct: float = DEFAULT_MAX_POSITION_DRAWDOWN_PCT
    crypto_cap_usd: float
    crypto_cap_formula_note: str = ""
    shariah_compliant_only: bool = False

    # Combined Deployable Treasury Capital (IDR excess + existing brokerage portfolio)
    deployable_from_idr_usd: float
    existing_broker_cash_usd: float
    existing_holdings_usd: float
    total_deployable_usd: float
    total_treasury_idr: float

    warnings: list[str] = Field(default_factory=list)


# --------------------------------------------------------------------------- #
# 2. Portfolio State & Valuation
# --------------------------------------------------------------------------- #
class Holding(BaseModel):
    units: float = Field(ge=0)
    avg_cost: float = Field(ge=0)
    asset_class: Optional[AssetClass] = None


class TradeRecord(BaseModel):
    model_config = ConfigDict(extra="allow")

    timestamp: str = Field(default_factory=utc_now_iso)
    type: Literal["BUY", "SELL", "DEPOSIT", "WITHDRAWAL", "ADJUST", "RECALL_SWEEP", "SURPLUS_DEPLOY"]
    ticker: Optional[str] = None
    units: Optional[float] = None
    price: Optional[float] = None
    gross_value: Optional[float] = None
    fee: Optional[float] = None
    net_value: Optional[float] = None
    currency: str = "USD"
    realized_pnl: Optional[float] = None
    order_id: Optional[str] = None
    proposal_id: Optional[str] = None
    note: Optional[str] = None


class Portfolio(BaseModel):
    cash_usd: float = Field(ge=0)
    cash_idr: float = Field(ge=0, default=0.0)
    holdings: dict[str, Holding] = Field(default_factory=dict)
    trade_history: list[TradeRecord] = Field(default_factory=list)


class PositionValuation(BaseModel):
    ticker: str
    asset_class: Optional[AssetClass]
    units: float
    avg_cost: float
    price: Optional[float]
    price_source: Literal["live", "cache", "cost", "mock"]
    stale: bool = False
    market_value: float
    market_value_idr: float = 0.0
    cost_basis: float
    unrealized_pnl: float
    unrealized_pnl_pct: float
    weight_pct: float = 0.0


class Valuation(BaseModel):
    positions: list[PositionValuation]
    cash_usd: float
    cash_idr: float
    usdidr: Optional[float]
    usdidr_source: str = "mock"
    cash_idr_in_usd: float
    holdings_value: float
    holdings_value_idr: float = 0.0
    total_value: float
    total_value_idr: float = 0.0
    investable_value: float
    cash_drag_pct: float
    total_cost_basis: float
    total_unrealized_pnl: float
    total_unrealized_pnl_pct: float
    realized_pnl_total: float
    warnings: list[str] = Field(default_factory=list)


# --------------------------------------------------------------------------- #
# 3. Multi-Source Macro Data & Catalysts
# --------------------------------------------------------------------------- #
class DataPoint(BaseModel):
    """Single macro feed observation with explicit provenance and degradation flags."""

    value: Any = None
    fetched_at: Optional[str] = None
    stale: bool = False
    available: bool = True
    source_url: Optional[str] = None
    note: Optional[str] = None


def unavailable_dp(note: str = "not fetched", source_url: Optional[str] = None) -> DataPoint:
    return DataPoint(value=None, available=False, stale=False, source_url=source_url, note=note)


class MacroSnapshot(BaseModel):
    generated_at: str = Field(default_factory=utc_now_iso)
    treasury_10y: DataPoint
    cpi: DataPoint
    fed_funds: DataPoint
    cot: DataPoint
    fed_press: DataPoint
    fedwatch: DataPoint
    bps_cpi_id: DataPoint = Field(default_factory=lambda: unavailable_dp("BPS adapter not run"))
    bi_jisdor: DataPoint = Field(default_factory=lambda: unavailable_dp("BI/JISDOR adapter not run"))
    econ_calendar: DataPoint = Field(default_factory=lambda: unavailable_dp("Calendar adapter not run"))

    def field_items(self) -> list[tuple[str, DataPoint]]:
        return [
            ("treasury_10y", self.treasury_10y),
            ("cpi", self.cpi),
            ("fed_funds", self.fed_funds),
            ("cot", self.cot),
            ("fed_press", self.fed_press),
            ("fedwatch", self.fedwatch),
            ("bps_cpi_id", self.bps_cpi_id),
            ("bi_jisdor", self.bi_jisdor),
            ("econ_calendar", self.econ_calendar),
        ]

    def compact_for_llm(self) -> dict[str, Any]:
        """Return compact dict preserving stale/available/source_url provenance for the agent."""
        out: dict[str, Any] = {"generated_at": self.generated_at}
        for name, dp in self.field_items():
            out[name] = {
                "value": dp.value if dp.available else None,
                "available": dp.available,
                "stale": dp.stale,
                "source_url": dp.source_url,
                "note": dp.note,
            }
        return out


class MacroCatalyst(BaseModel):
    code: str
    title: str
    severity: Literal["LOW", "MEDIUM", "HIGH", "CRITICAL"]
    summary: str
    source_name: str
    source_url: str
    stale: bool = False


# --------------------------------------------------------------------------- #
# 4. Macro Regime, Deterministic Allocator & Friction Execution Models
# --------------------------------------------------------------------------- #
class MacroRegime(str, Enum):
    RISK_ON = "Risk-On"
    RISK_OFF = "Risk-Off"
    INFLATIONARY_SHOCK = "Inflationary-Shock"
    NEUTRAL = "Neutral"


_ABBREVIATIONS = ("U.S.", "U.K.", "e.g.", "i.e.", "vs.", "approx.", "Inc.", "Jr.", "Dr.", "St.", "No.")
_SENTENCE_SPLIT = re.compile(r"(?<=[.!?])\s+(?=[\"'(\[]?[A-Z0-9])")


def count_sentences(text: str) -> int:
    cleaned = text.strip()
    for abbr in _ABBREVIATIONS:
        cleaned = cleaned.replace(abbr, abbr.replace(".", ""))
    if not cleaned:
        return 0
    parts = [p for p in _SENTENCE_SPLIT.split(cleaned) if p.strip()]
    return len(parts)


class AnalystOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    macro_regime: MacroRegime = Field(description="One of: Risk-On, Risk-Off, Inflationary-Shock, Neutral.")
    target_allocations: dict[Bucket, float] = Field(
        description="Target deployable percentages (0-100) per sleeve, summing to <= 100."
    )
    conviction_score: float = Field(ge=0.0, le=1.0)
    rationale: str = Field(description="Exactly 2 sentences explaining the macro regime and treasury action.")

    @field_validator("target_allocations")
    @classmethod
    def _check_allocations(cls, v: dict[Bucket, float]) -> dict[Bucket, float]:
        if not v:
            raise ValueError("target_allocations must contain at least one bucket")
        for bucket, pct in v.items():
            if pct < 0 or pct > 100:
                raise ValueError(f"allocation for '{bucket.value}' must be within 0-100, got {pct}")
        total = sum(v.values())
        if total > 100.0 + 1e-6:
            raise ValueError(f"target_allocations must sum to <= 100, got {total:.4f}")
        return v

    @field_validator("rationale")
    @classmethod
    def _check_rationale(cls, v: str) -> str:
        v = v.strip()
        n = count_sentences(v)
        if n != 2:
            raise ValueError(f"rationale must be exactly 2 sentences, got {n}")
        return v

    @property
    def cash_pct(self) -> float:
        return max(0.0, 100.0 - sum(self.target_allocations.values()))


class AnalysisResult(BaseModel):
    output: AnalystOutput
    source: Literal["antigravity-llm", "rule-based", "mock"]
    attempts: int = 1
    notes: list[str] = Field(default_factory=list)


class AllocationPlan(BaseModel):
    """Deterministic target weights across Bucket 2 + Bucket 3 deployable capital."""

    macro_regime: MacroRegime
    conviction_score: float
    target_allocations: dict[Bucket, float]
    cash_reserve_pct: float
    bucket_2_share_pct: float
    bucket_3_share_pct: float
    crypto_cap_usd: float
    crypto_cap_pct_of_deployable: float
    event_volatility_guard: bool = False
    shariah_filter_applied: bool = False
    duration_warning_active: bool = False
    duration_warning_note: str = ""
    rationale: str
    notes: list[str] = Field(default_factory=list)


class ExecutionResult(BaseModel):
    """Friction-adjusted outcome of a single BUY or SELL with PMK 50/2025 itemization."""

    side: Literal["BUY", "SELL"]
    asset_class: AssetClass
    broker_profile: str = "PLUANG"
    mid_price: float
    exec_price: float
    units: float
    gross_value: float
    fee_usd: float
    tax_ppn_usd: float = 0.0
    tax_pph_usd: float = 0.0
    exchange_fee_usd: float = 0.0
    spread_cost_usd: float
    fx_conversion_fee_usd: float = 0.0
    net_value: float
    tax_regime_note: str = ""

    @property
    def total_friction_usd(self) -> float:
        return self.fee_usd + self.spread_cost_usd + self.fx_conversion_fee_usd


class TradeInstruction(BaseModel):
    action: Literal["BUY", "SELL", "HOLD"]
    asset: str
    pluang_ticker: str
    asset_class: Optional[AssetClass] = None
    units: float = 0.0
    total_value: float = 0.0
    total_value_idr: float = 0.0
    est_fee: float = 0.0
    tax_ppn_usd: float = 0.0
    tax_pph_usd: float = 0.0
    exchange_fee_usd: float = 0.0
    spread_cost_usd: float = 0.0
    fx_conversion_fee_usd: float = 0.0
    currency: Literal["USD", "IDR"] = "USD"
    display_price: Optional[float] = None
    net_value: float = 0.0
    mid_price: Optional[float] = None
    exec_price: Optional[float] = None
    pct_of_position: Optional[float] = None
    pluang_alt: str = "-"

    # Institutional Execution Mechanics (Patch Phase B)
    order_type: Literal["MARKET", "LIMIT"] = "LIMIT"
    order_class: Literal["SIMPLE", "BRACKET"] = "SIMPLE"
    time_in_force: Literal["DAY", "GTC"] = "DAY"
    limit_price: Optional[float] = None
    stop_loss_price: Optional[float] = None
    take_profit_price: Optional[float] = None
    atr_14_used: Optional[float] = None
    bracket_mode: Literal["NATIVE_BRACKET", "SYNTHETIC_GUARDRAIL", "NONE"] = "NONE"
    risk_reward_ratio: Optional[float] = None
    leverage_used: Literal[1.0] = 1.0
    extended_hours: bool = False

    effective_duration_yrs: float = 0.0
    duration_warning: Optional[str] = None
    tax_regime_note: str = ""
    note: str = ""

    @property
    def symbol(self) -> str:
        return self.pluang_ticker


# --------------------------------------------------------------------------- #
# 5. HITL Proposals, Guardrails, Broker Receipts, Audit Logs & Agent Traces
# --------------------------------------------------------------------------- #
class ProposalStatus(str, Enum):
    PENDING_APPROVAL = "PENDING_APPROVAL"
    EXECUTED = "EXECUTED"
    REJECTED = "REJECTED"
    MODIFIED = "MODIFIED"
    SUPERSEDED = "SUPERSEDED"
    EXPIRED = "EXPIRED"
    ABORTED_DRIFT = "ABORTED_DRIFT"
    ABORTED_SOLVENCY = "ABORTED_SOLVENCY"


class BucketStateSnapshot(BaseModel):
    """Exact Before / After 3-Bucket & allocation snapshot for HITL human review."""

    liquid_cash_idr: float
    bucket_1_floor_idr: float
    bucket_1_status: Literal["HEALTHY", "RUNWAY_BREACH"]
    bucket_2_sweep_idr: float
    bucket_3_surplus_idr: float
    runway_months: float
    broker_cash_usd: float
    holdings_value_usd: float
    total_treasury_idr: float
    sleeve_weights_pct: dict[str, float] = Field(default_factory=dict)


class FeeSummary(BaseModel):
    total_tax_ppn_usd: float = 0.0
    total_tax_pph_usd: float = 0.0
    total_exchange_fee_usd: float = 0.0
    total_spread_cost_usd: float = 0.0
    total_fx_conversion_fee_usd: float = 0.0
    dividend_tax_note: str = "Unleveraged US ETFs carry 15% US dividend withholding tax on Pluang."
    total_one_way_friction_usd: float = 0.0
    total_one_way_friction_idr: float = 0.0
    est_round_trip_friction_usd: float = 0.0
    est_hedge_benefit_usd: float = 0.0
    ev_ratio: float = 0.0
    ev_gate_passed: bool = True
    anti_churn_status: Literal["PASSED", "HOLD_TRIGGERED", "BYPASSED_EMERGENCY"] = "PASSED"
    ev_badge_text: str = ""
    tax_regime_summary: str = "PMK No. 50 Tahun 2025 (Crypto: 0% PPN, 0.21% PPh 22 Final)"


class BrokerOrderReceipt(BaseModel):
    order_id: str
    idempotency_key: str
    broker_mode: str
    symbol: str
    side: Literal["BUY", "SELL"]
    order_type: Literal["MARKET", "LIMIT"] = "LIMIT"
    order_class: Literal["SIMPLE", "BRACKET"] = "SIMPLE"
    bracket_mode: Literal["NATIVE_BRACKET", "NATIVE_OCO", "SYNTHETIC_GUARDRAIL", "NONE"] = "NONE"
    limit_price: Optional[float] = None
    stop_loss_price: Optional[float] = None
    take_profit_price: Optional[float] = None
    child_stop_loss_id: Optional[str] = None
    child_take_profit_id: Optional[str] = None
    bracket_status: Literal["ARMED", "PENDING_ENTRY_FILL", "FALLBACK_SYNTHETIC", "NONE"] = "NONE"
    execution_venue: str = "MOCK_SIMULATOR"
    external_order_id: Optional[str] = None
    external_order_list_id: Optional[str] = None
    client_order_id: Optional[str] = None
    metadata: dict[str, Any] = Field(default_factory=dict)
    requested_units: float
    filled_units: float
    mid_price_usd: float
    fill_price_usd: float
    gross_usd: float
    net_usd: float
    fee_usd: float
    tax_ppn_usd: float = 0.0
    tax_pph_usd: float = 0.0
    exchange_fee_usd: float = 0.0
    spread_cost_usd: float = 0.0
    status: Literal["FILLED", "OPEN", "TICKET_READY", "REJECTED"]
    executed_at: str = Field(default_factory=utc_now_iso)
    manual_ticket: Optional[dict[str, Any]] = None


class ExecutionProposal(BaseModel):
    proposal_id: str
    idempotency_key: str
    run_id: str
    profile_id: str
    business_name: str
    mode: Literal["PROACTIVE_HEDGE", "EMERGENCY_RECALL", "HOLD_NO_ACTION"]
    status: ProposalStatus = ProposalStatus.PENDING_APPROVAL
    broker_mode: str
    broker_fee_profile: str
    agent_engine: Literal["GEMINI_INTERACTIONS", "ANTIGRAVITY_LLM", "RULE_FALLBACK", "MOCK_AGENT"]
    user_goal: str = "Protect UMKM working capital and hedge idle excess surplus against IDR inflation/FX risk."

    created_at: str
    expires_at: str
    ttl_seconds: int = PROPOSAL_TTL_SECONDS

    usd_idr_snapshot: float
    price_snapshots: dict[str, float] = Field(default_factory=dict)
    macro_regime: MacroRegime
    conviction_score: float
    rationale: str
    catalysts: list[MacroCatalyst] = Field(default_factory=list)

    before_state: BucketStateSnapshot
    after_state: BucketStateSnapshot
    instructions: list[TradeInstruction] = Field(default_factory=list)
    fee_summary: FeeSummary

    cap_override_pct: Optional[float] = None
    recheck_days: int = 7
    consultation_brief: str = ""
    consultation_brief_source: Literal["GEMINI", "TEMPLATE"] = "TEMPLATE"
    idr_cash_delta: float = 0.0
    guardrail_checks: list[str] = Field(default_factory=list)
    receipts: list[BrokerOrderReceipt] = Field(default_factory=list)
    decided_at: Optional[str] = None
    decision_note: Optional[str] = None


class AgentTraceEventType(str, Enum):
    TRIGGER = "TRIGGER"
    THOUGHT = "THOUGHT"
    SUBTASK_PLAN = "SUBTASK_PLAN"
    TOOL_CALL = "TOOL_CALL"
    TOOL_RESULT = "TOOL_RESULT"
    GUARDRAIL_CHECK = "GUARDRAIL_CHECK"
    HITL_PAUSE = "HITL_PAUSE"
    EXECUTED = "EXECUTED"
    ABORTED = "ABORTED"
    ERROR = "ERROR"


class AgentTraceEvent(BaseModel):
    event_id: str
    run_id: str
    seq: int
    timestamp: str = Field(default_factory=utc_now_iso)
    event_type: AgentTraceEventType
    title: str
    detail: str = ""
    tool_name: Optional[str] = None
    payload: dict[str, Any] = Field(default_factory=dict)
    duration_ms: Optional[float] = None


class AuditLogEntry(BaseModel):
    audit_id: str
    timestamp: str = Field(default_factory=utc_now_iso)
    actor: Literal["AGENT", "HUMAN_OPERATOR", "GUARDRAIL_ENGINE", "SCENARIO_INJECTOR"]
    action: str
    proposal_id: Optional[str] = None
    run_id: Optional[str] = None
    status: str
    summary: str
    metadata: dict[str, Any] = Field(default_factory=dict)
