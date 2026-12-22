"""Phase 1 unit tests: config, PMK 50/2025 friction schedules, Pydantic v2 models, and fixtures."""
from __future__ import annotations

import json
from datetime import date

import pytest

from app.config import (
    FIXTURES_DIR,
    FOMC_DECISION_DATES,
    FOMC_SCHEDULE,
    MACRO_FIXTURE_PATH,
    PRICES_FIXTURE_PATH,
    SCENARIOS_FIXTURE_PATH,
    AssetClass,
    BrokerProfile,
    Side,
    get_runtime_settings,
)
from app.friction import (
    calculate_net_execution,
    one_way_liquidation_friction_pct,
    round_trip_cost_pct,
)
from app.models import Portfolio, UMKMProfile


def test_runtime_defaults_are_offline_safe(monkeypatch):
    monkeypatch.delenv("OFFLINE_MODE", raising=False)
    monkeypatch.delenv("EXECUTION_MODE", raising=False)
    monkeypatch.delenv("STORAGE_MODE", raising=False)
    monkeypatch.delenv("AGENT_MODE", raising=False)
    cfg = get_runtime_settings()
    assert cfg.offline_mode is True
    assert cfg.execution_mode.value == "MOCK"
    assert cfg.storage_mode.value == "JSON"
    assert cfg.agent_mode.value == "AUTO"


def test_2027_fomc_schedule_marks_october_strategy_session():
    oct_entry = [m for m in FOMC_SCHEDULE if m.meeting_date == date(2027, 10, 27)]
    assert len(oct_entry) == 1
    assert oct_entry[0].rate_decision is False
    assert date(2027, 10, 27) not in FOMC_DECISION_DATES
    assert date(2027, 1, 27) in FOMC_DECISION_DATES
    assert date(2027, 11, 17) in FOMC_DECISION_DATES
    # No December 2027 FOMC meeting per tentative 2027 calendar
    assert not any(d.year == 2027 and d.month == 12 for d in FOMC_DECISION_DATES)


def test_pmk_50_2025_crypto_taxes():
    # Crypto BUY under PMK 50/2025: 0% PPN
    buy = calculate_net_execution(
        Side.BUY, AssetClass.CRYPTO, 80000.0, gross_cash=1000.0, broker_profile=BrokerProfile.PLUANG
    )
    assert buy.tax_ppn_usd == 0.0
    assert buy.tax_pph_usd == 0.0
    assert buy.exchange_fee_usd > 0.0
    assert buy.exec_price == pytest.approx(80000.0 * 1.002)

    # Crypto SELL under PMK 50/2025: 0.21% PPh Pasal 22 Final
    sell = calculate_net_execution(
        Side.SELL, AssetClass.CRYPTO, 60000.0, units=0.01, broker_profile=BrokerProfile.PLUANG
    )
    expected_exec = 60000.0 * 0.998  # 59880.0
    expected_gross = 0.01 * expected_exec  # 598.80
    assert sell.exec_price == pytest.approx(expected_exec)
    assert sell.gross_value == pytest.approx(expected_gross)
    assert sell.tax_ppn_usd == 0.0
    assert sell.tax_pph_usd == pytest.approx(expected_gross * 0.0021)


def test_pluang_us_equity_and_rdpu_friction():
    eq_buy = calculate_net_execution(
        Side.BUY, AssetClass.US_EQUITY, 100.0, gross_cash=1000.0, broker_profile=BrokerProfile.PLUANG
    )
    # Verified 2026 Pluang US ETF buy: 0.30% comm + $0.10 JFX/KBI cap + cent-rounded 11% VAT ($0.34)
    assert eq_buy.exec_price == pytest.approx(100.2)
    assert eq_buy.tax_ppn_usd == pytest.approx(0.34, abs=0.01)
    assert eq_buy.fee_usd == pytest.approx(3.4297, abs=0.01)
    assert eq_buy.units == pytest.approx((1000.0 - eq_buy.fee_usd) / 100.2)

    # Indonesian RDPU money market mutual fund: 0% fee and 0% spread
    rdpu_sell = calculate_net_execution(
        Side.SELL, AssetClass.MUTUAL_FUND, 1.0, units=500.0, broker_profile=BrokerProfile.PLUANG
    )
    assert rdpu_sell.fee_usd == 0.0
    assert rdpu_sell.spread_cost_usd == 0.0
    assert rdpu_sell.net_value == pytest.approx(500.0)
    assert one_way_liquidation_friction_pct(AssetClass.MUTUAL_FUND, BrokerProfile.PLUANG) == 0.0
    assert round_trip_cost_pct(AssetClass.US_EQUITY, BrokerProfile.ALPACA_PAPER) < round_trip_cost_pct(
        AssetClass.US_EQUITY, BrokerProfile.PLUANG
    )


def test_synthetic_fixtures_validate_cleanly():
    assert FIXTURES_DIR.exists()
    scenarios_raw = json.loads(SCENARIOS_FIXTURE_PATH.read_text(encoding="utf-8"))
    assert len(scenarios_raw["scenarios"]) == 3
    for sc in scenarios_raw["scenarios"]:
        prof = UMKMProfile.model_validate(sc["umkm_profile"])
        port = Portfolio.model_validate(sc["portfolio"])
        assert prof.monthly_opex_idr > 0
        assert port.cash_usd >= 0

    prices_raw = json.loads(PRICES_FIXTURE_PATH.read_text(encoding="utf-8"))
    assert "IDR=X" in prices_raw
    assert "SGOV" in prices_raw
    assert "UUP" in prices_raw

    macro_raw = json.loads(MACRO_FIXTURE_PATH.read_text(encoding="utf-8"))
    assert "bps_cpi_id" in macro_raw
    assert "bi_jisdor" in macro_raw
    assert "econ_calendar" in macro_raw
