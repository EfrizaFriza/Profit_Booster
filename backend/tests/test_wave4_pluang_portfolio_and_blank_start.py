from fastapi.testclient import TestClient

from app.api import AppContext, create_app
from app.config import AssetClass, BrokerProfile
from app.friction import calculate_net_execution


def test_idx_and_digital_gold_pluang_2026_fees():
    idx_buy = calculate_net_execution(
        "BUY", AssetClass.IDX_EQUITY, 0.54, gross_cash=100.0, broker_profile=BrokerProfile.PLUANG
    )
    idx_sell = calculate_net_execution(
        "SELL", AssetClass.IDX_EQUITY, 0.54, units=100.0, broker_profile=BrokerProfile.PLUANG
    )
    # 0.15% all-in buy, 0.25% all-in sell (incl. 0.10% PPh Final)
    assert abs((idx_buy.fee_usd / idx_buy.net_value) - 0.0015) < 1e-4
    assert abs((idx_sell.fee_usd / idx_sell.gross_value) - 0.0025) < 1e-4
    assert idx_sell.tax_pph_usd > 0

    gold_buy = calculate_net_execution(
        "BUY", AssetClass.DIGITAL_GOLD, 90.0, gross_cash=100.0, broker_profile=BrokerProfile.PLUANG
    )
    gold_sell = calculate_net_execution(
        "SELL", AssetClass.DIGITAL_GOLD, 90.0, units=1.0, broker_profile=BrokerProfile.PLUANG
    )
    assert gold_buy.fee_usd > 0 and gold_buy.spread_cost_usd > 0
    assert gold_sell.fee_usd == 0.0 and gold_sell.spread_cost_usd > 0


def test_blank_new_user_and_universal_pluang_holdings_editor(tmp_path, monkeypatch):
    monkeypatch.setenv("OFFLINE_MODE", "true")
    monkeypatch.setenv("STORAGE_MODE", "JSON")
    monkeypatch.setenv("AGENT_MODE", "RULE")
    monkeypatch.setenv("EXECUTION_MODE", "MANUAL_TICKET")

    ctx = AppContext(
        data_dir=tmp_path / "data",
        price_cache_path=tmp_path / "prices.json",
        macro_cache_path=tmp_path / "macro.json",
    )
    client = TestClient(create_app(ctx))
    headers = {"X-Session-ID": "fresh_merchant_01"}

    # Brand-new user starts completely blank (no Kopi Nusantara prefill)
    p0 = client.get("/api/umkm/profile", headers=headers).json()
    assert p0["initialized"] is False and p0["profile"] is None

    # Leveraged derivative ticker must be rejected
    bad = client.put(
        "/api/portfolio",
        json={"cash_usd": 100.0, "holdings": [{"ticker": "BTC-PERP", "asset_class": "CRYPTO", "input_mode": "VALUE", "value_amount": 500, "value_currency": "USD"}]},
        headers=headers,
    )
    assert bad.status_code == 400

    # Save Broker USD cash + non-ETF Pluang holdings (SOL crypto, BBCA IDX, PLUANG_GOLD)
    saved = client.put(
        "/api/portfolio",
        json={
            "cash_usd": 350.0,
            "holdings": [
                {"ticker": "SOL", "asset_class": "CRYPTO", "input_mode": "VALUE", "value_amount": 18_400_000, "value_currency": "IDR"},
                {"ticker": "BBCA", "asset_class": "IDX_EQUITY", "input_mode": "UNITS", "units": 200, "avg_cost_usd": 0.54},
                {"ticker": "PLUANG_GOLD", "asset_class": "DIGITAL_GOLD", "input_mode": "VALUE", "value_amount": 15_000_000, "value_currency": "IDR"},
            ],
        },
        headers=headers,
    )
    assert saved.status_code == 200
    port = saved.json()["portfolio"]
    assert port["cash_usd"] == 350.0
    assert set(port["holdings"].keys()) == {"SOL", "BBCA", "PLUANG_GOLD"}

    # Save UMKM profile & run agent: SOL should be caught by crypto cap & trimmed via Manual Ticket!
    prof = client.put(
        "/api/umkm/profile",
        json={
            "business_name": "CV Maju Jaya",
            "sector": "Trading",
            "input_mode": "SIMPLE",
            "liquid_cash_idr": 220_000_000,
            "monthly_opex_idr": 45_000_000,
            "payables_30d_idr": 20_000_000,
            "revenue_stddev_idr": 10_000_000,
            "imported_cogs_pct": 50,
            "recheck_days": 7,
        },
        headers=headers,
    )
    assert prof.status_code == 200
    run_res = client.post("/api/agent/run", json={"recheck_days": 7}, headers=headers)
    assert run_res.status_code == 200
    prop = run_res.json()["proposal"]
    # Approve executes cleanly with zero quote errors on custom Pluang holdings
    app_res = client.post(f"/api/proposals/{prop['proposal_id']}/approve", headers=headers)
    assert app_res.status_code == 200
    assert app_res.json()["proposal"]["status"] == "EXECUTED"
