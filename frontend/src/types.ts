export interface AuthUserState {
  uid: string;
  isAnonymous: boolean;
  email: string | null;
  provider: 'firebase' | 'session_fallback';
}

export interface HealthResponse {
  status: string;
  app_env: string;
  execution_mode: string;
  broker_label?: string;
  binance_testnet_configured?: boolean;
  storage_mode: string;
  agent_mode: string;
  offline_mode: boolean;
  broker_fee_profile: string;
  active_agent_engine: 'GEMINI_INTERACTIONS' | 'ANTIGRAVITY_LLM' | 'RULE_FALLBACK' | 'MOCK_AGENT';
  configured_agent_engine?: 'GEMINI_INTERACTIONS' | 'ANTIGRAVITY_LLM' | 'RULE_FALLBACK' | 'MOCK_AGENT';
  llm_status_note: string;
  simulated_drift: {
    enabled: boolean;
    drift_pct: number;
  };
  max_slippage_pct: number;
  firebase_auth_required?: boolean;
}

export interface AdvancedCFOInputs {
  accounts_receivable_30d_idr: number;
  ar_collection_haircut_pct: number;
  monthly_debt_service_idr: number;
  min_bank_covenant_idr: number;
  scheduled_90d_outflows_idr: number;
  cogs_fx_breakdown: Record<string, number> | null;
  export_fx_revenue: Record<string, number>;
  cash_conversion_cycle_days: number | null;
  max_crypto_pct_of_bucket3: number;
  max_position_drawdown_pct: number;
  shariah_compliant_only: boolean;
}

export interface UMKMProfile {
  profile_id: string;
  business_name: string;
  sector: string;
  input_mode: 'SIMPLE' | 'ADVANCED_CFO';
  liquid_cash_idr: number;
  monthly_opex_idr: number;
  payables_30d_idr: number;
  revenue_stddev_idr: number;
  imported_cogs_pct: number;
  target_runway_months: number;
  volatility_buffer_k: number;
  cash_sweep_months: number;
  max_crypto_pct_bucket3: number;
  max_position_drawdown_pct?: number;
  shariah_compliant_only?: boolean;
  recheck_days?: number;
  advanced_cfo?: AdvancedCFOInputs | null;
  updated_at?: string;
}

export interface SolvencyAssessment {
  profile_id: string;
  business_name: string;
  input_mode: 'SIMPLE' | 'ADVANCED_CFO';
  usd_idr_rate: number;
  liquid_cash_idr: number;
  effective_monthly_burn_idr: number;
  min_bank_covenant_idr: number;
  scheduled_90d_outflows_idr: number;
  adjusted_ar_inflow_idr: number;
  projected_30d_liquidity_idr: number;
  liquidity_confidence_score: number;
  cash_conversion_cycle_days: number | null;
  bucket_1_floor_idr: number;
  bucket_1_funded_idr: number;
  runway_months: number;
  target_runway_months: number;
  runway_breach: boolean;
  circuit_breaker_state: 'HEALTHY' | 'RUNWAY_BREACH';
  runway_deficit_idr: number;
  runway_deficit_usd: number;
  buy_blocked: boolean;
  bucket_2_target_idr: number;
  bucket_2_target_usd: number;
  bucket_2_policy_requirement_idr: number;
  bucket_3_surplus_idr: number;
  bucket_3_surplus_usd: number;
  bucket_3_new_idr_surplus: number;
  bucket_3_existing_holdings_usd: number;
  bucket_3_total_usd_pool: number;
  imported_cogs_pct: number;
  cogs_fx_breakdown: Record<string, number>;
  export_fx_revenue: Record<string, number>;
  net_fx_exposure: Record<string, number>;
  natural_hedge_detected: boolean;
  natural_hedge_notes: string[];
  fx_vulnerability_score: number;
  fx_vulnerability_multiplier: number;
  max_crypto_pct_bucket3: number;
  max_position_drawdown_pct: number;
  crypto_cap_usd: number;
  crypto_cap_formula_note: string;
  shariah_compliant_only: boolean;
  deployable_from_idr_usd: number;
  existing_broker_cash_usd: number;
  existing_holdings_usd: number;
  total_deployable_usd: number;
  total_treasury_idr: number;
  warnings: string[];
}

export interface CsvUploadAnalysisResponse {
  status: 'READY_TO_APPLY' | 'NEEDS_CONFIRMATION';
  parser_used: 'STRICT' | 'AI_MAPPER' | 'HEURISTIC_MAPPER';
  detected_format: 'CANONICAL_TEMPLATE' | 'SUMMARY_SHEET' | 'CASHFLOW_LEDGER';
  column_mapping: Record<string, string>;
  derived_metrics_notes: string[];
  extracted_profile: UMKMProfile;
  confidence: number;
  unmapped_columns: string[];
  warnings: string[];
  profile?: UMKMProfile;
  solvency?: SolvencyAssessment;
}

export interface PositionValuation {
  ticker: string;
  asset_class: string | null;
  units: number;
  avg_cost: number;
  price: number | null;
  price_source: 'live' | 'cache' | 'cost' | 'mock';
  stale: boolean;
  market_value: number;
  market_value_idr: number;
  cost_basis: number;
  unrealized_pnl: number;
  unrealized_pnl_pct: number;
  weight_pct: number;
}

export interface Valuation {
  positions: PositionValuation[];
  cash_usd: number;
  cash_idr: number;
  usdidr: number | null;
  usdidr_source: string;
  cash_idr_in_usd: number;
  holdings_value: number;
  holdings_value_idr: number;
  total_value: number;
  total_value_idr: number;
  investable_value: number;
  cash_drag_pct: number;
  total_cost_basis: number;
  total_unrealized_pnl: number;
  total_unrealized_pnl_pct: number;
  realized_pnl_total: number;
  warnings: string[];
}

export interface ScenarioMeta {
  scenario_id: string;
  title: string;
  subtitle: string;
  badge: string;
  expected_outcome: string;
  description: string;
  umkm_profile: UMKMProfile;
}

export interface DataPoint<T = Record<string, unknown>> {
  value: T | null;
  fetched_at: string | null;
  stale: boolean;
  available: boolean;
  source_url: string | null;
  note: string | null;
}

export interface MacroSnapshot {
  generated_at: string;
  treasury_10y: DataPoint<{
    yield_pct?: number;
    change_1m_bp?: number;
    japan_10y_jgb_pct?: number;
    usdjpy?: number;
    as_of?: string;
  }>;
  cpi: DataPoint<{ yoy_pct?: number; mom_pct?: number; as_of?: string }>;
  fed_funds: DataPoint<{ effective_rate?: number; as_of?: string }>;
  cot: DataPoint<Record<string, unknown>>;
  fed_press: DataPoint<Array<{ title: string; date: string; link: string }>>;
  fedwatch: DataPoint<{
    next_meeting?: string;
    p_cut_25bp?: number;
    p_hike_25bp?: number;
    p_pause?: number;
    expected_change_bp?: number;
  }>;
  bps_cpi_id: DataPoint<{ ihk_yoy_pct?: number; volatile_food_yoy_pct?: number; target_band?: string }>;
  bi_jisdor: DataPoint<{
    bi_rate_pct?: number;
    jisdor_usd_idr?: number;
    usd_idr_chg_30d_pct?: number;
    bi_fed_spread_bp?: number;
  }>;
  econ_calendar: DataPoint<{
    next_fomc_date?: string;
    next_bi_rdg_date?: string;
    event_volatility_window?: boolean;
    skipped_non_rate_sessions?: string[];
  }>;
}

export interface MacroCatalyst {
  code: string;
  title: string;
  severity: 'LOW' | 'MEDIUM' | 'HIGH' | 'CRITICAL';
  summary: string;
  source_name: string;
  source_url: string;
  stale: boolean;
}

export interface BucketStateSnapshot {
  liquid_cash_idr: number;
  bucket_1_floor_idr: number;
  bucket_1_status: 'HEALTHY' | 'RUNWAY_BREACH';
  bucket_2_sweep_idr: number;
  bucket_3_surplus_idr: number;
  runway_months: number;
  broker_cash_usd: number;
  holdings_value_usd: number;
  total_treasury_idr: number;
  sleeve_weights_pct: Record<string, number>;
}

export interface TradeInstruction {
  action: 'BUY' | 'SELL' | 'HOLD';
  asset: string;
  pluang_ticker: string;
  asset_class: string | null;
  units: number;
  total_value: number;
  total_value_idr: number;
  est_fee: number;
  tax_ppn_usd: number;
  tax_pph_usd: number;
  exchange_fee_usd: number;
  spread_cost_usd: number;
  fx_conversion_fee_usd?: number;
  currency?: 'USD' | 'IDR';
  display_price?: number | null;
  net_value: number;
  mid_price: number | null;
  exec_price: number | null;
  pct_of_position: number | null;
  pluang_alt: string;
  order_type: 'MARKET' | 'LIMIT';
  order_class: 'SIMPLE' | 'BRACKET';
  time_in_force: 'DAY' | 'GTC';
  limit_price: number | null;
  stop_loss_price: number | null;
  take_profit_price: number | null;
  atr_14_used: number | null;
  bracket_mode: 'NATIVE_BRACKET' | 'SYNTHETIC_GUARDRAIL' | 'NONE';
  risk_reward_ratio: number | null;
  leverage_used: number;
  extended_hours: boolean;
  effective_duration_yrs: number;
  duration_warning: string | null;
  tax_regime_note: string;
  note: string;
}

export interface FeeSummary {
  total_tax_ppn_usd: number;
  total_tax_pph_usd: number;
  total_exchange_fee_usd: number;
  total_spread_cost_usd: number;
  total_fx_conversion_fee_usd?: number;
  total_one_way_friction_usd: number;
  total_one_way_friction_idr: number;
  est_round_trip_friction_usd: number;
  est_hedge_benefit_usd: number;
  ev_ratio: number;
  ev_gate_passed: boolean;
  anti_churn_status: 'PASSED' | 'HOLD_TRIGGERED' | 'BYPASSED_EMERGENCY';
  ev_badge_text: string;
  tax_regime_summary: string;
  dividend_tax_note?: string;
}

export interface BrokerOrderReceipt {
  order_id: string;
  idempotency_key: string;
  broker_mode: string;
  symbol: string;
  side: 'BUY' | 'SELL';
  order_type: 'MARKET' | 'LIMIT';
  order_class: 'SIMPLE' | 'BRACKET';
  bracket_mode: 'NATIVE_BRACKET' | 'NATIVE_OCO' | 'SYNTHETIC_GUARDRAIL' | 'NONE';
  limit_price: number | null;
  stop_loss_price: number | null;
  take_profit_price: number | null;
  child_stop_loss_id: string | null;
  child_take_profit_id: string | null;
  bracket_status: 'ARMED' | 'PENDING_ENTRY_FILL' | 'FALLBACK_SYNTHETIC' | 'NONE';
  execution_venue?: string;
  external_order_id?: string | null;
  external_order_list_id?: string | null;
  client_order_id?: string | null;
  metadata?: Record<string, unknown>;
  requested_units: number;
  filled_units: number;
  mid_price_usd: number;
  fill_price_usd: number;
  gross_usd: number;
  net_usd: number;
  fee_usd: number;
  tax_ppn_usd: number;
  tax_pph_usd: number;
  exchange_fee_usd: number;
  spread_cost_usd: number;
  status: 'FILLED' | 'OPEN' | 'TICKET_READY' | 'REJECTED';
  executed_at: string;
  manual_ticket?: Record<string, unknown> | null;
}

export type ProposalStatus =
  | 'PENDING_APPROVAL'
  | 'EXECUTED'
  | 'REJECTED'
  | 'MODIFIED'
  | 'SUPERSEDED'
  | 'EXPIRED'
  | 'ABORTED_DRIFT'
  | 'ABORTED_SOLVENCY';

export interface ExecutionProposal {
  proposal_id: string;
  idempotency_key: string;
  run_id: string;
  profile_id: string;
  business_name: string;
  mode: 'PROACTIVE_HEDGE' | 'EMERGENCY_RECALL' | 'HOLD_NO_ACTION';
  status: ProposalStatus;
  broker_mode: string;
  broker_fee_profile: string;
  agent_engine: 'GEMINI_INTERACTIONS' | 'ANTIGRAVITY_LLM' | 'RULE_FALLBACK' | 'MOCK_AGENT';
  user_goal: string;
  created_at: string;
  expires_at: string;
  ttl_seconds: number;
  usd_idr_snapshot: number;
  price_snapshots: Record<string, number>;
  macro_regime: string;
  conviction_score: number;
  rationale: string;
  catalysts: MacroCatalyst[];
  before_state: BucketStateSnapshot;
  after_state: BucketStateSnapshot;
  instructions: TradeInstruction[];
  fee_summary: FeeSummary;
  cap_override_pct: number | null;
  recheck_days?: number;
  consultation_brief?: string;
  consultation_brief_source?: 'GEMINI' | 'TEMPLATE';
  idr_cash_delta: number;
  guardrail_checks: string[];
  receipts: BrokerOrderReceipt[];
  decided_at: string | null;
  decision_note: string | null;
}

export type AgentTraceEventType =
  | 'TRIGGER'
  | 'THOUGHT'
  | 'SUBTASK_PLAN'
  | 'TOOL_CALL'
  | 'TOOL_RESULT'
  | 'GUARDRAIL_CHECK'
  | 'HITL_PAUSE'
  | 'EXECUTED'
  | 'ABORTED'
  | 'ERROR';

export interface AgentTraceEvent {
  event_id: string;
  run_id: string;
  seq: number;
  timestamp: string;
  event_type: AgentTraceEventType;
  title: string;
  detail: string;
  tool_name: string | null;
  payload: Record<string, unknown>;
  duration_ms: number | null;
}

export interface AuditLogEntry {
  audit_id: string;
  timestamp: string;
  actor: 'AGENT' | 'HUMAN_OPERATOR' | 'GUARDRAIL_ENGINE' | 'SCENARIO_INJECTOR';
  action: string;
  proposal_id: string | null;
  run_id: string | null;
  status: string;
  summary: string;
  metadata: Record<string, unknown>;
}

export interface PluangCatalogAsset {
  symbol: string;
  name: string;
  asset_class: 'US_EQUITY' | 'IDX_EQUITY' | 'CRYPTO' | 'DIGITAL_GOLD' | 'MUTUAL_FUND';
  native_currency: 'IDR' | 'USD';
  macro_bucket: string;
  supports_bracket: boolean;
  default_atr_pct: number;
  fallback_price_usd?: number | null;
}

export interface HoldingInputItem {
  ticker: string;
  asset_class: string;
  input_mode: 'VALUE' | 'UNITS';
  value_amount?: number;
  value_currency?: 'IDR' | 'USD';
  units?: number;
  avg_cost_usd?: number;
}

export interface PortfolioUpdatePayload {
  cash_usd: number;
  cash_idr?: number;
  holdings: HoldingInputItem[];
}
