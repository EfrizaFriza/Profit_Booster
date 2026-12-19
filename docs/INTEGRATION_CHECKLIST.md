# Live Service Plug-In & Deployment Integration Checklist

This system ships **offline-first (`OFFLINE_MODE=true`, `EXECUTION_MODE=MOCK`, `STORAGE_MODE=JSON`)** so every UI screen, SSE trace, and HITL guardrail runs locally with zero credentials.

Follow the steps below whenever you are ready to connect real external services or deploy to Google Cloud Run and Cloudflare Pages.

---

## Pre-Launch Regulatory & Fee Verification Audit

Before enabling live or paper trading, review the inline `# VERIFY_LIVE_FEE` and `# VERIFY_FED_PRESS_RELEASE` markers in `backend/app/config.py`:
- [ ] **PMK No. 50 Tahun 2025 Crypto Tax Rates:** Confirmed baseline `0.00%` PPN on crypto buys and `0.21%` PPh Pasal 22 Final on domestic CFX-registered exchange sells (`PMK_50_2025_CRYPTO_PPN_BUY_PCT`, `PMK_50_2025_CRYPTO_PPH_SELL_PCT`). If trading on an unregistered offshore exchange, note PMK 50/2025 sets a higher PPh rate (`1.0%`)—adjust `PMK_50_2025_CRYPTO_PPH_SELL_PCT` accordingly.
- [ ] **Platform & Clearing Fees (`# VERIFY_LIVE_FEE`):** Verify current Pluang US Equity commission (`0.30%` + `11%` VAT = `0.333%`), JFX/KBI PALN clearing fees, CFX crypto fee tiers, Indodax spot taker fee (`0.20%` placeholder), and SEC/FINRA TAF sell-side US equity regulatory fee.
- [ ] **2027 FOMC Schedule (`# VERIFY_FED_PRESS_RELEASE`):** Cross-check `FOMC_SCHEDULE` against https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm (especially confirming `2027-10-27` `rate_decision=False` and `2027-11-17` final 2027 vote).

---

## 1. Google Gemini API & Antigravity SDK (`AGENT_MODE=AUTO`)

1. Generate an API key in Google AI Studio (https://aistudio.google.com/).
2. Update `.env`:
   ```env
   OFFLINE_MODE=false
   AGENT_MODE=AUTO
   GEMINI_API_KEY=your_real_gemini_api_key
   PROFIT_BOOSTER_MODEL=
   ```
3. **Verify:**
   - Call `GET http://127.0.0.1:8000/api/health` -> confirm `"active_agent_engine": "ANTIGRAVITY_LLM"` and `"offline_mode": false`.
   - Trigger `POST /api/agent/run` -> confirm `AgentTraceEvent` stream records live `THOUGHT` chunks alongside the 6 in-process deterministic Python tool calls.

---

## 2. US Macro Data Feeds (FRED, CFTC COT, Fed RSS, CME FedWatch)

1. Request a free FRED API key at https://fred.stlouisfed.org/docs/api/api_key.html.
2. Update `.env`:
   ```env
   OFFLINE_MODE=false
   FRED_API_KEY=your_32_char_fred_api_key
   ```
   *(CFTC COT, Federal Reserve RSS, and Yahoo Finance `ZQ=F` / ETF quotes require no API key when `OFFLINE_MODE=false`.)*
3. **Verify:**
   - Call `GET http://127.0.0.1:8000/api/macro` -> confirm `treasury_10y`, `cpi`, `fed_funds`, `cot`, `fed_press`, and `fedwatch` report `"available": true, "stale": false`.

---

## 3. Indonesian Macro Feeds (BPS WebAPI v1 & Bank Indonesia JISDOR)

1. Register a developer account at https://webapi.bps.go.id/developer/ to obtain a `BPS_API_KEY`.
   - *Note on BPS WebAPI v1:* Multi-period queries are paginated per `th` (year code) and domain (`0000` for national IHK). Customize variable/period IDs in `backend/app/adapters/macro_sources.py` (`BPSInflationAdapter`) for your target statistical table ID.
2. Optionally supply a JSON microservice/proxy URL for Bank Indonesia BI-Rate & JISDOR (`BI_JISDOR_ENDPOINT`) returning `{"bi_rate_pct": 6.25, "jisdor_usd_idr": 16850.0, "usd_idr_chg_30d_pct": 1.2, "as_of": "YYYY-MM-DD"}`.
3. Update `.env`:
   ```env
   OFFLINE_MODE=false
   BPS_API_KEY=your_bps_webapi_key
   BI_JISDOR_ENDPOINT=https://your-bi-proxy.example.com/jisdor
   ```
4. **Verify:**
   - Call `GET http://127.0.0.1:8000/api/macro` -> confirm `bps_cpi_id` and `bi_jisdor` show `"stale": false` (or verify graceful fallback to `"stale": true` cached snapshot if endpoint is omitted).

---

## 4. Alpaca Paper Trading (`EXECUTION_MODE=ALPACA_PAPER`)

1. Open a free Alpaca Paper Trading account at https://app.alpaca.markets/paper/dashboard/overview and generate Paper API keys.
2. Update `.env`:
   ```env
   OFFLINE_MODE=false
   EXECUTION_MODE=ALPACA_PAPER
   BROKER_FEE_PROFILE=ALPACA_PAPER
   ALPACA_API_KEY=PKxxxxxxxxxxxxxxxx
   ALPACA_SECRET_KEY=xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx
   ALPACA_BASE_URL=https://paper-api.alpaca.markets
   ```
   *(Safety Guard: `AlpacaPaperAdapter` refuses any `ALPACA_BASE_URL` that does not point to `paper-api.alpaca.markets`.)*
3. **Verify:**
   - Stage a proposal in the UI and click **Approve & Commit Orders**. Confirm receipts return real Alpaca Paper UUID `order_id`s for `SGOV`, `SHY`, `UUP`, `GLD`, `QQQ`, `BTC/USD`, or `ETH/USD`.

---

## 5. Indodax Trade API V2 (`EXECUTION_MODE=INDODAX_LIVE`)

1. In your Indodax account security settings, create a Trade API V2 key with **`info` (read) and `trade` permissions ONLY**.
   - **CRITICAL NON-CUSTODIAL RULE:** **NEVER** enable `withdraw` permission on the API key. `IndodaxAdapter` permanently omits and raises `PermissionError` on any withdrawal method (`withdrawCoin`, `withdrawIdr`).
2. Update `.env`:
   ```env
   OFFLINE_MODE=false
   EXECUTION_MODE=INDODAX_LIVE
   BROKER_FEE_PROFILE=INDODAX
   INDODAX_API_KEY=your_trade_only_indodax_key
   INDODAX_SECRET_KEY=your_indodax_hmac_sha512_secret
   ```
3. **Verify:**
   - Run `pytest backend/tests/test_phase3_adapters_agent_api.py -k indodax -v` to confirm HMAC-SHA512 signing and withdrawal refusal before testing small `USDT/IDR` or `BTC/IDR` orders.

---

## 6. Firebase / Google Cloud Firestore (`STORAGE_MODE=FIRESTORE`)

1. Enable **Firestore in Native Mode** inside your Google Cloud / Firebase project.
2. Install the Firestore client inside `.venv` (and add to `backend/requirements.txt` for Cloud Run):
   ```powershell
   .\.venv\Scripts\python.exe -m pip install google-cloud-firestore
   ```
3. Authenticate locally via `gcloud auth application-default login` (or attach a service account role `roles/datastore.user` on Cloud Run) and update `.env`:
   ```env
   STORAGE_MODE=FIRESTORE
   GOOGLE_CLOUD_PROJECT=your-gcp-project-id
   FIRESTORE_COLLECTION_PREFIX=treasury_copilot
   ```
4. **Verify:**
   - Restart FastAPI, stage a proposal, and approve it. Confirm documents appear in `treasury_copilot_profiles`, `treasury_copilot_portfolios`, `treasury_copilot_proposals`, `treasury_copilot_traces`, and `treasury_copilot_audit_log`.

---

## 7. Google Cloud Run Deployment (Backend)

> **Important Container Note:** `backend/Dockerfile` uses `python:3.13-slim` (Debian/glibc) rather than Alpine/musl because `google-antigravity` bundles a glibc-linked `localharness` Go binary.

Build and deploy from the **repository root** (so both `backend/` and `fixtures/` are included in the Docker build context):
```bash
gcloud builds submit --tag gcr.io/$GOOGLE_CLOUD_PROJECT/umkm-treasury-api -f backend/Dockerfile .

gcloud run deploy umkm-treasury-api \
  --image gcr.io/$GOOGLE_CLOUD_PROJECT/umkm-treasury-api \
  --region asia-southeast2 \
  --platform managed \
  --allow-unauthenticated \
  --set-env-vars="APP_ENV=production,OFFLINE_MODE=false,STORAGE_MODE=FIRESTORE,EXECUTION_MODE=ALPACA_PAPER,AGENT_MODE=AUTO,GOOGLE_CLOUD_PROJECT=$GOOGLE_CLOUD_PROJECT,CORS_ORIGINS=https://your-project.pages.dev"
```
*(Store `GEMINI_API_KEY`, `FRED_API_KEY`, and `ALPACA_SECRET_KEY` in Google Secret Manager and mount via `--set-secrets`.)*

---

## 8. Cloudflare Pages Deployment (Frontend)

1. In Cloudflare Pages, connect your GitHub repository with these build settings:
   - **Root directory:** `frontend`
   - **Build command:** `npm run build`
   - **Build output directory:** `dist`
2. Add environment variable in Cloudflare Pages:
   - `VITE_API_BASE_URL` = `https://umkm-treasury-api-xxxxx-et.a.run.app` (your Cloud Run service URL, no trailing slash).
3. `frontend/public/_redirects` (`/* /index.html 200`) is already included for SPA routing.


---

# Binance Spot Testnet + Hybrid Execution (v2.1)

Alpaca does not onboard Indonesian residents, so `AlpacaPaperAdapter` stays dormant (global/B2B roadmap).
Primary live demo adapter: **`EXECUTION_MODE=HYBRID_BINANCE_TESTNET`**. Default remains `MOCK` + `OFFLINE_MODE=true`.

## 1. Get testnet keys (free, sandbox funds only)
1. Log in at https://testnet.binance.vision → **Generate HMAC-SHA-256 Key**.
2. Put them in `.env` (never commit):
   ```
   BINANCE_TESTNET_API_KEY=...
   BINANCE_TESTNET_API_SECRET=...
   BINANCE_TESTNET_BASE_URL=https://testnet.binance.vision
   BINANCE_SYMBOL_MAP={"BTC": "BTCUSDT", "ETH": "ETHUSDT"}
   ```

## 2. Verify keys (5 seconds)
```powershell
.\.venv\Scripts\python.exe backend\scripts\test_binance_live.py
```
Expect: server time, balances, `BTCUSDT` quote, a ~\$15 MARKET BUY and an OCO (`NATIVE_OCO / ARMED`, or a clear `FALLBACK_SYNTHETIC` reason).

## 3. Enable hybrid mode
```
OFFLINE_MODE=false
EXECUTION_MODE=HYBRID_BINANCE_TESTNET
```
Restart the backend; check `GET /api/health` (`broker_label`, `binance_testnet_configured`) and `GET /api/broker/status` (routing + connectivity). With missing keys or `OFFLINE_MODE=true` it degrades cleanly: crypto legs run on the mock simulator (venue `MOCK_SIMULATOR_FALLBACK`, label `(DEGRADED: MOCK CRYPTO)`).

## 4. UI checks
- Top bar: `BROKER: HYBRID: BINANCE TESTNET + LIVE ETF PAPER`.
- After **Approve**: BTC/ETH receipts show a cyan `BINANCE SPOT TESTNET • LIVE API` pill with Order ID, Client ID, OCO List ID; ETFs show an indigo `LIVE-QUOTED ETF PAPER` pill.
- "Simulate Price Drift" still aborts commits at >1.0%.

## Known limits
- Testnet liquidity is thin; the 15 bps pullback LIMIT entry usually rests `NEW` → bracket shows `PENDING_ENTRY_FILL` (synthetic guardrail).
- Testnet balances are independent of the mock portfolio; an `EMERGENCY_RECALL` SELL of BTC needs testnet BTC or Binance rejects it.
- Local portfolio accounting still applies instruction fills after approval (resting orders are not reconciled yet).
- Adapter refuses any base URL other than `https://testnet.binance.vision`; no withdraw endpoints exist.
