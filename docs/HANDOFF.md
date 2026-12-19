# Engineering Handoff Log — UMKM Solvency-First Autonomous Treasury Copilot (v2.0)

## v1.0 Baseline (Phases 1–5) — COMPLETED
- Offline-first 3-Bucket Solvency Firewall, 6-tool SSE agent orchestrator, FastAPI backend, and 3-column React dashboard verified (`18/18` pytest + Vite build).

---

## v2.0 Patch Phase A — Global Non-IDR Universe & Snapshot Bug Fixes (COMPLETED)
- Renamed legacy `"Short Equities/Hedge"` sleeve label everywhere across backend, fixtures, runtime storage, and React UI to **`"Cash Sweep / Short-Term Bonds"`**.
- Fixed Preset 3 `HOLD_NO_ACTION` badge text (`"HOLD • Within No-Trade Band (0 Trades Needed)"`) and anti-churn trace (`"Anti-Churn Gate: HOLD TRIGGERED — Drift inside band / below 2.50x friction hurdle; 0 orders staged"`).
- Separated `bucket_3_new_idr_surplus` from `bucket_3_total_usd_pool` in `backend/app/solvency.py` with explicit `crypto_cap_formula_note` and `$0.00` clamping during `RUNWAY_BREACH` or `0%` CFO policy.
- Kept Bucket 1 100% locked in IDR bank cash while upgrading Bucket 2 & 3 to the 9-instrument **Global Hard-Currency Sovereign & Reserve Hedge Universe** (`SGOV`, `STIP`, `GLD`, `UUP`, `FXY`, `FXF`, `IGOV`, `QQQ`, `BTC`), restricting legacy `RDPU` strictly to sell-only liquidation, adding `IGOV` (7.37y duration) yield-spike avoidance, and adding the `shariah_mode=True` non-interest filter.
- Updated `fixtures/` macro & price snapshots to realistic Dec 2026 benchmarks (Preset 1 USD/IDR `Rp 18,400`, US 10Y `4.99%`, Japan 10Y JGB `2.70%`, USDJPY `161.60`).

---

## v2.0 Patch Phase B — Execution Mechanics: Limit Orders & ATR Bracket Orders (COMPLETED)
- Extended `TradeInstruction` & `BrokerOrderReceipt` (`backend/app/models.py`) with `order_type` (`MARKET | LIMIT`), `order_class` (`SIMPLE | BRACKET`), `time_in_force` (`DAY | GTC`), `limit_price`, `stop_loss_price`, `take_profit_price`, `atr_14_used`, `bracket_mode` (`NATIVE_BRACKET | SYNTHETIC_GUARDRAIL | NONE`), `risk_reward_ratio`, `leverage_used: Literal[1.0] = 1.0`, `child_stop_loss_id`, `child_take_profit_id`, and `bracket_status`.
- Implemented deterministic pricing & Alpaca whole-share bracket rules in `backend/app/rebalancer.py`:
  - `EMERGENCY_RECALL` sells -> `MARKET / SIMPLE / DAY`.
  - Bucket 2 (`SGOV`, `STIP`) -> `LIMIT (+/- 5 bps) / SIMPLE / NONE` (zero stop-loss).
  - Bucket 3 buys -> `LIMIT (-15 bps)` + `2.0x ATR(14)` Cut-Loss (clamped by CFO `max_position_drawdown_pct`) + `3.0x ATR(14)` Take-Profit (`>= 1.50x` R:R); whole-share US ETFs (`floor(units) >= 1`) route as `BRACKET / NATIVE_BRACKET / GTC`, while crypto (`BTC`) and sub-1-share orders route as `SIMPLE / SYNTHETIC_GUARDRAIL`.
- Wired `AlpacaPaperAdapter.build_order_request()` (`order_class="bracket"`, OCO `take_profit` & `stop_loss` legs, `extended_hours=False`), `MockBrokerAdapter` armed child SL/TP order IDs, and `validate_bracket_and_leverage_invariants()` in `backend/app/guardrails.py`.

---

## v2.0 Patch Phase C — Simple Mode (5 Inputs) vs. Advanced CFO Mode (COMPLETED)
- Added `input_mode: "SIMPLE" | "ADVANCED_CFO"` and `AdvancedCFOInputs` (`backend/app/models.py`, `backend/app/solvency.py`):
  - **30d Accounts Receivable + Haircut %:** Computes `adjusted_ar_inflow_idr` and `projected_30d_liquidity_idr` informational cushion without relaxing the hard Bucket 1 bank-cash floor.
  - **Debt Service & Covenants:** `effective_monthly_burn_idr = monthly_opex_idr + monthly_debt_service_idr`; `min_bank_covenant_idr` added directly to `bucket_1_floor_idr`.
  - **Scheduled 90d Lump-Sum Outflows:** Flows directly into `bucket_2_policy_requirement_idr` (`SGOV` cash sweep protection for THR / PPh Badan / lease renewals).
  - **Multi-Currency COGS vs. Export Natural FX Hedge:** Deterministic `net_fx_exposure[ccy] = max(0, cogs_fx[ccy] - export_fx[ccy])` across `USD, JPY, CNY, EUR` with explicit Natural Hedge insight & trace notes.
  - **Cash Conversion Cycle (`cash_conversion_cycle_days`):** Dynamically scales Bucket 1 runway multiplier (`<=30d -> 1.5x`, `31–60d -> 2.0x`, `61–90d -> 2.5x`, `>90d -> 3.0x`).
  - **CFO Risk Policy Overrides:** `max_crypto_pct_of_bucket3` (`0%–20%`), `max_position_drawdown_pct`, and `shariah_compliant_only`.

---

## v2.0 Patch Phase D — Smart Messy-CSV Upload + Template Download (COMPLETED)
- Built `backend/app/csv_mapper.py` and wired 3 endpoints in `backend/app/api.py`:
  - `GET /api/umkm/csv-template` (`?mode=simple` & `?mode=advanced`).
  - `POST /api/umkm/upload-csv` 2-stage pipeline: Stage 1 `STRICT` fast-path (`status="READY_TO_APPLY"`) and Stage 2 Smart Messy-CSV Mapper (`SUMMARY_SHEET` + `CASHFLOW_LEDGER`) with optional online Antigravity JSON header classifier and offline bilingual heuristic mapper (`OFFLINE_MODE=true`), executing **100% of aggregation, monthly OPEX mean, and revenue StdDev math in deterministic Python/Pandas** and returning `status="NEEDS_CONFIRMATION"` with **zero silent overwrite**.
  - `POST /api/umkm/confirm-csv` persisting the human-reviewed profile and recording an `UMKM_CSV_IMPORTED` audit entry.
- Added realistic Bahasa Indonesia messy CSV fixtures: `fixtures/messy_neraca_ringkas_id.csv` and `fixtures/messy_pos_cashflow_id.csv`.

---

## v2.0 Patch Phase E — Frontend UI Upgrades, Tests & Verification (COMPLETED)
- Upgraded React + TypeScript frontend (`frontend/src/`):
  - `LeftSolvencyColumn.tsx`: Added `Simple (5 Inputs)` | `Advanced CFO` segmented toggle, collapsible CFO drawer (*Liquidity & Covenants*, *Multi-Currency Exposure & Natural Hedge*, *CFO Risk Policy* with `0%–20%` crypto slider & Shariah toggle), **`Template CSV`** download button next to **`Upload CSV`**, projected 30d AR cushion, and explicit Bucket 3 crypto cap formula display.
  - `CsvConfirmModal.tsx`: Interactive **"Confirm Smart-Mapped Financials"** review modal displaying detected format, mapped columns, Python/Pandas calculation notes, editable extracted numbers, and **Apply to Solvency Waterfall / Cancel** actions.
  - `CenterHitlColumn.tsx`: Execution sequence cards displaying `LIMIT BRACKET`, `LIMIT`, `LIMIT • SYNTHETIC SL/TP`, or `MARKET • EMERGENCY` badges, `1:1 NO LEVERAGE` pills, `Buy At / Cut Loss / Take Profit / R:R` price levels, `No Stop-Loss (Bucket 2 Cash Sweep)` badges, `IGOV` duration warning pills, and armed child `SL ID` & `TP ID` badges on executed Broker Receipts.
- Added `backend/tests/test_phase_v2_upgrades.py` covering all 5 required v2.0 test domains.
- **Final Verification Results:**
  - `.\.venv\Scripts\python.exe -m pytest -v` -> **24/24 tests passed** (`0` failures).
  - `Set-Location frontend; npm run build` -> **`tsc -b && vite build` succeeded cleanly** (`0` TypeScript or Vite errors).

---

## v2.1 — Binance Spot Testnet + Hybrid Execution (COMPLETED)
- Added `BinanceTestnetAdapter` (httpx + HMAC-SHA256, clock-offset sync with -1021 retry, exchangeInfo tick/step/minNotional quantization, sanitized <=36-char client IDs, native `/api/v3/orderList/oco` with graceful `SYNTHETIC_GUARDRAIL` fallback), `LiveQuotedPaperAdapter` and `HybridBrokerAdapter` in `backend/app/adapters/brokers.py`; new modes `HYBRID_BINANCE_TESTNET` / `BINANCE_TESTNET`; hard guard refusing non-testnet URLs.
- `BrokerOrderReceipt` gained `execution_venue`, `external_order_id`, `external_order_list_id`, `client_order_id`, `metadata`; `/api/health` exposes `broker_label` + `binance_testnet_configured`; new `GET /api/broker/status`; UI shows venue pills and OCO IDs.
- `backend/tests/conftest.py` now forces `OFFLINE_MODE=true` / `EXECUTION_MODE=MOCK` so a developer `.env` cannot break tests. Manual smoke: `backend/scripts/test_binance_live.py`. See `docs/INTEGRATION_CHECKLIST.md`.


---

## v2.2 — Live End-to-End Bug Fixes (COMPLETED)
- **Eliminated `TypeError: cannot pickle '_thread.RLock'` in `google-antigravity`:** Extracted all 6 agent tools in `backend/app/analyst_agent.py` to pure top-level module functions (`tool_assess_umkm_solvency`, `tool_get_macro_snapshot`, `tool_evaluate_macro_catalysts`, `tool_compute_target_allocation`, `tool_generate_rebalance_proposal`, `tool_stage_hitl_approval`) backed by `contextvars.ContextVar` + thread-safe `_ACTIVE_RUN_REGISTRY`, verified with `copy.deepcopy(fn)`. Installed SDK version in `.venv`: `google-antigravity==0.1.21`.
- **Superseded Duplicate Pending Proposals:** Added `ProposalStatus.SUPERSEDED`; `JsonStorageAdapter.save_proposal()` and `POST /api/scenarios/{id}/load` now atomically supersede any prior `PENDING_APPROVAL` proposals.
- **Whole-Integer Rupiah Cash & HTML5 Step Fix:** Post-execution `liquid_cash_idr` is rounded to whole integer Rupiah in `backend/app/api.py`, and all IDR `<input type="number">` fields in `LeftSolvencyColumn.tsx` now use `step="1"`.
- **Legacy `SELL RDPU` Label Fix:** `rebalancer.py` now labels `RDPU` sells as **`Legacy Indonesian Money Market Fund (RDPU • Sell-Only Liquidation)`** instead of `SGOV`.
- **Free Live `^TNX` Fallback & Macro Tile Clarity:** `data_ingestion.py` fetches live US 10Y yield via Yahoo Finance `^TNX` (divided by `10.0`) when `OFFLINE_MODE=false` and `FRED_API_KEY` is unset; `LeftSolvencyColumn.tsx` distinguishes `BI JISDOR (Cached)` and displays both `UST 10Y / JGB 10Y` values.
- **UI Text & Engine Transparency Fixes:** Updated `HOLD_BADGE_TEXT` to `"HOLD • No-Trade Band / Anti-Churn Gate (0 Trades)"`, changed Emergency Recall footer label to `"Solvency Deficit Restored:"`, and exposed `configured_agent_engine` in `/api/health`.
- **Verification:** `.\.venv\Scripts\python.exe -m pytest -v` -> **37 passed in 14.79s** (including 6 new regression tests in `backend/tests/test_v2_bugfixes.py`).


---

## v2.3 — LLM Latency Optimization & Remaining UI Polish (COMPLETED)
- **Fast Default Model & Sane Timeout (`config.py`, `.env.example`):** Added `DEFAULT_AGENT_MODEL = "gemini-2.5-flash"` (`get_agent_model()`) and `AGENT_LLM_TIMEOUT_SEC = 60` (`get_llm_timeout_sec()`), replacing the bare 180s default timeout.
- **Parallel Tool-Calling Instructions & Compact Tool Payloads (`analyst_agent.py`):** Updated `AGENTIC_COPILOT_INSTRUCTIONS` to batch independent tool calls in 3 parallel turns (Turn 1: solvency + macro; Turn 2: catalysts + allocation; Turn 3: rebalance + HITL stage). Compacted `tool_get_macro_snapshot()` and `tool_generate_rebalance_proposal()` responses (`< 2500` chars) while preserving full payloads in the Glass Box trace.
- **Timing Instrumentation & Clean Timeout Message:** Logs `llm_elapsed_ms` in trace metadata and emits `"Live SDK fallback (TimeoutError: LLM exceeded 60s budget after <last_tool>; resumed remaining tools deterministically)"`.
- **UI Glitches Fixed:**
  - `TopScenarioBar.tsx`: Shows amber **`ENGINE: RULE_FALLBACK (SDK FALLBACK)`** when configured for `ANTIGRAVITY_LLM` and active engine falls back to `RULE_FALLBACK`.
  - `CenterHitlColumn.tsx`: Updated drift simulator subtitle to reference the active broker adapter instead of hardcoded `"Mock Broker"`.
- **Verification:** `.\.venv\Scripts\python.exe -m pytest -v` -> **38 passed in 13.68s**; `npm run build` -> clean TypeScript + Vite production build.


---

## v2.4 — Direct Google AI Studio (`google-genai` Interactions API) + `gemini-3.5-flash-lite` (COMPLETED)
- Replaced the `google-antigravity` Go `localharness` subprocess in `backend/app/analyst_agent.py` with direct **`google-genai` Interactions API** (`client.interactions.create`) using default model **`gemini-3.5-flash-lite`** (`config.py`, `.env.example`, `backend/requirements.txt` updated to `google-genai>=2.3.0`).
- Added explicit JSON-schema `GEMINI_INTERACTIONS_TOOL_DECLARATIONS` passed on every turn, `generation_config={"thinking_level": "medium", "max_output_tokens": 1024}` (zero unsupported penalty parameters), multi-turn `previous_interaction_id` chaining (max 8 turns), parallel `function_call` execution, and direct `thought` step capture into the Agent Glass Box trace.
- Renamed active LLM engine identifier to **`GEMINI_INTERACTIONS`** (UI displays **`ENGINE: GEMINI 3.5 FLASH-LITE`** when live, or amber **`ENGINE: RULE_FALLBACK (FALLBACK)`** on fallback).
- Added `backend/tests/test_gemini_interactions.py`.
- **Verification:** `.\.venv\Scripts\python.exe -m pytest -v` -> **40 passed in 14.62s**.


---

## v2.5 — Fix Interactions API `function_call` Arg Extraction & Defensive Tool Aliases (COMPLETED)
- **Root Cause:** `google-genai` Interactions API `function_call` steps expose `.arguments` (not `.args`), so `getattr(fc, "args", None)` dropped tool arguments and raised `TypeError: tool_compute_target_allocation() missing 2 required positional arguments`.
- **Fix (`backend/app/analyst_agent.py`):**
  - Added `_extract_call_args(step)` checking `.arguments`, `.args`, and `.model_dump()`, parsing JSON strings cleanly.
  - Made all 6 `tool_*` functions accept `**kwargs` safely; `tool_compute_target_allocation` maps common aliases (`macro_regime`, `conviction`, `confidence`) and falls back to `RuleBasedAnalyst` if omitted.
  - Wrapped tool dispatch in `try/except TypeError` to return a structured `{"error": ...}` function result for model retry rather than aborting the live run.
- **Verification:** `.\.venv\Scripts\python.exe -m pytest -v` -> **41 passed in 14.34s** (added `test_extract_call_args_and_defensive_tool_aliases`).


---

## v2.6 — Eliminate Post-Stage LLM Call, Guard Fallback & Per-Request Timeouts (COMPLETED)
- **Immediate Loop Break After `stage_hitl_approval` (`backend/app/analyst_agent.py`):** Added optional `rationale: str` parameter to `stage_hitl_approval` schema and `tool_stage_hitl_approval()` (sanitized through `_clean_rationale()`). The Interactions API loop now returns immediately after `stage_hitl_approval` executes — zero extra post-stage LLM calls.
- **Guarded Fallback Handler:** Inside `except Exception`, if `workspace.staged_proposal` is already populated, it returns the staged proposal cleanly without emitting `Switching to Deterministic Rule-Based Orchestrator` or a contradictory `Macro Regime Classified` trace.
- **Explicit Per-Request HTTP Timeout:** Configured `genai.Client(http_options={"timeout": min(30_000, timeout_sec * 1000)})` and passed remaining `timeout=min(30.0, max(5.0, deadline - time.monotonic()))` to each `client.interactions.create(...)` call.
- **Verification:** `.\.venv\Scripts\python.exe -m pytest -v` -> **43 passed in 14.53s** (added `test_loop_breaks_immediately_after_stage_hitl_approval` and `test_preset_3_resets_macro_cache_without_preset_1_bleed`).
