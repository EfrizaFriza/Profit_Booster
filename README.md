# UMKM Solvency-First Autonomous Treasury Copilot

## 1. Project Header

**Solvency-First Autonomous Treasury Copilot for Indonesian UMKMs**  
**Competition:** Tech League 2026 — Software Development  
**Theme:** *"Agentic Era: Human-AI Collaboration in the Digital Economy"*

Indonesian Small & Medium Enterprises (*Usaha Mikro, Kecil, dan Menengah* / UMKMs) frequently hold all cash in low-yield Rupiah checking accounts—losing purchasing power when USD/IDR depreciates and imported raw-material costs spike—or over-allocate into volatile assets that jeopardize supplier invoices and payroll.

Unlike personal retail trading bots that invest 100% of capital, this copilot enforces a **deterministic 3-Bucket Operational Runway Firewall** in Python (zero LLM arithmetic), deploys **only true excess surplus** into friction- and tax-aware inflation hedges (**PMK No. 50 Tahun 2025**), streams every autonomous tool call transparently in a live **Agent Glass Box**, and pauses at an atomic **Human-in-the-Loop (HITL)** approval gate before any broker order is committed.

> **Non-Custodial & Zero-Key Offline Default:** The system never pools user funds, never promises fixed returns, omits withdrawal endpoints by design, and runs **100% end-to-end locally out-of-the-box with ZERO API keys, ZERO Firebase credentials, and ZERO live broker accounts connected.**

```text
UMKM Inputs / CSV ──► [Bucket 1: Untouchable IDR Runway Firewall (0% Market Risk)]
                             │ (If breached -> RUNWAY_BREACH Circuit Breaker + Lowest-Friction Recall)
                             ▼
                      [Bucket 2: Near-Term Cash Sweep] + [Bucket 3: Macro-Swing Surplus]
                             │
                             ▼
      Autonomous Agent (Google Antigravity SDK / Deterministic Rule Fallback)
        ├── 1. assess_umkm_solvency()       ├── 4. compute_target_allocation()
        ├── 2. get_macro_snapshot()         ├── 5. generate_rebalance_proposal()
        └── 3. evaluate_macro_catalysts()   └── 6. stage_hitl_approval() ──► SSE Glass-Box Trace
                                                       │
                                                       ▼
                     [HITL Gate: 10m TTL + Idempotency Lock + Pre-Commit <=1% Drift Check]
                                                       │
                          ┌────────────────────────────┼────────────────────────────┐
                          ▼                            ▼                            ▼
                    MockBrokerAdapter          AlpacaPaperAdapter         Indodax V2 / Manual RDPU
```

---

## 2. Key Features

### Deterministic 3-Bucket Capital Waterfall (Zero LLM Arithmetic)
1. **Bucket 1 — Operational Runway Firewall (Untouchable IDR Cash):**
   - `bucket_1_floor_idr = (target_runway_months * monthly_opex_idr) + payables_30d_idr + (volatility_buffer_k * revenue_stddev_idr)` (defaults: `2.0` months OPEX + 30d payables + `1.5x` revenue StdDev).
   - **0% market exposure.** If `liquid_cash_idr < bucket_1_floor_idr`, a `RUNWAY_BREACH` circuit breaker blocks all `BUY` orders globally and generates an **Emergency Runway Recall** ranked by lowest combined tax + fee + spread friction.
2. **Bucket 2 — Near-Term Cash Sweep / Short-Term Bonds:** Covers 30–90 day reserves (`1.0x` monthly burn + scheduled 90d lump-sums like THR / PPh Badan) mapped to zero/short-duration US Treasuries & TIPS (`SGOV`, `STIP`) — strictly stop-loss-free, while keeping Bucket 1 100% in IDR bank cash.
3. **Bucket 3 — Global Macro-Swing Sovereign & FX Hedge:** `max(0, liquid_cash_idr - bucket_1_floor_idr - bucket_2_target_idr)`, deployed across global hard-currency reserves (`GLD`, `UUP`, `FXY`, `FXF`, `IGOV`, `QQQ`, and capped `BTC <= 12%`) using **Limit + ATR(14) Volatility-Adjusted Bracket Orders** (`1:1` cash-only, zero leverage), **Multi-Currency Natural FX Hedge** netting (`USD/JPY/CNY/EUR` COGS minus Export FX revenue), and an optional **Shariah / Non-Interest Filter**.
4. **Progressive Disclosure & Smart Messy-CSV Ingestion:** Switch seamlessly between **Simple Mode (5 Inputs)** and **Advanced CFO Mode** (30d AR haircut, debt service, bank covenants, 90d lump-sums, CCC `1.5x–3.0x` runway scaling, `0%–20%` crypto cap, Shariah mode), or upload messy Bahasa Indonesia / English POS & accounting CSVs (`Mekari Jurnal`, `BukuWarung`, bank ledgers) through a 2-stage human-confirmed mapper with 100% deterministic Pandas aggregation.

### All 4 Mandatory Agentic Pillars (Visually Provable in UI)
- **Beyond Text Generation:** Mutates persisted treasury state, enforces atomic storage locks, and commits structured broker orders/tickets.
- **Autonomous Tool Calling:** Executes 6 typed deterministic Python tools (`assess_umkm_solvency`, `get_macro_snapshot`, `evaluate_macro_catalysts`, `compute_target_allocation`, `generate_rebalance_proposal`, `stage_hitl_approval`).
- **Reasoning & Task Decomposition:** Decomposes high-level UMKM treasury goals into ordered subtasks streamed live via Server-Sent Events (SSE) in the **Agent Glass Box** panel with expandable JSON payloads.
- **Human-in-the-Loop (HITL) Guardrails:**
  - **10-Minute Approval TTL:** Stale proposals auto-transition to `EXPIRED`.
  - **Atomic Idempotency (`proposal_id`):** Concurrent or repeated `Approve` clicks return the existing receipt without duplicate orders.
  - **Pre-Commit Drift & Solvency Re-Check:** Re-verifies live/mock quotes and UMKM IDR cash on approval; aborts safely (`ABORTED_DRIFT` or `ABORTED_SOLVENCY`) if price moved `> 1.0%` or solvency fell below Bucket 1.

### Indonesian Regulatory & Market Realism
- **PMK No. 50 Tahun 2025 Crypto Tax Engine:** Models Indonesia's August 2025 crypto tax reform (`0%` PPN on purchases, `0.21%` PPh Pasal 22 Final on domestic sales/swaps) alongside Pluang US Equity (`0.30%` + `11%` VAT = `0.333%`), Indodax V2, Alpaca Paper, and `0%`-fee RDPU schedules.
- **Strict Two-Phase Cash-Pool Rebalancer:** Executes `SELL` orders first (with Primary-to-Alt ticker cascade, e.g., `QQQ -> BTC`), pools net proceeds with non-runway cash, scales `BUY` allocations pro-rata so spend never exceeds cash, applies a `2.5x` round-trip friction Expected-Value (EV) anti-churn gate, and outputs strictly `SELL -> BUY -> HOLD`.
- **US + Indonesian Macro Provenance:** Combines FRED (`DGS10`, `CPIAUCSL`, `DFF`), CFTC COT, Fed RSS, CME FedWatch (updated for the **tentative 2027 FOMC calendar**, skipping the `2027-10-27` non-rate strategy session), BPS WebAPI Indonesian IHK, Bank Indonesia JISDOR USD/IDR, and `< 24h` central-bank volatility guards.

---

## 3. Tech Stack

| Layer | Technology |
| :--- | :--- |
| **Backend Core & Risk Math** | Python 3.13, Pydantic v2, Pandas |
| **Agentic Harness** | Google Antigravity Python SDK (`google-antigravity==0.1.21`) + Deterministic `RuleBasedAgentRunner` Fallback |
| **API & Real-Time Streaming** | FastAPI, Uvicorn, Server-Sent Events (`text/event-stream`) |
| **Frontend Dashboard** | React 19, TypeScript (Strict Mode), Vite 6, Tailwind CSS v4, Lucide Icons |
| **Pluggable Brokers** | `MockBrokerAdapter` (default), `AlpacaPaperAdapter`, `IndodaxAdapter` (HMAC-SHA512 V2, read+trade only), `ManualTicketAdapter` (RDPU/SBN/Pluang) |
| **Pluggable Storage** | `JsonStorageAdapter` (atomic `.tmp`/`os.replace` + `RLock`, default), `FirestoreStorageAdapter` |
| **Testing & Containers** | Pytest (`24` deterministic, v2.0 upgrade, concurrency & API tests), Docker (`python:3.13-slim` Debian/glibc) |

---

## 4. System Prerequisites

- **Python:** `3.11` to `3.13` (tested on Python `3.13.12`)
- **Node.js & npm:** Node `20+` and npm `10+` (tested on Node `24.18.0` / npm `11.16.0`)
- **External Accounts Required for Local Demo:** **None (Zero).**

---

## 5. Environment Variables

Copy `.env.example` to `.env`. By default, `OFFLINE_MODE=true` guarantees zero outbound HTTP requests anywhere.

| Variable | Default | Allowed Values / Purpose |
| :--- | :--- | :--- |
| `APP_ENV` | `local` | `local` \| `production` |
| `OFFLINE_MODE` | `true` | `true` (zero outbound HTTP calls) \| `false` (enable live APIs) |
| `EXECUTION_MODE` | `MOCK` | `MOCK` \| `ALPACA_PAPER` \| `INDODAX_LIVE` \| `MANUAL_TICKET` |
| `STORAGE_MODE` | `JSON` | `JSON` (local thread-safe files) \| `FIRESTORE` |
| `AGENT_MODE` | `AUTO` | `AUTO` (Antigravity LLM -> Rule fallback) \| `RULE` \| `MOCK` |
| `BROKER_FEE_PROFILE` | `MOCK` | `PLUANG` \| `INDODAX` \| `ALPACA_PAPER` \| `MOCK` |
| `GEMINI_API_KEY` | *(empty)* | Optional Gemini key for live `google-antigravity` LLM orchestration |
| `PROFIT_BOOSTER_MODEL` | *(empty)* | Optional model override for `LocalAgentConfig` |
| `FRED_API_KEY` | *(empty)* | Optional St. Louis Fed FRED API key (`DGS10`, `CPIAUCSL`, `DFF`) |
| `BPS_API_KEY` | *(empty)* | Optional Badan Pusat Statistik WebAPI v1 key |
| `BI_JISDOR_ENDPOINT` | *(empty)* | Optional Bank Indonesia JISDOR JSON feed URL |
| `ALPACA_API_KEY` | *(empty)* | Optional Alpaca Paper Trading API key |
| `ALPACA_SECRET_KEY` | *(empty)* | Optional Alpaca Paper Trading secret key |
| `ALPACA_BASE_URL` | `https://paper-api.alpaca.markets` | Enforced paper-only endpoint |
| `INDODAX_API_KEY` | *(empty)* | Optional Indodax V2 key (**read+trade only; never enable withdraw**) |
| `INDODAX_SECRET_KEY` | *(empty)* | Optional Indodax V2 HMAC-SHA512 secret |
| `GOOGLE_CLOUD_PROJECT` | *(empty)* | Optional GCP project ID when `STORAGE_MODE=FIRESTORE` |
| `VITE_API_BASE_URL` | *(empty)* | Frontend API origin (empty uses Vite `/api` dev proxy to `127.0.0.1:8000`) |

---

## 6. Getting Started

### A. Backend Setup & FastAPI Server

**Windows (PowerShell):**
```powershell
# 1. Create virtual environment (if not already present) and install dependencies
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r backend\requirements.txt

# 2. Copy safe offline environment defaults
Copy-Item .env.example .env -Force

# 3. Run the automated test suite (24 unit, v2.0 upgrade, concurrency & API tests)
.\.venv\Scripts\python.exe -m pytest -v

# 4. Start the FastAPI REST + SSE server on port 8000
Set-Location backend
..\.venv\Scripts\python.exe -m uvicorn app.api:app --host 127.0.0.1 --port 8000 --reload
```

**macOS / Linux:**
```bash
python3 -m venv .venv
./.venv/bin/pip install -r backend/requirements.txt
cp .env.example .env
./.venv/bin/pytest -v
cd backend && ../.venv/bin/uvicorn app.api:app --host 127.0.0.1 --port 8000 --reload
```

### B. Frontend Dashboard Setup

Open a second terminal at the repository root:
```powershell
Set-Location frontend
npm install
npm run dev
```
Open **http://localhost:5173** in your browser.

### C. Optional Headless CLI Runner
```powershell
.\.venv\Scripts\python.exe backend\main.py --offline --mode rule --scenario preset_1_roastery_hedge
```

---

## 7. Usage Example (3 Competition Demo Scenarios)

1. **Preset 1 — Import-Heavy Coffee Roastery (`PROACTIVE HEDGE`):**
   - Click **Preset 1** in the top bar. Kopi Nusantara Roastery holds `Rp 210.000.000` cash (`Rp 85.000.000` above its `Rp 125.000.000` Runway Firewall) with `68%` USD-linked green-bean COGS while USD/IDR jumps `+3.45%` to `Rp 16.850`.
   - Watch the right-hand **Agent Glass Box** stream all 6 tool calls (`assess_umkm_solvency` -> `stage_hitl_approval`), cascading overweight `QQQ -> BTC` sells into `SGOV`, `UUP`, and `GLD` buys while leaving `Rp 125.000.000` Bucket 1 untouched.
2. **Testing the Live Pre-Commit Slippage Guardrail (`ABORTED_DRIFT`):**
   - With a `PENDING_APPROVAL` proposal staged, flip **"Simulate Price Drift (>1.0%)"** ON in the center column and click **Approve & Commit Orders**.
   - The pre-commit guardrail detects `+2.50% > 1.00%` drift, aborts execution (`ABORTED_DRIFT`), places **zero** orders, and logs the abort in both the Glass-Box trace and Audit Trail.
   - Flip Drift OFF, re-run the agent, click **Approve**, and then click **Test Idempotent Replay** to verify duplicate clicks return the exact existing `mock_ord_...` receipts.
3. **Preset 2 — Urgent Rp20M+ Equipment Failure (`RUNWAY BREACH`):**
   - Click **Preset 2**. Emergency boiler repair dropped operational cash to `Rp 78.000.000` (`Rp 26.000.000` below the `Rp 104.000.000` Runway Firewall).
   - The circuit breaker blocks all `BUY` orders globally and stages an `EMERGENCY_RECALL` liquidating `0%`-friction `RDPU` first, followed by lowest-tax holdings, restoring Bucket 1 to `Rp 104.000.000` (`HEALTHY`) upon approval.
4. **Preset 3 — Calm Market Week (`NO-CHURN HOLD`):**
   - Click **Preset 3**. Minor `< 1.5%` sleeve drift fails the `2%-band / 2.5x round-trip friction` EV gate, staging a zero-turnover `HOLD_NO_ACTION` recommendation.
5. **Custom UMKM CSV Upload:**
   - Click **Upload CSV** in the left column and select any file under `fixtures/` (e.g., `fixtures/umkm_roastery_import_heavy.csv`).

---

## 8. Demo Credentials / Zero-Login Mode

- **Zero Login Required:** Judges and testers land directly in the full 3-column Treasury Copilot workspace—no account signup, OAuth flow, or API key entry is required.
- **Synthetic Data Only:** All UMKM profiles, cash balances, and trade histories under `fixtures/` are 100% synthetic competition fixtures.

---

## 9. License & Acknowledgments

- **License:** MIT License.
- **Originality & Heritage Transparency:** Evolved from our local CLI prototype (`Profit Booster v1.0`). See `docs/HERITAGE_MAP.md` for a complete line-by-line matrix of inherited math vs. newly built Tech League 2026 architecture, and `docs/INTEGRATION_CHECKLIST.md` for wiring live production APIs.
- **Regulatory & Data References:** Indonesian Ministry of Finance **PMK No. 50 Tahun 2025** (crypto PPN/PPh reform), Federal Reserve FRED & FOMC Calendars, CFTC Commitment of Traders, Badan Pusat Statistik (BPS WebAPI), and Bank Indonesia JISDOR.
- **Disclaimer:** Non-custodial decision-support software created for Tech League 2026. Not licensed financial, tax, or investment brokerage advice.
