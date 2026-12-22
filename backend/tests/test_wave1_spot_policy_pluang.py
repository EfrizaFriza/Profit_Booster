from app.config import ASSET_REGISTRY, AssetClass, BrokerProfile, Bucket
from app.friction import calculate_net_execution, get_fx_conversion_fee_pct
from app.models import (
    AllocationPlan,
    Holding,
    MacroRegime,
    Portfolio,
    PositionValuation,
    UMKMProfile,
    Valuation,
)
from app.rebalancer import compute_bracket_and_limit_levels, generate_rebalance_outcome
from app.solvency import assess_solvency
from app.spot_policy import compute_spot_policy


def test_spot_policy_recheck_days_scaling():
    p1 = compute_spot_policy(1)
    p7 = compute_spot_policy(7)
    p30 = compute_spot_policy(30)
    assert p1.leverage_multiplier == 1.0 and not p1.allow_auto_leverage
    assert p1.prefer_market_entry is True and p1.ev_friction_multiplier == 3.0
    assert p7.prefer_market_entry is False and p7.no_trade_band_pct == 0.02
    assert p30.crypto_cap_scale == 0.60 and p30.no_trade_band_pct == 0.05


def test_pluang_2026_us_etf_fees_and_fx():
    buy = calculate_net_execution(
        "BUY", AssetClass.US_EQUITY, 100.0, gross_cash=1000.0, broker_profile=BrokerProfile.PLUANG
    )
    assert buy.tax_ppn_usd > 0 and buy.fee_usd > 3.30
    sell = calculate_net_execution(
        "SELL", AssetClass.US_EQUITY, 100.0, units=2.0, broker_profile=BrokerProfile.PLUANG
    )
    assert sell.fee_usd > 0.70
    assert abs(get_fx_conversion_fee_pct(BrokerProfile.PLUANG) - 0.002775) < 1e-6


def test_percentage_atr_and_short_horizon_market_order():
    m1 = compute_bracket_and_limit_levels(
        action="BUY", ticker="BTC", quote=47000.0, units=0.01, registry=ASSET_REGISTRY, recheck_days=1
    )
    assert m1["order_type"] == "MARKET"
    assert m1["limit_price"] is None
    assert m1["atr_14_used"] < 1600.0
    assert m1["stop_loss_price"] < 47000.0 < m1["take_profit_price"]


def test_no_ghost_holds_and_pluang_fractional_buy():
    fx = 18400.0
    profile = UMKMProfile(
        liquid_cash_idr=210_000_000.0,
        monthly_opex_idr=45_000_000.0,
        payables_30d_idr=20_000_000.0,
        revenue_stddev_idr=10_000_000.0,
        imported_cogs_pct=60.0,
        recheck_days=7,
    )
    port = Portfolio(cash_usd=200.0, cash_idr=0.0, holdings={"GLD": Holding(units=1.0, avg_cost=330.0)})
    prices = {k: v["mock_price_usd"] for k, v in ASSET_REGISTRY.items()}
    prices["IDR=X"] = fx
    gld_px = prices["GLD"]

    pos = PositionValuation(
        ticker="GLD",
        asset_class=AssetClass.US_EQUITY,
        units=1.0,
        avg_cost=330.0,
        price=gld_px,
        price_source="mock",
        market_value=gld_px,
        market_value_idr=gld_px * fx,
        cost_basis=330.0,
        unrealized_pnl=gld_px - 330.0,
        unrealized_pnl_pct=(gld_px - 330.0) / 330.0 * 100.0,
        weight_pct=gld_px / (gld_px + 200.0) * 100.0,
    )
    val = Valuation(
        positions=[pos],
        cash_usd=200.0,
        cash_idr=0.0,
        usdidr=fx,
        cash_idr_in_usd=0.0,
        holdings_value=gld_px,
        holdings_value_idr=gld_px * fx,
        total_value=gld_px + 200.0,
        total_value_idr=(gld_px + 200.0) * fx,
        investable_value=gld_px + 200.0,
        cash_drag_pct=200.0 / (gld_px + 200.0) * 100.0,
        total_cost_basis=330.0,
        total_unrealized_pnl=gld_px - 330.0,
        total_unrealized_pnl_pct=(gld_px - 330.0) / 330.0 * 100.0,
        realized_pnl_total=0.0,
    )
    sol = assess_solvency(profile, port, val, usd_idr_rate=fx)
    plan = AllocationPlan(
        macro_regime=MacroRegime.INFLATIONARY_SHOCK,
        conviction_score=0.85,
        target_allocations={Bucket.HEDGE: 30.0, Bucket.GOLD: 30.0, Bucket.USD_HEDGE: 30.0},
        cash_reserve_pct=10.0,
        bucket_2_share_pct=30.0,
        bucket_3_share_pct=70.0,
        crypto_cap_usd=sol.crypto_cap_usd,
        crypto_cap_pct_of_deployable=10.0,
        rationale="High inflation and Rupiah weakness favor T-bills, gold, and USD. Bucket 1 remains locked in IDR.",
    )
    out = generate_rebalance_outcome(
        profile, sol, val, plan, ASSET_REGISTRY, prices, broker_profile=BrokerProfile.PLUANG, recheck_days=7
    )
    for ins in out.instructions:
        if ins.action == "HOLD":
            assert ins.units > 0
    assert out.mode == "PROACTIVE_HEDGE"
