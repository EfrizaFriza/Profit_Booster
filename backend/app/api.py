"""
FastAPI REST + Server-Sent Events (SSE) Backend for the UMKM Treasury Copilot.
"""
from __future__ import annotations

import asyncio
import json
import os
import threading
import uuid
from pathlib import Path
from typing import Any, Optional

from dotenv import load_dotenv
from fastapi import Depends, FastAPI, File, HTTPException, Query, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import Response, StreamingResponse
from pydantic import BaseModel, Field

load_dotenv()

from app.adapters.brokers import (
    BinanceTestnetAdapter,
    BrokerAdapter,
    MockBrokerAdapter,
    binance_degraded_reason,
    broker_label_for_mode,
    build_broker_adapter,
)
from app.adapters.storage import StorageAdapter, build_storage_adapter
from app.analyst_agent import AntigravityAnalyst, TraceEmitter, TreasuryAgentOrchestrator
from app.auth import AuthenticatedUser, get_current_user, is_firebase_auth_required
from app.config import (
    ASSET_REGISTRY,
    MACRO_CACHE_PATH,
    MAX_SLIPPAGE_PCT,
    PRICE_CACHE_PATH,
    RUNTIME_DATA_DIR,
    TRANSLATION_TABLE,
    ExecutionMode,
    binance_testnet_configured,
    get_binance_symbol_map,
    get_runtime_settings,
)
from app.csv_mapper import analyze_uploaded_csv, generate_csv_template
from app.data_ingestion import MacroDataIngestor, evaluate_macro_catalysts_from_snapshot
from app.guardrails import is_proposal_expired, verify_pre_commit_guardrails
from app.models import (
    AgentTraceEventType,
    AuditLogEntry,
    BrokerOrderReceipt,
    ExecutionProposal,
    ProposalStatus,
    UMKMProfile,
    utc_now_iso,
)
from app.portfolio_manager import PortfolioManager, YFinancePriceProvider
from app.scenarios import apply_scenario_to_runtime, list_scenarios
from app.solvency import assess_solvency


class AgentRunRequest(BaseModel):
    goal: str = Field(
        default="Protect my UMKM's operational IDR payroll runway and hedge excess cash surplus against USD/IDR depreciation and inflation."
    )
    mode: Optional[str] = None
    cap_override_pct: Optional[float] = Field(default=None, ge=0.0, le=100.0)
    recheck_days: Optional[int] = Field(default=None, ge=1, le=60)


class ProposalDecisionRequest(BaseModel):
    reason: str = Field(default="Reviewed by UMKM treasury operator")


class ModifyCapRequest(BaseModel):
    max_deployed_cap_pct: float = Field(ge=0.0, le=100.0)
    reason: str = Field(default="Operator lowered maximum deployed treasury cap")


class DriftToggleRequest(BaseModel):
    enabled: bool
    drift_pct: float = Field(default=0.025, ge=0.0, le=0.50)

class HoldingInputItem(BaseModel):
    ticker: str
    asset_class: str = "US_EQUITY"
    input_mode: str = Field(default="VALUE", description="VALUE or UNITS")
    value_amount: Optional[float] = Field(default=None, ge=0.0)
    value_currency: str = Field(default="IDR")  # "IDR" | "USD"
    units: Optional[float] = Field(default=None, ge=0.0)
    avg_cost_usd: Optional[float] = Field(default=None, ge=0.0)


class PortfolioUpdateRequest(BaseModel):
    cash_usd: float = Field(default=0.0, ge=0.0)
    cash_idr: float = Field(default=0.0, ge=0.0)
    holdings: list[HoldingInputItem] = Field(default_factory=list)


class AppContext:
    """Dependency container holding active storage, per-user mock brokers, and cache paths."""

    def __init__(
        self,
        data_dir: Path = RUNTIME_DATA_DIR,
        price_cache_path: Path = PRICE_CACHE_PATH,
        macro_cache_path: Path = MACRO_CACHE_PATH,
    ):
        self.data_dir = Path(data_dir)
        self.price_cache_path = Path(price_cache_path)
        self.macro_cache_path = Path(macro_cache_path)
        self.storage: StorageAdapter = build_storage_adapter(base_dir=self.data_dir)
        self.mock_broker = MockBrokerAdapter(
            storage=self.storage,
            price_cache_path=self.price_cache_path,
            fee_profile=get_runtime_settings().broker_fee_profile,
        )
        self._lock = threading.Lock()
        self._user_brokers: dict[str, MockBrokerAdapter] = {"default": self.mock_broker}

    def storage_for(self, user_id: str = "default") -> StorageAdapter:
        if user_id == "default":
            return self.storage
        return self.storage.for_user(user_id)

    def mock_broker_for(self, user_id: str = "default") -> MockBrokerAdapter:
        if user_id == "default":
            return self.mock_broker
        with self._lock:
            mb = self._user_brokers.get(user_id)
            if mb is None:
                mb = MockBrokerAdapter(
                    storage=self.storage_for(user_id),
                    price_cache_path=self.price_cache_path,
                    fee_profile=get_runtime_settings().broker_fee_profile,
                )
                self._user_brokers[user_id] = mb
            return mb

    def active_broker(self, user_id: str = "default") -> BrokerAdapter:
        mb = self.mock_broker_for(user_id)
        mb.fee_profile = get_runtime_settings().broker_fee_profile
        return build_broker_adapter(storage=self.storage_for(user_id), mock_singleton=mb)

    def build_pm(self, user_id: str = "default") -> PortfolioManager:
        cfg = get_runtime_settings()
        return PortfolioManager(
            price_provider=YFinancePriceProvider(
                cache_path=self.price_cache_path,
                offline=cfg.offline_mode,
            ),
            offline=cfg.offline_mode,
            storage=self.storage_for(user_id),
        )


def create_app(ctx: Optional[AppContext] = None) -> FastAPI:
    context = ctx or AppContext()
    app = FastAPI(
        title="UMKM Solvency-First Autonomous Treasury Copilot API",
        version="2.1.0",
        description="Tech League 2026 — 3-Bucket Solvency Firewall, Tool-Calling Agent, Multi-User Auth & HITL Guardrails",
    )
    app.state.ctx = context

    cors_raw = os.getenv("CORS_ORIGINS", "http://localhost:5173,http://127.0.0.1:5173,*")
    origins = [o.strip() for o in cors_raw.split(",") if o.strip()]
    app.add_middleware(
        CORSMiddleware,
        allow_origins=origins or ["*"],
        allow_credentials=False if "*" in origins else True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    def _ctx() -> AppContext:
        return app.state.ctx

    # ----------------------------- Auth & Health --------------------------- #
    @app.get("/api/auth/me")
    def get_auth_me(user: AuthenticatedUser = Depends(get_current_user)) -> dict[str, Any]:
        return {
            "uid": user.uid,
            "is_anonymous": user.is_anonymous,
            "email": user.email,
            "auth_mode": user.auth_mode,
            "firebase_auth_required": is_firebase_auth_required(),
        }

    @app.get("/api/health")
    def get_health(user: AuthenticatedUser = Depends(get_current_user)) -> dict[str, Any]:
        cfg = get_runtime_settings()
        probe = AntigravityAnalyst(offline=cfg.offline_mode)
        llm_ready, llm_note = probe.is_configured()
        active_engine = (
            "MOCK_AGENT"
            if cfg.agent_mode.value == "MOCK"
            else ("GEMINI_INTERACTIONS" if (cfg.agent_mode.value == "AUTO" and llm_ready) else "RULE_FALLBACK")
        )
        return {
            "status": "ok",
            "app_env": cfg.app_env,
            "execution_mode": cfg.execution_mode.value,
            "broker_label": broker_label_for_mode(cfg.execution_mode, binance_degraded_reason()),
            "binance_testnet_configured": binance_testnet_configured(),
            "storage_mode": cfg.storage_mode.value,
            "agent_mode": cfg.agent_mode.value,
            "offline_mode": cfg.offline_mode,
            "broker_fee_profile": cfg.broker_fee_profile.value,
            "active_agent_engine": active_engine,
            "configured_agent_engine": active_engine,
            "llm_status_note": llm_note,
            "simulated_drift": _ctx().mock_broker_for(user.uid).get_drift_state(),
            "max_slippage_pct": MAX_SLIPPAGE_PCT,
            "firebase_auth_required": is_firebase_auth_required(),
        }

    @app.get("/api/broker/status")
    def get_broker_status() -> dict[str, Any]:
        cfg = get_runtime_settings()
        reason = binance_degraded_reason()
        symbol_map = get_binance_symbol_map()
        hybrid = cfg.execution_mode is ExecutionMode.HYBRID_BINANCE_TESTNET
        direct = cfg.execution_mode is ExecutionMode.BINANCE_TESTNET
        routing: dict[str, str] = {}
        for sym in symbol_map:
            routing[sym] = (
                "Binance Spot Testnet" if (hybrid or direct) and not reason else "Mock Simulator"
            )
        if hybrid:
            for sym in ("SGOV", "STIP", "GLD", "UUP", "FXY", "FXF", "IGOV", "QQQ", "RDPU"):
                routing[sym] = "Live-Quoted Paper Engine"
        connectivity: dict[str, Any] = {"tested": False}
        if (hybrid or direct) and reason is None:
            try:
                connectivity = {"tested": True, "ok": True, **BinanceTestnetAdapter().ping()}
            except Exception as exc:
                connectivity = {"tested": True, "ok": False, "error": str(exc)}
        return {
            "execution_mode": cfg.execution_mode.value,
            "broker_label": broker_label_for_mode(cfg.execution_mode, reason),
            "offline_mode": cfg.offline_mode,
            "binance_testnet_configured": binance_testnet_configured(),
            "degraded_reason": reason if (hybrid or direct) else None,
            "routing": routing,
            "connectivity": connectivity,
        }

    # ----------------------------- UMKM Profile & CSV ---------------------- #
    @app.get("/api/umkm/profile")
    def get_umkm_profile(user: AuthenticatedUser = Depends(get_current_user)) -> dict[str, Any]:
        c = _ctx()
        store = c.storage_for(user.uid)
        if not store.is_profile_initialized():
            return {"initialized": False, "profile": None, "solvency": None}
        prof = store.load_umkm_profile()
        pm = c.build_pm(user.uid)
        val = pm.valuate()
        sol = assess_solvency(prof, pm.portfolio, val)
        return {
            "initialized": True,
            "profile": prof.model_dump(mode="json"),
            "solvency": sol.model_dump(mode="json"),
        }

    @app.put("/api/umkm/profile")
    def update_umkm_profile(
        profile: UMKMProfile,
        user: AuthenticatedUser = Depends(get_current_user),
    ) -> dict[str, Any]:
        c = _ctx()
        store = c.storage_for(user.uid)
        updated = profile.model_copy(update={"updated_at": utc_now_iso()})
        store.save_umkm_profile(updated)
        store.append_audit_log(
            AuditLogEntry(
                audit_id=f"aud_{uuid.uuid4().hex[:10]}",
                actor="HUMAN_OPERATOR",
                action="UMKM_PROFILE_UPDATED",
                status="SAVED",
                summary=(
                    f"Updated UMKM profile '{updated.business_name}': Liquid Cash Rp {updated.liquid_cash_idr:,.0f}, "
                    f"Monthly OPEX Rp {updated.monthly_opex_idr:,.0f}, Imported COGS {updated.imported_cogs_pct:.1f}%, "
                    f"Recheck {updated.recheck_days}d."
                ),
            )
        )
        pm = c.build_pm(user.uid)
        val = pm.valuate()
        sol = assess_solvency(updated, pm.portfolio, val)
        return {"profile": updated.model_dump(mode="json"), "solvency": sol.model_dump(mode="json")}

    @app.get("/api/umkm/csv-template")
    def download_umkm_csv_template(mode: str = Query(default="simple")) -> Response:
        clean_mode = "advanced" if mode.strip().lower() in ("advanced", "advanced_cfo", "cfo") else "simple"
        csv_text = generate_csv_template(clean_mode)
        filename = (
            "umkm_treasury_template_advanced.csv"
            if clean_mode == "advanced"
            else "umkm_treasury_template.csv"
        )
        return Response(
            content=csv_text,
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )

    @app.post("/api/umkm/upload-csv")
    async def upload_umkm_csv(
        request: Request,
        file: Optional[UploadFile] = File(default=None),
        user: AuthenticatedUser = Depends(get_current_user),
    ) -> dict[str, Any]:
        c = _ctx()
        store = c.storage_for(user.uid)
        try:
            if file is not None:
                raw_bytes = await file.read()
                analysis = analyze_uploaded_csv(raw_bytes)
            else:
                body = await request.body()
                analysis = analyze_uploaded_csv(body)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        out = analysis.model_dump(mode="json")
        if analysis.status == "READY_TO_APPLY":
            parsed = analysis.extracted_profile
            store.save_umkm_profile(parsed)
            store.append_audit_log(
                AuditLogEntry(
                    audit_id=f"aud_{uuid.uuid4().hex[:10]}",
                    actor="HUMAN_OPERATOR",
                    action="UMKM_CSV_UPLOADED",
                    status="SAVED",
                    summary=f"Imported canonical UMKM profile '{parsed.business_name}' via STRICT CSV fast-path.",
                )
            )
            pm = c.build_pm(user.uid)
            val = pm.valuate()
            sol = assess_solvency(parsed, pm.portfolio, val)
            out["profile"] = parsed.model_dump(mode="json")
            out["solvency"] = sol.model_dump(mode="json")
            return out
        return out

    @app.post("/api/umkm/confirm-csv")
    def confirm_umkm_csv(
        payload: dict[str, Any],
        user: AuthenticatedUser = Depends(get_current_user),
    ) -> dict[str, Any]:
        c = _ctx()
        store = c.storage_for(user.uid)
        raw_prof = payload.get("profile") if isinstance(payload.get("profile"), dict) else payload
        parser_used = str(payload.get("parser_used", "HEURISTIC_MAPPER"))
        detected_format = str(payload.get("detected_format", "MESSY_CSV"))
        try:
            confirmed = UMKMProfile.model_validate({**raw_prof, "updated_at": utc_now_iso()})
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        store.save_umkm_profile(confirmed)
        store.append_audit_log(
            AuditLogEntry(
                audit_id=f"aud_{uuid.uuid4().hex[:10]}",
                actor="HUMAN_OPERATOR",
                action="UMKM_CSV_IMPORTED",
                status="CONFIRMED",
                summary=(
                    f"Confirmed & imported mapped CSV ({detected_format} via {parser_used}) for "
                    f"'{confirmed.business_name}' (Liquid Cash Rp {confirmed.liquid_cash_idr:,.0f})."
                ),
                metadata={"parser_used": parser_used, "detected_format": detected_format},
            )
        )
        pm = c.build_pm(user.uid)
        val = pm.valuate()
        sol = assess_solvency(confirmed, pm.portfolio, val)
        return {
            "status": "APPLIED",
            "profile": confirmed.model_dump(mode="json"),
            "solvency": sol.model_dump(mode="json"),
        }

    # ----------------------------- Demo Scenarios -------------------------- #
    @app.get("/api/scenarios")
    def get_scenarios() -> dict[str, Any]:
        return {"scenarios": [s.model_dump(mode="json") for s in list_scenarios()]}

    @app.post("/api/scenarios/{scenario_id}/load")
    def load_scenario(
        scenario_id: str,
        user: AuthenticatedUser = Depends(get_current_user),
    ) -> dict[str, Any]:
        c = _ctx()
        store = c.storage_for(user.uid)
        try:
            prof, port = apply_scenario_to_runtime(
                scenario_id,
                storage=store,
                price_cache_path=c.price_cache_path,
                macro_cache_path=c.macro_cache_path,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

        if hasattr(store, "supersede_pending_proposals"):
            store.supersede_pending_proposals(f"Superseded by scenario load '{scenario_id}'")
        c.mock_broker_for(user.uid).set_simulated_drift(False)

        store.append_audit_log(
            AuditLogEntry(
                audit_id=f"aud_{uuid.uuid4().hex[:10]}",
                actor="SCENARIO_INJECTOR",
                action="SCENARIO_LOADED",
                status="READY",
                summary=f"Loaded synthetic scenario '{scenario_id}' ({prof.business_name}).",
                metadata={"scenario_id": scenario_id},
            )
        )
        pm = c.build_pm(user.uid)
        val = pm.valuate()
        sol = assess_solvency(prof, port, val)
        return {
            "scenario_id": scenario_id,
            "profile": prof.model_dump(mode="json"),
            "portfolio": port.model_dump(mode="json"),
            "valuation": val.model_dump(mode="json"),
            "solvency": sol.model_dump(mode="json"),
        }

    # ----------------------------- Portfolio & Macro ----------------------- #
    @app.get("/api/portfolio")
    def get_portfolio(user: AuthenticatedUser = Depends(get_current_user)) -> dict[str, Any]:
        c = _ctx()
        store = c.storage_for(user.uid)
        pm = c.build_pm(user.uid)
        tickers = set(pm.portfolio.holdings.keys()) | set(ASSET_REGISTRY.keys())
        for m in TRANSLATION_TABLE.values():
            tickers.add(m["primary"])
        quotes, fx = pm.fetch_prices(tickers)
        val = pm.valuate(prices=quotes, fx=fx)
        if not store.is_profile_initialized():
            return {
                "initialized": False,
                "portfolio": pm.portfolio.model_dump(mode="json"),
                "valuation": val.model_dump(mode="json"),
                "solvency": None,
            }
        prof = store.load_umkm_profile()
        sol = assess_solvency(prof, pm.portfolio, val)
        return {
            "initialized": True,
            "portfolio": pm.portfolio.model_dump(mode="json"),
            "valuation": val.model_dump(mode="json"),
            "solvency": sol.model_dump(mode="json"),
        }

    @app.get("/api/catalog/pluang")
    def get_pluang_catalog(
        q: str = Query(default=""),
        asset_class: Optional[str] = Query(default=None),
    ) -> dict[str, Any]:
        from app.pluang_catalog import search_pluang_catalog

        assets = search_pluang_catalog(query=q, asset_class=asset_class)
        return {"assets": [a.model_dump(mode="json") for a in assets]}

    @app.get("/api/catalog/quote")
    def get_catalog_quote(
        ticker: str = Query(...),
        asset_class: str = Query(default="US_EQUITY"),
        user: AuthenticatedUser = Depends(get_current_user),
    ) -> dict[str, Any]:
        from app.pluang_catalog import get_catalog_asset, resolve_yf_symbol, validate_spot_ticker_and_class

        try:
            sym, ac = validate_spot_ticker_and_class(ticker, asset_class)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        c = _ctx()
        pm = c.build_pm(user.uid)
        yf_sym = resolve_yf_symbol(sym, ac)
        raw_quotes = pm.price_provider([yf_sym, "IDR=X"])
        fx_q = raw_quotes.get("IDR=X")
        fx = fx_q[0] if (fx_q and fx_q[0] > 0) else 18400.0

        price_usd: Optional[float] = None
        source = "unavailable"
        q = raw_quotes.get(yf_sym)
        if q is not None:
            raw_px, source = q
            if ac == "IDX_EQUITY" or yf_sym.endswith(".JK"):
                price_usd = round(raw_px / fx, 6)
            elif ac == "DIGITAL_GOLD" or yf_sym == "GC=F":
                from app.pluang_catalog import TROY_OZ_TO_GRAMS

                price_usd = round(raw_px / TROY_OZ_TO_GRAMS, 4)
            else:
                price_usd = round(float(raw_px), 6)
        else:
            cat = get_catalog_asset(sym)
            if cat and cat.fallback_price_usd:
                price_usd = float(cat.fallback_price_usd)
                source = "catalog_fallback"

        return {
            "ticker": sym,
            "asset_class": ac,
            "price_usd": price_usd,
            "price_idr": round(price_usd * fx, 2) if price_usd is not None else None,
            "usdidr": fx,
            "source": source,
        }

    @app.put("/api/portfolio")
    def update_portfolio(
        req: PortfolioUpdateRequest,
        user: AuthenticatedUser = Depends(get_current_user),
    ) -> dict[str, Any]:
        from app.config import AssetClass, DEFAULT_FALLBACK_USDIDR
        from app.models import Holding, Portfolio
        from app.pluang_catalog import (
            TROY_OZ_TO_GRAMS,
            get_catalog_asset,
            resolve_yf_symbol,
            validate_spot_ticker_and_class,
        )

        c = _ctx()
        store = c.storage_for(user.uid)
        pm = c.build_pm(user.uid)
        existing = store.load_portfolio()

        # Validate & gather symbols to price for VALUE -> units derivation
        validated: list[tuple[str, str, HoldingInputItem]] = []
        yf_lookup: dict[str, tuple[str, str]] = {}
        for item in req.holdings:
            try:
                sym, ac = validate_spot_ticker_and_class(item.ticker, item.asset_class)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            validated.append((sym, ac, item))
            yf_lookup[sym] = (resolve_yf_symbol(sym, ac), ac)

        raw_quotes = pm.price_provider(list({v[0] for v in yf_lookup.values()}) + ["IDR=X"])
        fx_q = raw_quotes.get("IDR=X")
        fx = fx_q[0] if (fx_q and fx_q[0] > 0) else DEFAULT_FALLBACK_USDIDR

        new_holdings: dict[str, Holding] = {}
        for sym, ac, item in validated:
            yf_sym, _ = yf_lookup[sym]
            q = raw_quotes.get(yf_sym)
            live_px_usd: Optional[float] = None
            if q is not None:
                raw_px = float(q[0])
                if ac == "IDX_EQUITY" or yf_sym.endswith(".JK"):
                    live_px_usd = raw_px / fx
                elif ac == "DIGITAL_GOLD" or yf_sym == "GC=F":
                    live_px_usd = raw_px / TROY_OZ_TO_GRAMS
                else:
                    live_px_usd = raw_px
            if not live_px_usd or live_px_usd <= 0:
                cat = get_catalog_asset(sym)
                if cat and cat.fallback_price_usd:
                    live_px_usd = float(cat.fallback_price_usd)

            mode = (item.input_mode or "VALUE").strip().upper()
            if mode == "VALUE":
                val_amt = float(item.value_amount or 0.0)
                if val_amt <= 0:
                    continue
                val_usd = (val_amt / fx) if item.value_currency.strip().upper() == "IDR" else val_amt
                ref_px = (
                    float(item.avg_cost_usd)
                    if (item.avg_cost_usd and item.avg_cost_usd > 0)
                    else (live_px_usd or 1.0)
                )
                units = round(val_usd / ref_px, 8)
                avg_cost = round(ref_px, 6)
            else:
                units = float(item.units or 0.0)
                if units <= 0:
                    continue
                avg_cost = (
                    float(item.avg_cost_usd)
                    if (item.avg_cost_usd and item.avg_cost_usd > 0)
                    else (live_px_usd or 1.0)
                )

            new_holdings[sym] = Holding(
                units=units,
                avg_cost=avg_cost,
                asset_class=AssetClass(ac),
            )

        updated_port = Portfolio(
            cash_usd=round(req.cash_usd, 4),
            cash_idr=round(req.cash_idr, 2),
            holdings=new_holdings,
            trade_history=existing.trade_history,
        )
        store.save_portfolio(updated_port)
        store.append_audit_log(
            AuditLogEntry(
                audit_id=f"aud_{uuid.uuid4().hex[:10]}",
                actor="HUMAN_OPERATOR",
                action="PORTFOLIO_UPDATED",
                status="SAVED",
                summary=(
                    f"Updated Pluang cash (${updated_port.cash_usd:,.2f}) and "
                    f"{len(updated_port.holdings)} spot holding(s): {', '.join(sorted(updated_port.holdings)) or 'none'}."
                ),
            )
        )

        pm = c.build_pm(user.uid)
        tickers = set(pm.portfolio.holdings.keys()) | set(ASSET_REGISTRY.keys())
        quotes, fx_out = pm.fetch_prices(tickers)
        val = pm.valuate(prices=quotes, fx=fx_out)
        initialized = store.is_profile_initialized()
        sol = assess_solvency(store.load_umkm_profile(), pm.portfolio, val) if initialized else None
        return {
            "initialized": initialized,
            "portfolio": pm.portfolio.model_dump(mode="json"),
            "valuation": val.model_dump(mode="json"),
            "solvency": sol.model_dump(mode="json") if sol else None,
        }

    @app.post("/api/workspace/reset")
    def reset_workspace(user: AuthenticatedUser = Depends(get_current_user)) -> dict[str, Any]:
        c = _ctx()
        store = c.storage_for(user.uid)
        store.reset_workspace()
        c.mock_broker_for(user.uid).set_simulated_drift(False)
        return {"status": "RESET", "initialized": False}

    @app.get("/api/macro")
    def get_macro() -> dict[str, Any]:
        c = _ctx()
        cfg = get_runtime_settings()
        ingestor = MacroDataIngestor(offline=cfg.offline_mode, cache_path=c.macro_cache_path)
        snap = ingestor.fetch_all()
        cats = evaluate_macro_catalysts_from_snapshot(snap)
        return {
            "snapshot": snap.model_dump(mode="json"),
            "catalysts": [cat.model_dump(mode="json") for cat in cats],
        }

    # ----------------------------- Agent Execution & SSE ------------------- #
    @app.post("/api/agent/run")
    def run_agent(
        req: AgentRunRequest = AgentRunRequest(),
        user: AuthenticatedUser = Depends(get_current_user),
    ) -> dict[str, Any]:
        c = _ctx()
        store = c.storage_for(user.uid)
        if not store.is_profile_initialized():
            raise HTTPException(
                status_code=400,
                detail="Enter your UMKM balance sheet inputs (or load a Sample Business) before running the Treasury Agent.",
        )

        orchestrator = TreasuryAgentOrchestrator(
            storage=store,
            price_cache_path=c.price_cache_path,
            macro_cache_path=c.macro_cache_path,
        )
        result = orchestrator.run(
            user_goal=req.goal,
            mode_override=req.mode,
            cap_override_pct=req.cap_override_pct,
            recheck_days=req.recheck_days,
        )
        return {
            "run_id": result.run_id,
            "agent_engine": result.agent_engine,
            "fallback_reason": result.fallback_reason,
            "proposal": result.proposal.model_dump(mode="json"),
            "events": [e.model_dump(mode="json") for e in result.events],
        }

    @app.get("/api/agent/runs/latest")
    def get_latest_agent_run(user: AuthenticatedUser = Depends(get_current_user)) -> dict[str, Any]:
        store = _ctx().storage_for(user.uid)
        run_id = store.get_latest_run_id()
        if not run_id:
            return {"run_id": None, "events": []}
        events = store.get_trace_events(run_id)
        return {"run_id": run_id, "events": [e.model_dump(mode="json") for e in events]}

    @app.get("/api/agent/runs/{run_id}")
    def get_agent_run(
        run_id: str,
        user: AuthenticatedUser = Depends(get_current_user),
    ) -> dict[str, Any]:
        events = _ctx().storage_for(user.uid).get_trace_events(run_id)
        return {"run_id": run_id, "events": [e.model_dump(mode="json") for e in events]}

    @app.get("/api/agent/runs/{run_id}/stream")
    async def stream_agent_run(
        run_id: str,
        user: AuthenticatedUser = Depends(get_current_user),
    ) -> StreamingResponse:
        store = _ctx().storage_for(user.uid)

        async def _event_generator():
            sent_seqs: set[int] = set()
            for _ in range(15):
                events = store.get_trace_events(run_id)
                terminal_seen = False
                for ev in events:
                    if ev.seq not in sent_seqs:
                        sent_seqs.add(ev.seq)
                        payload = json.dumps(ev.model_dump(mode="json"), ensure_ascii=False)
                        yield f"event: trace\ndata: {payload}\n\n"
                    if ev.event_type in (
                        AgentTraceEventType.HITL_PAUSE,
                        AgentTraceEventType.EXECUTED,
                        AgentTraceEventType.ABORTED,
                        AgentTraceEventType.ERROR,
                    ):
                        terminal_seen = True
                if terminal_seen or events:
                    break
                await asyncio.sleep(0.1)
            done_payload = json.dumps({"run_id": run_id, "total_events": len(sent_seqs)})
            yield f"event: done\ndata: {done_payload}\n\n"

        return StreamingResponse(
            _event_generator(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            },
        )

    # ----------------------------- Proposals & HITL Actions ---------------- #
    def _refresh_expired_proposals(store: StorageAdapter) -> list[ExecutionProposal]:
        proposals = store.list_proposals(limit=25)
        refreshed: list[ExecutionProposal] = []
        for p in proposals:
            if p.status == ProposalStatus.PENDING_APPROVAL and is_proposal_expired(p):
                def _expire(cur: ExecutionProposal) -> tuple[ExecutionProposal, bool]:
                    if cur.status == ProposalStatus.PENDING_APPROVAL and is_proposal_expired(cur):
                        upd = cur.model_copy(
                            update={
                                "status": ProposalStatus.EXPIRED,
                                "decided_at": utc_now_iso(),
                                "decision_note": "Auto-expired after TTL window elapsed without human approval.",
                            }
                        )
                        return upd, True
                    return cur, False

                upd_p, changed = store.mutate_proposal_atomic(p.proposal_id, _expire)
                if changed:
                    store.append_audit_log(
                        AuditLogEntry(
                            audit_id=f"aud_{uuid.uuid4().hex[:10]}",
                            actor="GUARDRAIL_ENGINE",
                            action="PROPOSAL_EXPIRED",
                            proposal_id=upd_p.proposal_id,
                            run_id=upd_p.run_id,
                            status=ProposalStatus.EXPIRED.value,
                            summary=f"Proposal {upd_p.proposal_id} auto-expired past {upd_p.expires_at}.",
                        )
                    )
                refreshed.append(upd_p)
            else:
                refreshed.append(p)
        return refreshed

    @app.get("/api/proposals")
    def get_proposals(user: AuthenticatedUser = Depends(get_current_user)) -> dict[str, Any]:
        store = _ctx().storage_for(user.uid)
        items = _refresh_expired_proposals(store)
        return {"proposals": [p.model_dump(mode="json") for p in items]}

    @app.post("/api/proposals/{proposal_id}/approve")
    def approve_proposal(
        proposal_id: str,
        req: ProposalDecisionRequest = ProposalDecisionRequest(),
        user: AuthenticatedUser = Depends(get_current_user),
    ) -> dict[str, Any]:
        c = _ctx()
        store = c.storage_for(user.uid)
        broker = c.active_broker(user.uid)

        def _atomic_approve(current: ExecutionProposal) -> tuple[ExecutionProposal, dict[str, Any]]:
            if current.status == ProposalStatus.EXECUTED:
                return current, {"idempotent_replay": True, "aborted": False}

            if current.status != ProposalStatus.PENDING_APPROVAL:
                raise ValueError(f"Proposal '{proposal_id}' is in terminal state '{current.status.value}'.")

            executable = [ins for ins in current.instructions if ins.action in ("BUY", "SELL")]
            live_quotes: dict[str, float] = {}
            for ins in executable:
                sym = ins.pluang_ticker.upper()
                q = broker.get_quote(sym)
                live_quotes[sym] = float(q["mid_price"])
            try:
                live_quotes["IDR=X"] = float(broker.get_quote("IDR=X")["mid_price"])
            except Exception:
                live_quotes["IDR=X"] = current.usd_idr_snapshot

            live_profile = store.load_umkm_profile()
            live_portfolio = store.load_portfolio()

            verdict = verify_pre_commit_guardrails(
                proposal=current,
                live_quotes=live_quotes,
                current_profile=live_profile,
                current_portfolio=live_portfolio,
                max_slippage_pct=MAX_SLIPPAGE_PCT,
            )
            emitter = TraceEmitter(run_id=current.run_id, storage=store)

            if not verdict.passed:
                emitter.emit(
                    AgentTraceEventType.GUARDRAIL_CHECK,
                    f"Pre-Commit Guardrail Blocked Execution ({verdict.status.value})",
                    verdict.reason,
                    payload={"checks": verdict.checks, "max_drift_pct": verdict.max_observed_drift_pct},
                )
                emitter.emit(
                    AgentTraceEventType.ABORTED,
                    f"Commit Aborted Safely: {verdict.status.value}",
                    verdict.reason,
                    payload={"proposal_id": current.proposal_id, "status": verdict.status.value},
                )
                aborted_prop = current.model_copy(
                    update={
                        "status": verdict.status,
                        "guardrail_checks": current.guardrail_checks + verdict.checks,
                        "decided_at": utc_now_iso(),
                        "decision_note": verdict.reason,
                    }
                )
                return aborted_prop, {
                    "idempotent_replay": False,
                    "aborted": True,
                    "abort_reason": verdict.reason,
                }

            emitter.emit(
                AgentTraceEventType.GUARDRAIL_CHECK,
                "Pre-Commit Guardrails Passed (TTL, Slippage <= 1.0%, Solvency Floor Intact)",
                " | ".join(verdict.checks),
                payload={"checks": verdict.checks, "max_drift_pct": verdict.max_observed_drift_pct},
            )

            ordered_exec = [i for i in executable if i.action == "SELL"] + [
                i for i in executable if i.action == "BUY"
            ]
            receipts: list[BrokerOrderReceipt] = []
            for ins in ordered_exec:
                receipt = broker.place_order(ins, idempotency_key=current.idempotency_key)
                receipts.append(receipt)

            if ordered_exec:
                pm = c.build_pm(user.uid)
                fx = live_quotes.get("IDR=X") or current.usd_idr_snapshot
                extra_usd = abs(current.idr_cash_delta) / fx if current.idr_cash_delta < 0 else 0.0
                recall_usd = current.idr_cash_delta / fx if current.idr_cash_delta > 0 else 0.0
                pm.apply_executions(
                    ordered_exec,
                    proposal_id=current.proposal_id,
                    extra_usd_from_idr=extra_usd,
                    recall_usd_to_idr=recall_usd,
                )
                if abs(current.idr_cash_delta) > 1e-2:
                    new_liquid_idr = max(0.0, float(round(live_profile.liquid_cash_idr + current.idr_cash_delta)))
                    store.save_umkm_profile(
                        live_profile.model_copy(update={"liquid_cash_idr": new_liquid_idr, "updated_at": utc_now_iso()})
                    )

            executed_prop = current.model_copy(
                update={
                    "status": ProposalStatus.EXECUTED,
                    "broker_mode": broker.mode_name,
                    "guardrail_checks": current.guardrail_checks + verdict.checks,
                    "receipts": receipts,
                    "decided_at": utc_now_iso(),
                    "decision_note": req.reason,
                }
            )
            emitter.emit(
                AgentTraceEventType.EXECUTED,
                f"HITL Approved & Committed ({len(receipts)} orders via {broker.mode_name})",
                (
                    f"Orders committed cleanly under idempotency key '{current.idempotency_key}'."
                    if receipts
                    else "Confirmed HOLD decision — zero broker turnover incurred."
                ),
                payload={
                    "proposal_id": current.proposal_id,
                    "receipt_ids": [r.order_id for r in receipts],
                    "broker_mode": broker.mode_name,
                },
            )
            return executed_prop, {"idempotent_replay": False, "aborted": False}

        try:
            updated_prop, meta = store.mutate_proposal_atomic(proposal_id, _atomic_approve)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except (RuntimeError, PermissionError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        if not meta["idempotent_replay"]:
            store.append_audit_log(
                AuditLogEntry(
                    audit_id=f"aud_{uuid.uuid4().hex[:10]}",
                    actor="GUARDRAIL_ENGINE" if meta["aborted"] else "HUMAN_OPERATOR",
                    action="PROPOSAL_ABORTED" if meta["aborted"] else "PROPOSAL_APPROVED_EXECUTED",
                    proposal_id=updated_prop.proposal_id,
                    run_id=updated_prop.run_id,
                    status=updated_prop.status.value,
                    summary=(
                        meta.get("abort_reason", "Aborted by pre-commit guardrail")
                        if meta["aborted"]
                        else f"Approved and executed {len(updated_prop.receipts)} orders via {updated_prop.broker_mode}."
                    ),
                    metadata={
                        "receipt_ids": [r.order_id for r in updated_prop.receipts],
                        "idempotency_key": updated_prop.idempotency_key,
                    },
                )
            )

        return {
            "proposal": updated_prop.model_dump(mode="json"),
            "idempotent_replay": meta["idempotent_replay"],
            "aborted": meta["aborted"],
        }

    @app.post("/api/proposals/{proposal_id}/reject")
    def reject_proposal(
        proposal_id: str,
        req: ProposalDecisionRequest = ProposalDecisionRequest(reason="Rejected by human operator"),
        user: AuthenticatedUser = Depends(get_current_user),
    ) -> dict[str, Any]:
        store = _ctx().storage_for(user.uid)

        def _atomic_reject(current: ExecutionProposal) -> tuple[ExecutionProposal, bool]:
            if current.status == ProposalStatus.REJECTED:
                return current, False
            if current.status != ProposalStatus.PENDING_APPROVAL:
                raise ValueError(f"Cannot reject proposal in state '{current.status.value}'.")
            upd = current.model_copy(
                update={
                    "status": ProposalStatus.REJECTED,
                    "decided_at": utc_now_iso(),
                    "decision_note": req.reason,
                }
            )
            emitter = TraceEmitter(run_id=current.run_id, storage=store)
            emitter.emit(
                AgentTraceEventType.ABORTED,
                "Proposal Rejected by Human Operator",
                f"Reason: {req.reason} — zero broker mutations performed.",
                payload={"proposal_id": current.proposal_id, "reason": req.reason},
            )
            return upd, True

        try:
            updated_prop, changed = store.mutate_proposal_atomic(proposal_id, _atomic_reject)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

        if changed:
            store.append_audit_log(
                AuditLogEntry(
                    audit_id=f"aud_{uuid.uuid4().hex[:10]}",
                    actor="HUMAN_OPERATOR",
                    action="PROPOSAL_REJECTED",
                    proposal_id=updated_prop.proposal_id,
                    run_id=updated_prop.run_id,
                    status=ProposalStatus.REJECTED.value,
                    summary=f"Operator rejected proposal {updated_prop.proposal_id}: {req.reason}",
                )
            )
        return {"proposal": updated_prop.model_dump(mode="json")}

    @app.post("/api/proposals/{proposal_id}/modify-cap")
    def modify_proposal_cap(
        proposal_id: str,
        req: ModifyCapRequest,
        user: AuthenticatedUser = Depends(get_current_user),
    ) -> dict[str, Any]:
        c = _ctx()
        store = c.storage_for(user.uid)

        def _mark_modified(current: ExecutionProposal) -> tuple[ExecutionProposal, tuple[str, int]]:
            if current.status != ProposalStatus.PENDING_APPROVAL:
                raise ValueError(f"Cannot modify cap on proposal in state '{current.status.value}'.")
            upd = current.model_copy(
                update={
                    "status": ProposalStatus.MODIFIED,
                    "decided_at": utc_now_iso(),
                    "decision_note": f"Superseded by human cap override ({req.max_deployed_cap_pct:.1f}%): {req.reason}",
                }
            )
            return upd, (current.user_goal, current.recheck_days)

        try:
            old_prop, (goal, prev_recheck) = store.mutate_proposal_atomic(proposal_id, _mark_modified)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

        store.append_audit_log(
            AuditLogEntry(
                audit_id=f"aud_{uuid.uuid4().hex[:10]}",
                actor="HUMAN_OPERATOR",
                action="PROPOSAL_MODIFY_CAP",
                proposal_id=old_prop.proposal_id,
                run_id=old_prop.run_id,
                status=ProposalStatus.MODIFIED.value,
                summary=f"Operator overrode deployed exposure cap to {req.max_deployed_cap_pct:.1f}%.",
                metadata={"max_deployed_cap_pct": req.max_deployed_cap_pct},
            )
        )

        orchestrator = TreasuryAgentOrchestrator(
            storage=store,
            price_cache_path=c.price_cache_path,
            macro_cache_path=c.macro_cache_path,
        )
        rerun = orchestrator.run(
            user_goal=f"{goal} [Human Cap Override: max {req.max_deployed_cap_pct:.1f}% deployed]",
            cap_override_pct=req.max_deployed_cap_pct,
            recheck_days=prev_recheck,
        )
        return {
            "superseded_proposal_id": old_prop.proposal_id,
            "run_id": rerun.run_id,
            "proposal": rerun.proposal.model_dump(mode="json"),
            "events": [e.model_dump(mode="json") for e in rerun.events],
        }

    # ----------------------------- Demo Slippage Drift Simulator ----------- #
    @app.get("/api/demo/drift")
    def get_demo_drift(user: AuthenticatedUser = Depends(get_current_user)) -> dict[str, Any]:
        return _ctx().mock_broker_for(user.uid).get_drift_state()

    @app.post("/api/demo/drift")
    def set_demo_drift(
        req: DriftToggleRequest,
        user: AuthenticatedUser = Depends(get_current_user),
    ) -> dict[str, Any]:
        c = _ctx()
        store = c.storage_for(user.uid)
        state = c.mock_broker_for(user.uid).set_simulated_drift(req.enabled, req.drift_pct)
        store.append_audit_log(
            AuditLogEntry(
                audit_id=f"aud_{uuid.uuid4().hex[:10]}",
                actor="HUMAN_OPERATOR",
                action="DEMO_DRIFT_TOGGLED",
                status="ENABLED" if req.enabled else "DISABLED",
                summary=(
                    f"Simulated Mock Broker slippage drift set to {req.drift_pct * 100:+.2f}% "
                    f"({'ACTIVE — next Approve will test ABORTED_DRIFT guardrail' if req.enabled else 'OFF'})."
                ),
            )
        )
        return state

    # ----------------------------- Audit Log ------------------------------- #
    @app.get("/api/audit-log")
    def get_audit_log(
        limit: int = 100,
        user: AuthenticatedUser = Depends(get_current_user),
    ) -> dict[str, Any]:
        entries = _ctx().storage_for(user.uid).list_audit_logs(limit=limit)
        return {"entries": [e.model_dump(mode="json") for e in entries]}

    return app


app = create_app()
