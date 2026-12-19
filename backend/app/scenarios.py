"""
Deterministic Demo Scenario Injector & UMKM CSV Parser.

Provides:
1. 3 deterministic UMKM competition presets from ``fixtures/scenarios.json``:
   - ``preset_1_roastery_hedge``: Import-Heavy Coffee Roastery -> Proactive Hedge HITL Proposal
   - ``preset_2_equipment_recall``: Urgent Rp20M+ Equipment Failure -> RUNWAY_BREACH + Emergency Recall
   - ``preset_3_calm_hold``: Calm Market Week -> Friction-Aware HOLD Decision
2. Strict 5-field UMKM CSV parser/validator for ``POST /api/umkm/upload-csv``.
"""
from __future__ import annotations

import csv
import io
from typing import Any, Optional

from pydantic import BaseModel

from app.config import (
    MACRO_CACHE_PATH,
    MACRO_FIXTURE_PATH,
    PORTFOLIO_PATH,
    PRICE_CACHE_PATH,
    SCENARIOS_FIXTURE_PATH,
    UMKM_PROFILE_PATH,
)
from app.models import Portfolio, UMKMProfile, utc_now_iso
from app.portfolio_manager import _atomic_write_json, _load_json


class ScenarioMeta(BaseModel):
    scenario_id: str
    title: str
    subtitle: str
    badge: str
    expected_outcome: str
    description: str
    umkm_profile: UMKMProfile


REQUIRED_CSV_COLUMNS = {
    "liquid_cash_idr",
    "monthly_opex_idr",
    "payables_30d_idr",
    "revenue_stddev_idr",
    "imported_cogs_pct",
}


def list_scenarios() -> list[ScenarioMeta]:
    raw = _load_json(SCENARIOS_FIXTURE_PATH, {})
    out: list[ScenarioMeta] = []
    for sc in raw.get("scenarios", []):
        out.append(
            ScenarioMeta(
                scenario_id=sc["scenario_id"],
                title=sc["title"],
                subtitle=sc["subtitle"],
                badge=sc["badge"],
                expected_outcome=sc["expected_outcome"],
                description=sc["description"],
                umkm_profile=UMKMProfile.model_validate(sc["umkm_profile"]),
            )
        )
    return out


def get_scenario_payload(scenario_id: str) -> dict[str, Any]:
    raw = _load_json(SCENARIOS_FIXTURE_PATH, {})
    for sc in raw.get("scenarios", []):
        if sc["scenario_id"] == scenario_id:
            return sc
    valid = [s["scenario_id"] for s in raw.get("scenarios", [])]
    raise KeyError(f"Unknown scenario_id '{scenario_id}'. Valid scenarios: {valid}")


def apply_scenario_to_runtime(
    scenario_id: str,
    *,
    storage: Optional[Any] = None,
    price_cache_path=PRICE_CACHE_PATH,
    macro_cache_path=MACRO_CACHE_PATH,
) -> tuple[UMKMProfile, Portfolio]:
    """
    Atomically inject a synthetic UMKM preset (profile, portfolio, prices, macro overrides)
    into the active runtime storage & offline caches.
    """
    sc = get_scenario_payload(scenario_id)
    now = utc_now_iso()
    profile = UMKMProfile.model_validate({**sc["umkm_profile"], "updated_at": now})
    portfolio = Portfolio.model_validate(sc["portfolio"])

    # Write price snapshot into runtime price cache
    prices_cache = {
        sym: {"price": float(px), "fetched_at": now, "source": "mock"}
        for sym, px in sc.get("prices", {}).items()
    }
    _atomic_write_json(price_cache_path, prices_cache)

    # Merge base macro fixture + scenario macro_overrides into runtime macro cache
    base_macro = _load_json(MACRO_FIXTURE_PATH, {})
    merged_macro = dict(base_macro)
    for key, val in sc.get("macro_overrides", {}).items():
        prev_url = base_macro.get(key, {}).get("source_url")
        merged_macro[key] = {
            "value": val,
            "fetched_at": now,
            "source_url": prev_url,
        }
    _atomic_write_json(macro_cache_path, merged_macro)

    if storage is not None:
        storage.save_umkm_profile(profile)
        storage.save_portfolio(portfolio)
    else:
        _atomic_write_json(UMKM_PROFILE_PATH, profile.model_dump(mode="json"))
        _atomic_write_json(PORTFOLIO_PATH, portfolio.model_dump(mode="json", exclude_none=True))

    return profile, portfolio


def parse_umkm_csv(csv_content: str | bytes, existing_profile_id: str = "umkm-csv-upload") -> UMKMProfile:
    """
    Strictly parse and validate a 1-row UMKM working-capital CSV upload.
    """
    if isinstance(csv_content, bytes):
        text = csv_content.decode("utf-8-sig")
    else:
        text = csv_content.lstrip("\ufeff")

    reader = csv.DictReader(io.StringIO(text.strip()))
    if not reader.fieldnames:
        raise ValueError("Uploaded CSV is empty or missing a header row.")

    normalized_headers = {h.strip().lower() for h in reader.fieldnames if h}
    missing = REQUIRED_CSV_COLUMNS - normalized_headers
    if missing:
        raise ValueError(f"CSV missing required columns: {sorted(missing)}")

    rows = list(reader)
    if not rows:
        raise ValueError("CSV contains headers but zero UMKM data rows.")
    if len(rows) > 1:
        raise ValueError(f"CSV must contain exactly 1 UMKM profile row, got {len(rows)} rows.")

    clean_row = {k.strip().lower(): (v.strip() if isinstance(v, str) else v) for k, v in rows[0].items() if k}

    def _num(col: str) -> float:
        raw_val = clean_row.get(col, "")
        if raw_val in ("", None):
            raise ValueError(f"Column '{col}' cannot be empty.")
        # Allow formatted numbers like "210_000_000" or "210000000"
        cleaned = str(raw_val).replace("_", "").replace(",", "")
        try:
            return float(cleaned)
        except ValueError as exc:
            raise ValueError(f"Column '{col}' must be numeric, got '{raw_val}'.") from exc

    payload: dict[str, Any] = {
        "profile_id": clean_row.get("profile_id") or existing_profile_id,
        "business_name": clean_row.get("business_name") or "Uploaded UMKM Profile",
        "sector": clean_row.get("sector") or "Indonesian SME / General Commerce",
        "liquid_cash_idr": _num("liquid_cash_idr"),
        "monthly_opex_idr": _num("monthly_opex_idr"),
        "payables_30d_idr": _num("payables_30d_idr"),
        "revenue_stddev_idr": _num("revenue_stddev_idr"),
        "imported_cogs_pct": _num("imported_cogs_pct"),
        "updated_at": utc_now_iso(),
    }
    for optional_col in ("target_runway_months", "volatility_buffer_k", "cash_sweep_months", "max_crypto_pct_bucket3"):
        if clean_row.get(optional_col) not in (None, ""):
            payload[optional_col] = _num(optional_col)

    return UMKMProfile.model_validate(payload)
