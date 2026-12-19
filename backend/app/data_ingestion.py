"""
Macro Data Ingestion (Extended from Profit Booster v1.0).

Core US Sources (Inherited & Upgraded):
  1. FRED (fredapi)             DGS10, CPIAUCSL, DFF
  2. CFTC COT (cot_reports)     Gold & E-mini S&P 500 non-commercial positioning
  3. Federal Reserve RSS        federalreserve.gov/feeds/press_monetary.xml
  4. FedWatch proxy (yfinance)  ZQ=F 30-Day Fed Funds futures (skips rate_decision=False meetings!)

Indonesian & Calendar Sources (via adapters/macro_sources.py or built-in fixture fallback):
  5. BPS WebAPI                 Indonesian CPI / IHK YoY
  6. Bank Indonesia / JISDOR    BI Rate, JISDOR USD/IDR, BI - Fed interest differential
  7. Economic Calendar          Upcoming FOMC & BI RDG + <24h EVENT_VOLATILITY_WINDOW flag

When ``offline=True`` (default via ``OFFLINE_MODE=true``), zero outbound HTTP calls occur.
"""
from __future__ import annotations

import calendar
import contextlib
import logging
import os
import tempfile
import xml.etree.ElementTree as ET
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Optional, Sequence, Union

from app.config import (
    BI_JISDOR_SOURCE_URL,
    BPS_WEBAPI_BASE_URL,
    CFTC_COT_SOURCE_URL,
    CME_FEDWATCH_SOURCE_URL,
    CME_MONTH_CODES,
    COT_CACHE_TTL_HOURS,
    COT_CONTRACTS,
    FED_FUNDS_FUTURES_SYMBOL,
    FED_PRESS_FEED_URL,
    FOMC_SCHEDULE,
    FRED_SERIES,
    FRED_SOURCE_URL,
    HTTP_TIMEOUT_SEC,
    HTTP_USER_AGENT,
    MACRO_CACHE_PATH,
    MACRO_FIXTURE_PATH,
    FomcMeeting,
    get_runtime_settings,
)
from app.models import DataPoint, MacroCatalyst, MacroSnapshot, utc_now_iso
from app.portfolio_manager import _atomic_write_json, _load_json

log = logging.getLogger(__name__)


# --------------------------------------------------------------------------- #
# FedWatch proxy math (pure function — skips rate_decision=False sessions!)
# --------------------------------------------------------------------------- #
def _add_months(year: int, month: int, n: int) -> tuple[int, int]:
    idx = year * 12 + (month - 1) + n
    return idx // 12, idx % 12 + 1


def cme_contract_symbol(year: int, month: int) -> str:
    """Yahoo symbol for a specific 30-Day Fed Funds contract, e.g. ZQX26.CBT."""
    return f"ZQ{CME_MONTH_CODES[month - 1]}{year % 100:02d}.CBT"


def _extract_rate_decision_dates(
    fomc_dates: Sequence[Union[date, FomcMeeting]],
) -> tuple[list[date], list[str]]:
    """Filter FOMC schedule to rate-decision votes only, recording skipped strategy sessions."""
    vote_dates: list[date] = []
    skipped: list[str] = []
    for entry in fomc_dates:
        if isinstance(entry, FomcMeeting):
            if entry.rate_decision:
                vote_dates.append(entry.meeting_date)
            else:
                skipped.append(entry.meeting_date.isoformat())
        elif isinstance(entry, date):
            vote_dates.append(entry)
    return sorted(vote_dates), sorted(skipped)


def compute_fedwatch(
    contract_prices: Optional[dict[tuple[int, int], float]],
    effective_rate: Optional[float],
    today: date,
    fomc_dates: Sequence[Union[date, FomcMeeting]] = FOMC_SCHEDULE,
    step: float = 0.25,
    min_post_days: int = 7,
) -> dict[str, Any]:
    """
    Simplified CME FedWatch methodology for the NEXT rate-decision FOMC meeting.

    - Explicitly skips FomcMeeting entries where ``rate_decision=False`` (e.g. 2027-10-27).
    - Degrades gracefully with ``available=False`` / ``stale=True`` metadata rather than
      crashing when futures quotes or effective_rate are missing.
    """
    vote_dates, skipped_non_rate = _extract_rate_decision_dates(fomc_dates)
    upcoming = [d for d in vote_dates if d >= today]
    skipped_upcoming = [s for s in skipped_non_rate if s >= today.isoformat()]

    base_result: dict[str, Any] = {
        "effective_rate": round(effective_rate, 4) if effective_rate is not None else None,
        "front_month_implied_rate": None,
        "next_meeting": upcoming[0].isoformat() if upcoming else None,
        "skipped_non_rate_meetings": skipped_upcoming,
        "post_meeting_rate": None,
        "expected_change_bp": None,
        "p_cut_25bp": None,
        "p_hike_25bp": None,
        "p_pause": None,
        "available": True,
        "stale": False,
        "method": None,
    }

    if effective_rate is None or not contract_prices:
        base_result.update(
            available=False,
            stale=True,
            method="degraded: missing effective fed funds rate or ZQ=F contract quotes",
        )
        return base_result

    front_key = (today.year, today.month)
    front_price = contract_prices.get(front_key)
    if front_price is None:
        base_result.update(
            available=False,
            stale=True,
            method=f"degraded: missing front-month contract {front_key[0]}-{front_key[1]:02d}",
        )
        return base_result

    implied_front = 100.0 - front_price
    base_result["front_month_implied_rate"] = round(implied_front, 4)

    if not upcoming:
        delta = implied_front - effective_rate
        base_result["method"] = "no rate-decision FOMC date in calendar - front-month drift only"
    else:
        meeting = upcoming[0]
        base_result["next_meeting"] = meeting.isoformat()
        m_key = (meeting.year, meeting.month)
        n_days = calendar.monthrange(meeting.year, meeting.month)[1]
        d1 = meeting.day
        d2 = n_days - d1
        next_key = _add_months(meeting.year, meeting.month, 1)
        post: Optional[float] = None

        if m_key in contract_prices and d2 >= min_post_days:
            implied_m = 100.0 - contract_prices[m_key]
            post = (implied_m - effective_rate * d1 / n_days) / (d2 / n_days)
            base_result["method"] = f"day-weighted {m_key[1]:02d}/{m_key[0]} contract (d1={d1}, d2={d2}, N={n_days})"
        elif next_key in contract_prices:
            post = 100.0 - contract_prices[next_key]
            base_result["method"] = f"post-meeting {next_key[1]:02d}/{next_key[0]} contract (meeting late in month)"
        elif m_key in contract_prices and d2 > 0:
            implied_m = 100.0 - contract_prices[m_key]
            post = (implied_m - effective_rate * d1 / n_days) / (d2 / n_days)
            base_result["method"] = f"day-weighted {m_key[1]:02d}/{m_key[0]} contract (LOW PRECISION: d2={d2})"

        if post is None:
            delta = implied_front - effective_rate
            base_result["stale"] = True
            base_result["method"] = "meeting contract unavailable - front-month drift only"
        else:
            delta = post - effective_rate
            base_result["post_meeting_rate"] = round(post, 4)

    p_cut = min(max(-delta / step, 0.0), 1.0)
    p_hike = min(max(delta / step, 0.0), 1.0)
    base_result.update(
        expected_change_bp=round(delta * 100.0, 1),
        p_cut_25bp=round(p_cut, 4),
        p_hike_25bp=round(p_hike, 4),
        p_pause=round(1.0 - max(p_cut, p_hike), 4),
    )
    return base_result


# --------------------------------------------------------------------------- #
# Fed RSS parsing
# --------------------------------------------------------------------------- #
def parse_fed_press_feed(xml_text: str, limit: int = 5) -> list[dict[str, str]]:
    root = ET.fromstring(xml_text)
    items = []
    for item in root.iter("item"):
        title = (item.findtext("title") or "").strip()
        if not title:
            continue
        items.append(
            {
                "title": title,
                "date": (item.findtext("pubDate") or "").strip(),
                "link": (item.findtext("link") or "").strip(),
            }
        )
        if len(items) >= limit:
            break
    return items


@contextlib.contextmanager
def _working_dir(path: Path):
    prev = os.getcwd()
    os.chdir(path)
    try:
        yield
    finally:
        os.chdir(prev)


# --------------------------------------------------------------------------- #
# Macro Catalyst Evaluator (deterministic typed summary with source citations)
# --------------------------------------------------------------------------- #
def evaluate_macro_catalysts_from_snapshot(snapshot: MacroSnapshot) -> list[MacroCatalyst]:
    """Deterministically extract cited macro catalysts for HITL human review."""
    catalysts: list[MacroCatalyst] = []

    if snapshot.bi_jisdor.available and isinstance(snapshot.bi_jisdor.value, dict):
        bi = snapshot.bi_jisdor.value
        chg = float(bi.get("usd_idr_chg_30d_pct") or 0.0)
        jisdor = float(bi.get("jisdor_usd_idr") or 16600.0)
        spread_bp = float(bi.get("bi_fed_spread_bp") or 150.0)
        sev = "CRITICAL" if chg >= 3.0 else ("HIGH" if chg >= 1.5 else "LOW")
        catalysts.append(
            MacroCatalyst(
                code="FX_JISDOR_PRESSURE",
                title=f"USD/IDR JISDOR Rp {jisdor:,.0f} ({chg:+.2f}% 30d)",
                severity=sev,  # type: ignore[arg-type]
                summary=(
                    f"Rupiah moved {chg:+.2f}% over 30 days with BI-Fed differential at {spread_bp:.0f}bp, "
                    f"directly impacting USD-linked UMKM import COGS."
                ),
                source_name="Bank Indonesia JISDOR & BI-Rate",
                source_url=snapshot.bi_jisdor.source_url or BI_JISDOR_SOURCE_URL,
                stale=snapshot.bi_jisdor.stale,
            )
        )

    if snapshot.cpi.available and isinstance(snapshot.cpi.value, dict):
        yoy = float(snapshot.cpi.value.get("yoy_pct") or 0.0)
        sev = "HIGH" if yoy >= 3.5 else ("MEDIUM" if yoy >= 2.9 else "LOW")
        catalysts.append(
            MacroCatalyst(
                code="US_CPI_TREND",
                title=f"US CPI Inflation {yoy:.2f}% YoY",
                severity=sev,  # type: ignore[arg-type]
                summary=f"US headline CPI prints {yoy:.2f}% YoY (as of {snapshot.cpi.value.get('as_of', 'latest')}).",
                source_name="US BLS / FRED CPIAUCSL",
                source_url=snapshot.cpi.source_url or f"{FRED_SOURCE_URL}/series/CPIAUCSL",
                stale=snapshot.cpi.stale,
            )
        )

    if snapshot.bps_cpi_id.available and isinstance(snapshot.bps_cpi_id.value, dict):
        ihk = float(snapshot.bps_cpi_id.value.get("ihk_yoy_pct") or 0.0)
        vfood = float(snapshot.bps_cpi_id.value.get("volatile_food_yoy_pct") or 0.0)
        sev = "HIGH" if ihk >= 3.5 or vfood >= 5.0 else "LOW"
        catalysts.append(
            MacroCatalyst(
                code="ID_BPS_IHK",
                title=f"Indonesia IHK {ihk:.2f}% YoY (Volatile Food {vfood:.1f}%)",
                severity=sev,  # type: ignore[arg-type]
                summary=(
                    f"Domestic BPS CPI stands at {ihk:.2f}% YoY against BI's "
                    f"{snapshot.bps_cpi_id.value.get('target_band', '2.5% +/- 1%')} band."
                ),
                source_name="BPS WebAPI (Indeks Harga Konsumen)",
                source_url=snapshot.bps_cpi_id.source_url or BPS_WEBAPI_BASE_URL,
                stale=snapshot.bps_cpi_id.stale,
            )
        )

    if snapshot.treasury_10y.available and isinstance(snapshot.treasury_10y.value, dict):
        y10 = float(snapshot.treasury_10y.value.get("yield_pct") or 0.0)
        chg_bp = float(snapshot.treasury_10y.value.get("change_1m_bp") or 0.0)
        sev = "HIGH" if abs(chg_bp) >= 30 else "LOW"
        catalysts.append(
            MacroCatalyst(
                code="UST_10Y_YIELD",
                title=f"US 10Y Yield {y10:.2f}% ({chg_bp:+.0f}bp 1M)",
                severity=sev,  # type: ignore[arg-type]
                summary=f"Global dollar funding benchmark moved {chg_bp:+.0f}bp over the trailing month.",
                source_name="Federal Reserve H.15 / FRED DGS10",
                source_url=snapshot.treasury_10y.source_url or f"{FRED_SOURCE_URL}/series/DGS10",
                stale=snapshot.treasury_10y.stale,
            )
        )

    if snapshot.econ_calendar.available and isinstance(snapshot.econ_calendar.value, dict):
        cal = snapshot.econ_calendar.value
        vol_win = bool(cal.get("event_volatility_window", False))
        catalysts.append(
            MacroCatalyst(
                code="CENTRAL_BANK_CALENDAR",
                title=(
                    "EVENT VOLATILITY WINDOW (<24h to Rate Decision)"
                    if vol_win
                    else f"Next FOMC: {cal.get('next_fomc_date')} | Next BI RDG: {cal.get('next_bi_rdg_date')}"
                ),
                severity="CRITICAL" if vol_win else "LOW",
                summary=(
                    "Central bank rate decision within 24 hours — defensive risk-on dampener active."
                    if vol_win
                    else "No immediate <24h central bank decision blackout window active."
                ),
                source_name="FOMC & Bank Indonesia RDG Calendar",
                source_url=snapshot.econ_calendar.source_url or CME_FEDWATCH_SOURCE_URL,
                stale=snapshot.econ_calendar.stale,
            )
        )

    return catalysts


# --------------------------------------------------------------------------- #
# Ingestor
# --------------------------------------------------------------------------- #
class MacroDataIngestor:
    def __init__(
        self,
        fred_api_key: Optional[str] = None,
        offline: Optional[bool] = None,
        cache_path: Path = MACRO_CACHE_PATH,
        fixture_path: Path = MACRO_FIXTURE_PATH,
        today: Optional[date] = None,
        extra_adapters: Optional[list[Any]] = None,
    ):
        self.fred_api_key = fred_api_key if fred_api_key is not None else os.getenv("FRED_API_KEY")
        self.offline = get_runtime_settings().offline_mode if offline is None else bool(offline)
        self.cache_path = Path(cache_path)
        self.fixture_path = Path(fixture_path)
        self.today = today or date.today()
        fixture_data = _load_json(self.fixture_path, {})
        runtime_data = _load_json(self.cache_path, {})
        self._cache: dict = {**fixture_data, **runtime_data}
        self._fred = None
        self.extra_adapters = extra_adapters

    def _with_cache(
        self,
        key: str,
        fetch: Callable[[], Any],
        source_url: str,
        ttl_hours: Optional[float] = None,
    ) -> DataPoint:
        cached = self._cache.get(key)
        if not self.offline and ttl_hours is not None and cached and cached.get("fetched_at"):
            try:
                age = datetime.now().astimezone() - datetime.fromisoformat(cached["fetched_at"])
                if age < timedelta(hours=ttl_hours):
                    return DataPoint(
                        value=cached["value"],
                        fetched_at=cached["fetched_at"],
                        source_url=cached.get("source_url") or source_url,
                        note=f"cached < {ttl_hours:g}h",
                    )
            except ValueError:
                pass

        error: Optional[str] = None
        if self.offline:
            error = "OFFLINE_MODE=true (local snapshot)"
        else:
            try:
                value = fetch()
                now = utc_now_iso()
                self._cache[key] = {"value": value, "fetched_at": now, "source_url": source_url}
                return DataPoint(value=value, fetched_at=now, source_url=source_url)
            except Exception as exc:
                error = f"{type(exc).__name__}: {exc}"
                log.warning("Macro fetch '%s' failed: %s", key, error)

        if cached and cached.get("value") is not None:
            return DataPoint(
                value=cached["value"],
                fetched_at=cached.get("fetched_at"),
                stale=True,
                available=True,
                source_url=cached.get("source_url") or source_url,
                note=f"cached snapshot ({error})",
            )
        return DataPoint(available=False, stale=True, source_url=source_url, note=f"unavailable ({error})")

    def _save_cache(self) -> None:
        if self.offline:
            return
        try:
            _atomic_write_json(self.cache_path, self._cache)
        except OSError as exc:
            log.warning("Could not write macro cache: %s", exc)

    # ----------------------------- FRED ----------------------------------- #
    def _fred_client(self):
        if not self.fred_api_key:
            raise RuntimeError("FRED_API_KEY not set")
        if self._fred is None:
            from fredapi import Fred

            self._fred = Fred(api_key=self.fred_api_key)
        return self._fred

    def _fetch_treasury_10y(self) -> dict:
        if self.fred_api_key:
            s = self._fred_client().get_series(
                FRED_SERIES["treasury_10y"], observation_start=self.today - timedelta(days=90)
            ).dropna()
            if s.empty:
                raise ValueError("DGS10 returned no data")
            latest_date = s.index[-1]
            prior = s[s.index <= latest_date - timedelta(days=30)]
            change_bp = (float(s.iloc[-1]) - float(prior.iloc[-1])) * 100.0 if not prior.empty else None
            return {
                "yield_pct": round(float(s.iloc[-1]), 3),
                "change_1m_bp": round(change_bp, 1) if change_bp is not None else None,
                "as_of": latest_date.strftime("%Y-%m-%d"),
                "source": "FRED (DGS10)",
            }
        # Free live fallback via Yahoo Finance (^TNX quotes 10x yield, e.g. 49.9 -> 4.99%)
        import yfinance as yf

        hist = yf.Ticker("^TNX").history(period="2mo", auto_adjust=False)
        if hist is None or hist.empty:
            raise ValueError("Yahoo Finance ^TNX returned no data")
        closes = hist["Close"].dropna()
        if closes.empty:
            raise ValueError("Yahoo Finance ^TNX Close series empty")
        latest_yield = float(closes.iloc[-1]) / 10.0
        prev_idx = max(0, len(closes) - 22)
        change_bp = (latest_yield - (float(closes.iloc[prev_idx]) / 10.0)) * 100.0 if len(closes) > 1 else None
        cached_jgb = (self._cache.get("treasury_10y") or {}).get("value") or {}
        out: dict[str, Any] = {
            "yield_pct": round(latest_yield, 3),
            "change_1m_bp": round(change_bp, 1) if change_bp is not None else None,
            "as_of": closes.index[-1].strftime("%Y-%m-%d"),
            "source": "Yahoo Finance (^TNX)",
        }
        if isinstance(cached_jgb, dict) and cached_jgb.get("japan_10y_jgb_pct") is not None:
            out["japan_10y_jgb_pct"] = cached_jgb["japan_10y_jgb_pct"]
        if isinstance(cached_jgb, dict) and cached_jgb.get("usdjpy") is not None:
            out["usdjpy"] = cached_jgb["usdjpy"]
        return out

    def _fetch_cpi(self) -> dict:
        s = self._fred_client().get_series(
            FRED_SERIES["cpi"], observation_start=self.today - timedelta(days=500)
        ).dropna()
        if len(s) < 13:
            raise ValueError("CPIAUCSL: insufficient history for YoY")
        yoy = (float(s.iloc[-1]) / float(s.iloc[-13]) - 1.0) * 100.0
        mom = (float(s.iloc[-1]) / float(s.iloc[-2]) - 1.0) * 100.0
        prev_yoy = (float(s.iloc[-2]) / float(s.iloc[-14]) - 1.0) * 100.0 if len(s) >= 14 else None
        return {
            "yoy_pct": round(yoy, 2),
            "mom_pct": round(mom, 2),
            "prev_yoy_pct": round(prev_yoy, 2) if prev_yoy is not None else None,
            "index_level": round(float(s.iloc[-1]), 3),
            "as_of": s.index[-1].strftime("%Y-%m"),
        }

    def _fetch_fed_funds(self) -> dict:
        s = self._fred_client().get_series(
            FRED_SERIES["fed_funds"], observation_start=self.today - timedelta(days=30)
        ).dropna()
        if s.empty:
            raise ValueError("DFF returned no data")
        return {"effective_rate": round(float(s.iloc[-1]), 3), "as_of": s.index[-1].strftime("%Y-%m-%d")}

    # ----------------------------- CFTC COT ------------------------------- #
    def _fetch_cot(self) -> dict:
        import pandas as pd
        from cot_reports import cot_reports as cot

        frames = []
        with tempfile.TemporaryDirectory() as tmp, _working_dir(Path(tmp)):
            for year in (self.today.year, self.today.year - 1):
                try:
                    frames.append(
                        cot.cot_year(year=year, cot_report_type="legacy_fut", store_txt=False, verbose=False)
                    )
                except Exception as exc:
                    log.warning("COT download for %s failed: %s", year, exc)
        if not frames:
            raise RuntimeError("No COT data downloaded")
        df = pd.concat(frames, ignore_index=True)

        code_col = _find_col(df, ["CFTC Contract Market Code"])
        date_col = _find_col(df, ["As of Date in Form YYYY-MM-DD", "As of Date in Form YYMMDD"])
        long_col = _find_col(df, ["Noncommercial Positions-Long (All)"])
        short_col = _find_col(df, ["Noncommercial Positions-Short (All)"])
        oi_col = _find_col(df, ["Open Interest (All)"])

        df[code_col] = df[code_col].astype(str).str.strip()
        df["_date"] = pd.to_datetime(df[date_col].astype(str), errors="coerce")
        out: dict[str, Any] = {}
        for key, spec in COT_CONTRACTS.items():
            sub = df[df[code_col] == spec["code"]].dropna(subset=["_date"]).sort_values("_date")
            if sub.empty:
                out[key] = None
                continue
            sub = sub.drop_duplicates(subset="_date", keep="last")
            net = (pd.to_numeric(sub[long_col]) - pd.to_numeric(sub[short_col])).astype(float)
            latest_net = float(net.iloc[-1])
            prev_net = float(net.iloc[-2]) if len(net) > 1 else None
            window = net.iloc[-52:]
            rng = float(window.max() - window.min())
            out[key] = {
                "label": spec["label"],
                "as_of": sub["_date"].iloc[-1].strftime("%Y-%m-%d"),
                "noncommercial_net": int(latest_net),
                "wow_change": int(latest_net - prev_net) if prev_net is not None else None,
                "open_interest": int(pd.to_numeric(sub[oi_col]).iloc[-1]),
                "cot_index_52w": round((latest_net - float(window.min())) / rng * 100.0, 1) if rng > 0 else 50.0,
            }
        if all(v is None for v in out.values()):
            raise RuntimeError("COT contracts not found in report")
        return out

    # ----------------------------- Fed RSS -------------------------------- #
    def _fetch_fed_press(self) -> list[dict[str, str]]:
        import requests

        resp = requests.get(
            FED_PRESS_FEED_URL,
            timeout=HTTP_TIMEOUT_SEC,
            headers={"User-Agent": HTTP_USER_AGENT},
        )
        resp.raise_for_status()
        resp.encoding = "utf-8-sig"
        items = parse_fed_press_feed(resp.text)
        if not items:
            raise ValueError("Fed RSS feed contained no items")
        return items

    # ----------------------------- FedWatch ------------------------------- #
    def _fetch_fedwatch(self, effective_rate: Optional[float]) -> dict:
        import yfinance as yf

        if effective_rate is None:
            raise RuntimeError("effective fed funds rate (DFF) unavailable")

        def last_close(symbol: str) -> Optional[float]:
            try:
                hist = yf.Ticker(symbol).history(period="7d", interval="1d", auto_adjust=False)
                closes = hist["Close"].dropna() if hist is not None and not hist.empty else []
                return float(closes.iloc[-1]) if len(closes) else None
            except Exception as exc:
                log.debug("yfinance %s failed: %s", symbol, exc)
                return None

        front = last_close(FED_FUNDS_FUTURES_SYMBOL)
        if front is None:
            raise RuntimeError(f"{FED_FUNDS_FUTURES_SYMBOL} price unavailable")
        prices: dict[tuple[int, int], float] = {(self.today.year, self.today.month): front}
        for n in (1, 2):
            y, m = _add_months(self.today.year, self.today.month, n)
            px = last_close(cme_contract_symbol(y, m))
            if px is not None:
                prices[(y, m)] = px
        result = compute_fedwatch(prices, effective_rate, self.today, FOMC_SCHEDULE)
        result["contracts_used"] = {f"{y}-{m:02d}": round(p, 4) for (y, m), p in prices.items()}
        return result

    # ----------------------------- orchestration -------------------------- #
    def fetch_all(self) -> MacroSnapshot:
        treasury = self._with_cache(
            "treasury_10y", self._fetch_treasury_10y, f"{FRED_SOURCE_URL}/series/DGS10"
        )
        cpi = self._with_cache("cpi", self._fetch_cpi, f"{FRED_SOURCE_URL}/series/CPIAUCSL")
        fed_funds = self._with_cache("fed_funds", self._fetch_fed_funds, f"{FRED_SOURCE_URL}/series/DFF")
        cot = self._with_cache("cot", self._fetch_cot, CFTC_COT_SOURCE_URL, ttl_hours=COT_CACHE_TTL_HOURS)
        press = self._with_cache("fed_press", self._fetch_fed_press, FED_PRESS_FEED_URL)
        eff = fed_funds.value.get("effective_rate") if fed_funds.available and isinstance(fed_funds.value, dict) else None
        fedwatch = self._with_cache("fedwatch", lambda: self._fetch_fedwatch(eff), CME_FEDWATCH_SOURCE_URL)

        # Indonesian & Calendar adapters (use injected MacroSourceAdapters when available, else cached fixtures)
        if self.extra_adapters is not None:
            extra_map = {ad.key: ad.fetch(fed_funds_rate=eff) for ad in self.extra_adapters}
            bps_dp = extra_map.get("bps_cpi_id") or self._with_cache(
                "bps_cpi_id", lambda: (_ for _ in ()).throw(RuntimeError("no BPS live key")), BPS_WEBAPI_BASE_URL
            )
            bi_dp = extra_map.get("bi_jisdor") or self._with_cache(
                "bi_jisdor", lambda: (_ for _ in ()).throw(RuntimeError("no BI live feed")), BI_JISDOR_SOURCE_URL
            )
            cal_dp = extra_map.get("econ_calendar") or self._with_cache(
                "econ_calendar", lambda: (_ for _ in ()).throw(RuntimeError("no calendar adapter")), CME_FEDWATCH_SOURCE_URL
            )
        else:
            # Lazily import MacroSourceAdapters if present (Phase 3), else read from fixture cache
            try:
                from app.adapters.macro_sources import build_default_macro_adapters

                adapters = build_default_macro_adapters(offline=self.offline, cache=self._cache, today=self.today)
                extra_map = {ad.key: ad.fetch(fed_funds_rate=eff) for ad in adapters}
                bps_dp = extra_map["bps_cpi_id"]
                bi_dp = extra_map["bi_jisdor"]
                cal_dp = extra_map["econ_calendar"]
            except ImportError:
                bps_dp = self._with_cache(
                    "bps_cpi_id", lambda: (_ for _ in ()).throw(RuntimeError("offline fixture")), BPS_WEBAPI_BASE_URL
                )
                bi_dp = self._with_cache(
                    "bi_jisdor", lambda: (_ for _ in ()).throw(RuntimeError("offline fixture")), BI_JISDOR_SOURCE_URL
                )
                cal_dp = self._with_cache(
                    "econ_calendar", lambda: (_ for _ in ()).throw(RuntimeError("offline fixture")), CME_FEDWATCH_SOURCE_URL
                )

        self._save_cache()
        return MacroSnapshot(
            treasury_10y=treasury,
            cpi=cpi,
            fed_funds=fed_funds,
            cot=cot,
            fed_press=press,
            fedwatch=fedwatch,
            bps_cpi_id=bps_dp,
            bi_jisdor=bi_dp,
            econ_calendar=cal_dp,
        )


def _find_col(df, candidates: list[str]) -> str:
    for c in candidates:
        if c in df.columns:
            return c
    lowered = {col.lower().strip(): col for col in df.columns}
    for c in candidates:
        if c.lower() in lowered:
            return lowered[c.lower()]
    raise KeyError(f"None of the expected COT columns found: {candidates}")
