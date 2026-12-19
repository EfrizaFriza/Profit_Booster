"""
2-Stage Smart UMKM CSV Ingestion & Template Generator (`csv_mapper.py`).

Stage 1 — Strict Schema Fast-Path:
    Matches canonical Simple or Advanced CFO template headers -> parses deterministically,
    validates with Pydantic, and returns ``status="READY_TO_APPLY", parser_used="STRICT"``.

Stage 2 — Smart Messy-CSV Mapper (Zero Silent Overwrite, Zero LLM Arithmetic):
    Handles arbitrary Bahasa Indonesia & English spreadsheets from POS apps (BukuWarung,
    Moka), accounting exports (Mekari Jurnal), or raw bank statements:
    - Format A: ``SUMMARY_SHEET`` (2-3 column key-value financial summary)
    - Format B: ``CASHFLOW_LEDGER`` (multi-row dated inflow/outflow/balance ledger)
    Uses optional Gemini/Antigravity JSON column-header classification when online +
    bilingual heuristic mapper fallback when ``OFFLINE_MODE=true``.
    **100% of row aggregation, mean monthly OPEX, monthly revenue StdDev, and FX % math
    runs in deterministic Python / Pandas.** Always returns ``status="NEEDS_CONFIRMATION"``.
"""
from __future__ import annotations

import asyncio
import csv
import io
import json
import os
import re
from typing import Any, Literal, Optional

import pandas as pd
from pydantic import BaseModel, Field

from app.config import LLM_TIMEOUT_SEC, get_runtime_settings
from app.models import AdvancedCFOInputs, UMKMProfile, utc_now_iso
from app.scenarios import REQUIRED_CSV_COLUMNS, parse_umkm_csv


class CsvUploadAnalysisResult(BaseModel):
    status: Literal["READY_TO_APPLY", "NEEDS_CONFIRMATION"]
    parser_used: Literal["STRICT", "AI_MAPPER", "HEURISTIC_MAPPER"]
    detected_format: Literal["CANONICAL_TEMPLATE", "SUMMARY_SHEET", "CASHFLOW_LEDGER"]
    column_mapping: dict[str, str] = Field(default_factory=dict)
    derived_metrics_notes: list[str] = Field(default_factory=list)
    extracted_profile: UMKMProfile
    confidence: float = Field(ge=0.0, le=1.0, default=1.0)
    unmapped_columns: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


# --------------------------------------------------------------------------- #
# Downloadable CSV Templates (Simple & Advanced CFO)
# --------------------------------------------------------------------------- #
SIMPLE_CSV_TEMPLATE = """business_name,sector,liquid_cash_idr,monthly_opex_idr,payables_30d_idr,revenue_stddev_idr,imported_cogs_pct
Kopi Nusantara Roastery,F&B / Specialty Coffee Manufacturing,210000000,45000000,20000000,10000000,68.0
"""

ADVANCED_CSV_TEMPLATE = (
    "business_name,sector,input_mode,liquid_cash_idr,monthly_opex_idr,payables_30d_idr,revenue_stddev_idr,"
    "imported_cogs_pct,accounts_receivable_30d_idr,ar_collection_haircut_pct,monthly_debt_service_idr,"
    "min_bank_covenant_idr,scheduled_90d_outflows_idr,cash_conversion_cycle_days,"
    "usd_cogs_pct,jpy_cogs_pct,cny_cogs_pct,eur_cogs_pct,"
    "usd_export_pct,jpy_export_pct,cny_export_pct,eur_export_pct,"
    "max_crypto_pct_of_bucket3,max_position_drawdown_pct,shariah_compliant_only\n"
    "Kopi Nusantara Roastery,F&B / Specialty Coffee Manufacturing,ADVANCED_CFO,210000000,45000000,20000000,10000000,"
    "68.0,30000000,75.0,5000000,15000000,20000000,45,"
    "58.0,10.0,0.0,0.0,"
    "15.0,0.0,0.0,0.0,"
    "12.0,8.0,false\n"
)


def generate_csv_template(mode: str = "simple") -> str:
    return ADVANCED_CSV_TEMPLATE if mode.strip().lower() in ("advanced", "advanced_cfo", "cfo") else SIMPLE_CSV_TEMPLATE


# --------------------------------------------------------------------------- #
# Deterministic Indonesian / English Number Cleaning
# --------------------------------------------------------------------------- #
def parse_localized_number(raw: Any) -> Optional[float]:
    """
    Deterministically parse Indonesian & English currency/percentage strings:
    - "Rp 185.000.000" -> 185000000.0
    - "Rp 42.500.000,50" -> 42500000.5
    - "185,000,000.00" -> 185000000.0
    - "68,5%" -> 68.5
    """
    if raw is None:
        return None
    if isinstance(raw, (int, float)):
        return None if pd.isna(raw) else float(raw)
    s = str(raw).strip()
    if not s:
        return None
    neg = s.startswith("(") and s.endswith(")") or "-" in s.split()[0]
    cleaned = re.sub(r"(?i)(rp|idr|usd|\$|%|±|\(|\)|\s|_)", "", s)
    if not cleaned or not re.search(r"\d", cleaned):
        return None

    # Disambiguate thousand separators vs decimal separators
    if "." in cleaned and "," in cleaned:
        if cleaned.rfind(",") > cleaned.rfind("."):
            # Indonesian format: 185.000.000,50
            cleaned = cleaned.replace(".", "").replace(",", ".")
        else:
            # US format: 185,000,000.50
            cleaned = cleaned.replace(",", "")
    elif "." in cleaned:
        parts = cleaned.split(".")
        if len(parts) > 2 or (len(parts) == 2 and len(parts[1]) == 3 and len(parts[0]) >= 1):
            # e.g. 185.000.000 or 42.000 -> thousand dots
            cleaned = cleaned.replace(".", "")
    elif "," in cleaned:
        parts = cleaned.split(",")
        if len(parts) > 2 or (len(parts) == 2 and len(parts[1]) == 3 and len(parts[0]) >= 1):
            cleaned = cleaned.replace(",", "")
        else:
            cleaned = cleaned.replace(",", ".")

    cleaned = cleaned.lstrip("+-")
    try:
        val = float(cleaned)
        return -val if neg else val
    except ValueError:
        return None


# --------------------------------------------------------------------------- #
# Bilingual Heuristic Column & Row Vocabulary
# --------------------------------------------------------------------------- #
LEDGER_COL_SYNONYMS: dict[str, tuple[str, ...]] = {
    "date": ("tanggal", "tgl", "date", "waktu", "periode", "trx_date"),
    "category": ("kategori", "akun", "pos", "category", "type", "jenis", "account"),
    "inflow": ("pemasukan", "masuk", "kredit", "inflow", "credit", "omzet", "penjualan", "revenue", "income"),
    "outflow": ("pengeluaran", "keluar", "debit", "outflow", "biaya", "beban", "expense", "cost"),
    "balance": ("saldo", "balance", "saldo akhir", "saldo rekening", "ending_balance", "kas akhir"),
    "description": ("catatan", "keterangan", "deskripsi", "memo", "note", "notes", "uraian", "description"),
}

SUMMARY_COL_SYNONYMS: dict[str, tuple[str, ...]] = {
    "account_key": ("akun", "keterangan", "komponen", "item", "metric", "pos", "account", "field", "parameter"),
    "amount_val": ("nominal", "jumlah", "nilai", "saldo", "amount", "value", "idr", "rupiah", "angka"),
    "note_col": ("catatan", "deskripsi", "note", "notes", "penjelasan"),
}


def _match_header_role(headers: list[str], vocab: dict[str, tuple[str, ...]]) -> dict[str, str]:
    """Return {canonical_role: actual_csv_column_name} via deterministic token scoring."""
    assigned: dict[str, str] = {}
    used_cols: set[str] = set()
    for role, keywords in vocab.items():
        best_col: Optional[str] = None
        best_score = 0
        for col in headers:
            if col in used_cols:
                continue
            low = col.strip().lower()
            score = 0
            for kw in keywords:
                if low == kw:
                    score = max(score, 100)
                elif kw in low:
                    score = max(score, 60 + len(kw))
            if score > best_score:
                best_score = score
                best_col = col
        if best_col is not None and best_score >= 60:
            assigned[role] = best_col
            used_cols.add(best_col)
    return assigned


def _try_online_llm_header_mapper(
    headers: list[str], sample_rows: list[dict[str, Any]]
) -> Optional[dict[str, Any]]:
    """
    Optional online Gemini/Antigravity column-header classifier (used ONLY when
    OFFLINE_MODE=false and GEMINI_API_KEY is present). Never performs arithmetic!
    """
    cfg = get_runtime_settings()
    api_key = (os.getenv("GEMINI_API_KEY") or "").strip()
    if cfg.offline_mode or not api_key:
        return None

    try:
        from google.antigravity import Agent, AgentBehavior, CapabilitiesConfig, LocalAgentConfig

        schema = {
            "type": "object",
            "properties": {
                "detected_format": {"type": "string", "enum": ["SUMMARY_SHEET", "CASHFLOW_LEDGER"]},
                "column_mapping": {"type": "object"},
                "confidence": {"type": "number", "minimum": 0, "maximum": 1},
                "explanation": {"type": "string"},
            },
            "required": ["detected_format", "column_mapping", "confidence", "explanation"],
        }
        prompt = (
            "Map these UMKM CSV headers to canonical roles ONLY (do NOT compute any numbers). "
            "For CASHFLOW_LEDGER use roles: date, category, inflow, outflow, balance, description. "
            "For SUMMARY_SHEET use roles: account_key, amount_val, note_col.\n\n"
            + json.dumps({"headers": headers, "sample_rows": sample_rows[:4]}, ensure_ascii=False)
        )

        async def _ask():
            acfg = LocalAgentConfig(
                system_instructions="You classify Indonesian/English SME CSV column headers into JSON roles only.",
                capabilities=CapabilitiesConfig(
                    enabled_tools=[], enable_subagents=False, agent_behavior=AgentBehavior.MINIMAL
                ),
                response_schema=schema,
                api_key=api_key,
            )
            async with Agent(acfg) as ag:
                resp = await ag.chat(prompt)
                structured = await resp.structured_output()
                if structured and isinstance(structured, dict):
                    return structured
                txt = await resp.text()
                return json.loads(txt)

        return asyncio.run(asyncio.wait_for(_ask(), timeout=min(25.0, LLM_TIMEOUT_SEC)))
    except Exception:
        return None


# --------------------------------------------------------------------------- #
# Stage 1 Enhanced Strict Parser (Simple + Advanced Canonical Templates)
# --------------------------------------------------------------------------- #
def _parse_strict_canonical_csv(text: str) -> UMKMProfile:
    base_prof = parse_umkm_csv(text)
    reader = csv.DictReader(io.StringIO(text.strip()))
    row = {k.strip().lower(): (v.strip() if isinstance(v, str) else v) for k, v in next(iter(reader)).items() if k}

    adv_keys = {
        "accounts_receivable_30d_idr",
        "monthly_debt_service_idr",
        "min_bank_covenant_idr",
        "scheduled_90d_outflows_idr",
        "cash_conversion_cycle_days",
        "usd_cogs_pct",
        "jpy_cogs_pct",
        "usd_export_pct",
        "shariah_compliant_only",
    }
    has_adv = row.get("input_mode", "").upper() == "ADVANCED_CFO" or any(
        row.get(k) not in (None, "") for k in adv_keys
    )
    if not has_adv:
        return base_prof

    def _f(col: str, default: float = 0.0) -> float:
        val = parse_localized_number(row.get(col))
        return val if val is not None else default

    ccc_raw = parse_localized_number(row.get("cash_conversion_cycle_days"))
    has_ccy_cols = any(row.get(k) not in (None, "") for k in ("usd_cogs_pct", "jpy_cogs_pct", "cny_cogs_pct", "eur_cogs_pct"))
    cogs_fx = (
        {
            "USD": _f("usd_cogs_pct", base_prof.imported_cogs_pct),
            "JPY": _f("jpy_cogs_pct", 0.0),
            "CNY": _f("cny_cogs_pct", 0.0),
            "EUR": _f("eur_cogs_pct", 0.0),
        }
        if has_ccy_cols
        else None
    )
    export_fx = {
        "USD": _f("usd_export_pct", 0.0),
        "JPY": _f("jpy_export_pct", 0.0),
        "CNY": _f("cny_export_pct", 0.0),
        "EUR": _f("eur_export_pct", 0.0),
    }
    shariah_str = str(row.get("shariah_compliant_only", "false")).strip().lower()
    adv = AdvancedCFOInputs(
        accounts_receivable_30d_idr=_f("accounts_receivable_30d_idr", 0.0),
        ar_collection_haircut_pct=_f("ar_collection_haircut_pct", 70.0),
        monthly_debt_service_idr=_f("monthly_debt_service_idr", 0.0),
        min_bank_covenant_idr=_f("min_bank_covenant_idr", 0.0),
        scheduled_90d_outflows_idr=_f("scheduled_90d_outflows_idr", 0.0),
        cash_conversion_cycle_days=int(round(ccc_raw)) if ccc_raw is not None else None,
        cogs_fx_breakdown=cogs_fx,
        export_fx_revenue=export_fx,
        max_crypto_pct_of_bucket3=_f("max_crypto_pct_of_bucket3", base_prof.max_crypto_pct_bucket3),
        max_position_drawdown_pct=_f("max_position_drawdown_pct", 8.0),
        shariah_compliant_only=shariah_str in ("1", "true", "yes", "ya", "syariah"),
    )
    return base_prof.model_copy(update={"input_mode": "ADVANCED_CFO", "advanced_cfo": adv})


# --------------------------------------------------------------------------- #
# Stage 2 Deterministic Aggregators (Summary Sheet & Cashflow Ledger)
# --------------------------------------------------------------------------- #
def _extract_from_summary_sheet(
    rows: list[dict[str, str]],
    col_map: dict[str, str],
) -> tuple[UMKMProfile, list[str], float]:
    key_col = col_map["account_key"]
    val_col = col_map["amount_val"]
    notes: list[str] = []

    business_name = "Imported UMKM Summary Profile"
    sector = "Indonesian SME / General Commerce"
    cash_sum = 0.0
    cash_items: list[str] = []
    opex_sum = 0.0
    payables_sum = 0.0
    stddev_val: Optional[float] = None
    import_pct: Optional[float] = None

    ar_30d = 0.0
    debt_service = 0.0
    covenant = 0.0
    lump_90d = 0.0

    matched_rows = 0
    for r in rows:
        k_raw = (r.get(key_col) or "").strip()
        v_raw = (r.get(val_col) or "").strip()
        if not k_raw:
            continue
        k_low = k_raw.lower()

        if any(w in k_low for w in ("nama usaha", "nama bisnis", "business name", "perusahaan")):
            if v_raw:
                business_name = v_raw
                matched_rows += 1
            continue
        if any(w in k_low for w in ("sektor", "industri", "bidang", "sector")):
            if v_raw:
                sector = v_raw
                matched_rows += 1
            continue

        num = parse_localized_number(v_raw)
        if num is None:
            continue

        if any(w in k_low for w in ("covenant", "saldo minimum", "minimum bank")):
            covenant += max(0.0, num)
            matched_rows += 1
        elif any(w in k_low for w in ("piutang", "receivable")):
            ar_30d += max(0.0, num)
            matched_rows += 1
        elif any(w in k_low for w in ("cicilan", "kur", "angsuran", "debt service", "pinjaman")):
            debt_service += max(0.0, num)
            matched_rows += 1
        elif any(w in k_low for w in ("thr", "90 hari", "90d", "pajak kuartal", "pph badan", "lump")):
            lump_90d += max(0.0, num)
            matched_rows += 1
        elif any(w in k_low for w in ("utang", "hutang", "payable", "tagihan supplier")):
            payables_sum += max(0.0, num)
            matched_rows += 1
        elif any(w in k_low for w in ("fluktuasi", "stddev", "standar deviasi", "simpangan", "volatilitas")):
            stddev_val = max(0.0, num)
            matched_rows += 1
        elif any(w in k_low for w in ("impor", "usd", "valas", "imported")):
            import_pct = min(100.0, max(0.0, num))
            matched_rows += 1
        elif any(w in k_low for w in ("kas", "bank", "giro", "rekening", "saldo", "cash")) and not any(
            exp in k_low for exp in ("biaya", "beban", "pengeluaran", "opex", "gaji")
        ):
            cash_sum += max(0.0, num)
            cash_items.append(f"{k_raw} (Rp {num:,.0f})")
            matched_rows += 1
        elif any(w in k_low for w in ("opex", "operasional", "biaya", "gaji", "pengeluaran bulanan", "beban")):
            opex_sum += max(0.0, num)
            matched_rows += 1

    if cash_items:
        notes.append(f"Summed {len(cash_items)} liquid bank/cash line(s): {' + '.join(cash_items)} = Rp {cash_sum:,.0f}.")
    if opex_sum <= 0:
        opex_sum = max(10_000_000.0, round(cash_sum * 0.20, 0))
        notes.append(f"Monthly OPEX row not explicitly found; estimated conservative baseline Rp {opex_sum:,.0f} (please confirm).")
    else:
        notes.append(f"Mapped Monthly OPEX = Rp {opex_sum:,.0f}.")

    if stddev_val is None:
        stddev_val = round(opex_sum * 0.25, 0)
        notes.append(f"Revenue StdDev not listed; defaulted to 25% of Monthly OPEX (Rp {stddev_val:,.0f}).")
    if import_pct is None:
        import_pct = 0.0
        notes.append("Imported USD COGS % not listed; defaulted to 0.0% (editable below).")

    has_adv = any(x > 0 for x in (ar_30d, debt_service, covenant, lump_90d))
    adv_obj: Optional[AdvancedCFOInputs] = None
    if has_adv:
        adv_obj = AdvancedCFOInputs(
            accounts_receivable_30d_idr=ar_30d,
            monthly_debt_service_idr=debt_service,
            min_bank_covenant_idr=covenant,
            scheduled_90d_outflows_idr=lump_90d,
        )
        notes.append(
            f"Detected Advanced CFO balance-sheet rows (AR Rp {ar_30d:,.0f}, Debt Service Rp {debt_service:,.0f}, "
            f"Bank Covenant Rp {covenant:,.0f}, 90d Outflows Rp {lump_90d:,.0f}) -> enabled ADVANCED_CFO mode."
        )

    prof = UMKMProfile(
        profile_id="umkm-smart-csv",
        business_name=business_name,
        sector=sector,
        input_mode="ADVANCED_CFO" if has_adv else "SIMPLE",
        liquid_cash_idr=cash_sum,
        monthly_opex_idr=opex_sum,
        payables_30d_idr=payables_sum,
        revenue_stddev_idr=stddev_val,
        imported_cogs_pct=import_pct,
        advanced_cfo=adv_obj,
        updated_at=utc_now_iso(),
    )
    conf = min(0.96, max(0.55, 0.50 + 0.08 * matched_rows))
    return prof, notes, round(conf, 2)


def _extract_from_cashflow_ledger(
    rows: list[dict[str, str]],
    col_map: dict[str, str],
) -> tuple[UMKMProfile, list[str], float]:
    notes: list[str] = []
    df = pd.DataFrame(rows)

    date_col = col_map.get("date")
    in_col = col_map.get("inflow")
    out_col = col_map.get("outflow")
    bal_col = col_map.get("balance")
    cat_col = col_map.get("category")
    desc_col = col_map.get("description")

    df["_inflow"] = df[in_col].map(parse_localized_number).fillna(0.0) if in_col and in_col in df else 0.0
    df["_outflow"] = df[out_col].map(parse_localized_number).fillna(0.0).abs() if out_col and out_col in df else 0.0
    df["_balance"] = df[bal_col].map(parse_localized_number) if bal_col and bal_col in df else None

    if date_col and date_col in df:
        df["_dt"] = pd.to_datetime(df[date_col], errors="coerce", dayfirst=False)
        if df["_dt"].isna().mean() > 0.5:
            df["_dt"] = pd.to_datetime(df[date_col], errors="coerce", dayfirst=True)
        df = df.sort_values("_dt", kind="mergesort")
        df["_ym"] = df["_dt"].dt.to_period("M").astype(str)
    else:
        df["_ym"] = "M1"

    # 1. Liquid Cash IDR from chronological latest balance (or net inflows - outflows)
    valid_balances = df["_balance"].dropna() if "_balance" in df else pd.Series([], dtype=float)
    if len(valid_balances) > 0:
        liquid_cash = max(0.0, float(valid_balances.iloc[-1]))
        notes.append(f"Extracted Liquid Cash Rp {liquid_cash:,.0f} from chronological latest '{bal_col}' ledger balance.")
    else:
        liquid_cash = max(0.0, float(df["_inflow"].sum() - df["_outflow"].sum()))
        notes.append(f"Computed Liquid Cash Rp {liquid_cash:,.0f} from cumulative inflows minus outflows.")

    # 2. Monthly OPEX & Revenue StdDev via Pandas monthly grouping
    valid_months = df[df["_ym"] != "NaT"]
    grouped = valid_months.groupby("_ym", as_index=False).agg(
        monthly_in=("_inflow", "sum"),
        monthly_out=("_outflow", "sum"),
    )
    n_months = len(grouped)
    mean_out = float(grouped["monthly_out"].mean()) if n_months > 0 else 0.0
    monthly_opex = max(1_000_000.0, round(mean_out, 0))
    notes.append(f"Computed Monthly OPEX Rp {monthly_opex:,.0f} as mean operating outflow across {n_months} month(s).")

    if n_months >= 2:
        rev_std = round(float(grouped["monthly_in"].std(ddof=1)), 0)
        notes.append(f"Computed Revenue StdDev Rp {rev_std:,.0f} from {n_months}-month inflow sample standard deviation.")
    else:
        mean_in = float(grouped["monthly_in"].mean()) if n_months == 1 else monthly_opex
        rev_std = round(mean_in * 0.20, 0)
        notes.append(f"Single-period ledger: estimated Revenue StdDev at 20% of monthly inflow (Rp {rev_std:,.0f}).")

    # 3. Detect 30d Payables & Imported USD COGS share from Category / Notes text
    payables_30d = 0.0
    import_outflow = 0.0
    total_outflow = float(df["_outflow"].sum())

    for _, row in df.iterrows():
        combined_txt = " ".join(
            str(row.get(c, "")) for c in (cat_col, desc_col) if c and c in row
        ).lower()
        out_amt = float(row["_outflow"])
        if any(k in combined_txt for k in ("impor", "usd", "dollar", "green bean", "valas")):
            import_outflow += out_amt
        if any(k in combined_txt for k in ("hutang", "utang", "payable", "jatuh tempo")):
            if out_amt > 0:
                payables_30d += out_amt
            else:
                # Extract embedded Rp figure in memo e.g. "Invoice jatuh tempo bulan depan: Rp 14.000.000"
                m = re.search(r"(?:rp|idr)\s*([\d\.,]+)", combined_txt, re.IGNORECASE)
                if m:
                    extracted_p = parse_localized_number(m.group(0))
                    if extracted_p:
                        payables_30d += max(0.0, extracted_p)

    imported_pct = round(min(100.0, (import_outflow / total_outflow * 100.0)), 1) if total_outflow > 0 else 0.0
    notes.append(
        f"Derived Imported/USD COGS = {imported_pct:.1f}% (Rp {import_outflow:,.0f} USD-tagged outflows / Rp {total_outflow:,.0f} total outflows)."
    )
    if payables_30d > 0:
        notes.append(f"Detected Upcoming 30d Supplier Payables = Rp {payables_30d:,.0f} from payable/memo rows.")
    else:
        notes.append("No unpaid 30d payable rows tagged in ledger; defaulted 30d Payables to Rp 0 (verify before applying).")

    prof = UMKMProfile(
        profile_id="umkm-pos-ledger",
        business_name="Imported POS / Cashflow Ledger UMKM",
        sector="Retail & F&B Cashflow Ledger",
        input_mode="SIMPLE",
        liquid_cash_idr=liquid_cash,
        monthly_opex_idr=monthly_opex,
        payables_30d_idr=round(payables_30d, 0),
        revenue_stddev_idr=max(0.0, rev_std),
        imported_cogs_pct=imported_pct,
        updated_at=utc_now_iso(),
    )
    matched_roles = sum(1 for k in ("date", "inflow", "outflow", "balance") if k in col_map)
    conf = round(min(0.95, 0.55 + 0.10 * matched_roles), 2)
    return prof, notes, conf


# --------------------------------------------------------------------------- #
# Main 2-Stage Entry Point
# --------------------------------------------------------------------------- #
def analyze_uploaded_csv(csv_content: str | bytes) -> CsvUploadAnalysisResult:
    """
    Execute the 2-stage UMKM CSV ingestion pipeline:
    - Stage 1: Strict canonical template -> ``READY_TO_APPLY``
    - Stage 2: Messy summary sheet or POS/bank ledger -> ``NEEDS_CONFIRMATION`` (zero silent overwrite)
    """
    text = csv_content.decode("utf-8-sig") if isinstance(csv_content, bytes) else csv_content.lstrip("\ufeff")
    stripped = text.strip()
    if not stripped:
        raise ValueError("Uploaded CSV is empty.")

    reader = csv.DictReader(io.StringIO(stripped))
    if not reader.fieldnames:
        raise ValueError("Uploaded CSV is missing a header row.")

    headers = [h.strip() for h in reader.fieldnames if h and h.strip()]
    lower_headers = {h.lower() for h in headers}
    rows = list(reader)
    if not rows:
        raise ValueError("CSV contains headers but zero data rows.")

    # ---------------- STAGE 1: Strict Schema Fast-Path ---------------- #
    if REQUIRED_CSV_COLUMNS.issubset(lower_headers):
        strict_prof = _parse_strict_canonical_csv(stripped)
        return CsvUploadAnalysisResult(
            status="READY_TO_APPLY",
            parser_used="STRICT",
            detected_format="CANONICAL_TEMPLATE",
            column_mapping={h: h.lower() for h in headers if h.lower() in lower_headers},
            derived_metrics_notes=["Canonical UMKM Treasury Copilot CSV schema matched deterministically."],
            extracted_profile=strict_prof,
            confidence=1.0,
            unmapped_columns=[],
            warnings=[],
        )

    # ---------------- STAGE 2: Smart Messy-CSV Mapper ----------------- #
    ai_hint = _try_online_llm_header_mapper(headers, rows[:5])
    parser_used: Literal["AI_MAPPER", "HEURISTIC_MAPPER"] = "HEURISTIC_MAPPER"

    ledger_map = _match_header_role(headers, LEDGER_COL_SYNONYMS)
    summary_map = _match_header_role(headers, SUMMARY_COL_SYNONYMS)

    if ai_hint and isinstance(ai_hint.get("column_mapping"), dict):
        parser_used = "AI_MAPPER"
        det_fmt = ai_hint.get("detected_format", "CASHFLOW_LEDGER")
        raw_ai_map = {str(k): str(v) for k, v in ai_hint["column_mapping"].items() if str(v) in headers}
        if det_fmt == "SUMMARY_SHEET" and {"account_key", "amount_val"}.issubset(raw_ai_map.keys()):
            summary_map = {**summary_map, **raw_ai_map}
            is_ledger = False
        else:
            ledger_map = {**ledger_map, **raw_ai_map}
            is_ledger = True
    else:
        # Decide format deterministically: ledger has inflow/outflow or date+balance across multiple rows
        has_ledger_signals = ("inflow" in ledger_map and "outflow" in ledger_map) or (
            "date" in ledger_map and ("balance" in ledger_map or "outflow" in ledger_map)
        )
        is_ledger = has_ledger_signals

    if is_ledger:
        if not ("inflow" in ledger_map or "outflow" in ledger_map or "balance" in ledger_map):
            raise ValueError(
                f"Could not map messy CSV columns {headers} to cashflow or summary fields. Download the CSV Template for reference."
            )
        prof, notes, conf = _extract_from_cashflow_ledger(rows, ledger_map)
        mapped_cols = set(ledger_map.values())
        unmapped = [h for h in headers if h not in mapped_cols]
        human_col_map = {v: k for k, v in ledger_map.items()}
        return CsvUploadAnalysisResult(
            status="NEEDS_CONFIRMATION",
            parser_used=parser_used,
            detected_format="CASHFLOW_LEDGER",
            column_mapping=human_col_map,
            derived_metrics_notes=notes,
            extracted_profile=prof,
            confidence=conf,
            unmapped_columns=unmapped,
            warnings=["Messy cashflow ledger mapped — review and confirm derived metrics before updating waterfall."],
        )

    # Otherwise Summary Sheet (Account / Value pairs)
    if not {"account_key", "amount_val"}.issubset(summary_map.keys()) and len(headers) >= 2:
        # Positional fallback for 2-column summary exports
        summary_map.setdefault("account_key", headers[0])
        summary_map.setdefault("amount_val", headers[1])

    if not {"account_key", "amount_val"}.issubset(summary_map.keys()):
        raise ValueError(
            f"CSV missing required columns and could not be mapped as a summary sheet ({headers})."
        )

    prof, notes, conf = _extract_from_summary_sheet(rows, summary_map)
    if prof.liquid_cash_idr <= 0 and len(rows) <= 2:
        raise ValueError(
            f"CSV missing required columns: {sorted(REQUIRED_CSV_COLUMNS - lower_headers)}"
        )
    mapped_cols = set(summary_map.values())
    unmapped = [h for h in headers if h not in mapped_cols]
    human_col_map = {v: k for k, v in summary_map.items()}
    return CsvUploadAnalysisResult(
        status="NEEDS_CONFIRMATION",
        parser_used=parser_used,
        detected_format="SUMMARY_SHEET",
        column_mapping=human_col_map,
        derived_metrics_notes=notes,
        extracted_profile=prof,
        confidence=conf,
        unmapped_columns=unmapped,
        warnings=["Summary balance sheet mapped — review and confirm extracted numbers before applying."],
    )
