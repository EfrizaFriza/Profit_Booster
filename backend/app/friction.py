"""
Friction & Tax Engine (PMK No. 50 Tahun 2025 + Multi-Broker Fee Profiles).

Upgraded from Profit Booster v1.0:
- Implements Indonesian PMK No. 50 Tahun 2025 (effective August 1, 2025):
  * 0.00% PPN on crypto purchases (crypto exempt as financial instrument)
  * 0.21% PPh Pasal 22 Final on domestic exchange crypto sales/swaps
- Supports parameterized broker profiles: PLUANG, INDODAX, ALPACA_PAPER, MOCK, MANUAL_TICKET.
- Itemizes every trade into:
  * Spread cost vs. mid price
  * Indonesian PPN / VAT on brokerage fee
  * Indonesian PPh Pasal 22 Final
  * Exchange / broker platform & regulatory fees
"""
from __future__ import annotations

from typing import Optional, Union

from app.config import (
    BROKER_FEE_SCHEDULES,
    AssetClass,
    BrokerProfile,
    FeeComponentSchedule,
    Side,
    get_runtime_settings,
)
from app.models import ExecutionResult


def resolve_fee_schedule(
    asset_class: Union[AssetClass, str],
    side: Union[Side, str],
    broker_profile: Optional[Union[BrokerProfile, str]] = None,
) -> tuple[BrokerProfile, FeeComponentSchedule]:
    """Return the active FeeComponentSchedule for (broker_profile, asset_class, side)."""
    ac = AssetClass(asset_class)
    sd = Side(side)
    if broker_profile is None:
        prof = get_runtime_settings().broker_fee_profile
    elif isinstance(broker_profile, BrokerProfile):
        prof = broker_profile
    else:
        prof = BrokerProfile(str(broker_profile).strip().upper())
    schedule = BROKER_FEE_SCHEDULES[prof][ac][sd]
    return prof, schedule


def spread_adjusted_price(
    mid_price: float,
    side: Union[Side, str],
    asset_class: Union[AssetClass, str] = AssetClass.US_EQUITY,
    broker_profile: Optional[Union[BrokerProfile, str]] = None,
) -> float:
    """Apply the profile-specific bid/ask spread penalty against the trader."""
    sd = Side(side)
    if mid_price <= 0:
        raise ValueError(f"mid_price must be positive, got {mid_price}")
    _, schedule = resolve_fee_schedule(asset_class, sd, broker_profile)
    sp = schedule.spread_pct
    return mid_price * (1.0 + sp) if sd is Side.BUY else mid_price * (1.0 - sp)


def calculate_net_execution(
    side: Union[Side, str],
    asset_class: Union[AssetClass, str],
    mid_price: float,
    *,
    gross_cash: Optional[float] = None,
    units: Optional[float] = None,
    broker_profile: Optional[Union[BrokerProfile, str]] = None,
) -> ExecutionResult:
    """
    Compute deterministic net trade outcome after spread, PMK 50/2025 taxes, and broker fees.

    BUY  requires ``gross_cash`` (USD spent) -> returns net units received + itemized fees.
    SELL requires ``units`` (quantity sold)  -> returns net USD cash received + itemized fees.
    """
    sd = Side(side)
    ac = AssetClass(asset_class)
    prof, sched = resolve_fee_schedule(ac, sd, broker_profile)
    exec_price = spread_adjusted_price(mid_price, sd, ac, prof)
    total_fee_rate = sched.total_fee_pct

    if sd is Side.BUY:
        if gross_cash is None or units is not None:
            raise ValueError("BUY requires gross_cash (and not units)")
        if gross_cash < 0:
            raise ValueError(f"gross_cash must be >= 0, got {gross_cash}")

        buy_mult = 1.0 + total_fee_rate
        net_units = (gross_cash / (exec_price * buy_mult)) if gross_cash > 0 else 0.0
        value_at_exec = net_units * exec_price
        fee_total = max(0.0, gross_cash - value_at_exec)
        spread_cost = max(0.0, net_units * (exec_price - mid_price))

        # Itemize fee_total across PPN, PPh, and platform+regulatory fees proportionally
        tax_ppn = value_at_exec * sched.tax_ppn_pct
        tax_pph = value_at_exec * sched.tax_pph_pct
        exch_fee = max(0.0, fee_total - tax_ppn - tax_pph)

        return ExecutionResult(
            side="BUY",
            asset_class=ac,
            broker_profile=prof.value,
            mid_price=mid_price,
            exec_price=exec_price,
            units=net_units,
            gross_value=gross_cash,
            fee_usd=fee_total,
            tax_ppn_usd=tax_ppn,
            tax_pph_usd=tax_pph,
            exchange_fee_usd=exch_fee,
            spread_cost_usd=spread_cost,
            net_value=value_at_exec,
            tax_regime_note=sched.regime_note,
        )

    # SELL
    if units is None or gross_cash is not None:
        raise ValueError("SELL requires units (and not gross_cash)")
    if units < 0:
        raise ValueError(f"units must be >= 0, got {units}")

    sell_mult = max(0.0, 1.0 - total_fee_rate)
    gross = units * exec_price
    net_cash = gross * sell_mult
    fee_total = max(0.0, gross - net_cash)
    spread_cost = max(0.0, units * (mid_price - exec_price))

    tax_ppn = gross * sched.tax_ppn_pct
    tax_pph = gross * sched.tax_pph_pct
    exch_fee = max(0.0, fee_total - tax_ppn - tax_pph)

    return ExecutionResult(
        side="SELL",
        asset_class=ac,
        broker_profile=prof.value,
        mid_price=mid_price,
        exec_price=exec_price,
        units=units,
        gross_value=gross,
        fee_usd=fee_total,
        tax_ppn_usd=tax_ppn,
        tax_pph_usd=tax_pph,
        exchange_fee_usd=exch_fee,
        spread_cost_usd=spread_cost,
        net_value=net_cash,
        tax_regime_note=sched.regime_note,
    )


def one_way_liquidation_friction_pct(
    asset_class: Union[AssetClass, str],
    broker_profile: Optional[Union[BrokerProfile, str]] = None,
) -> float:
    """
    Total percentage lost vs. mid_price when liquidating $100 of an asset (spread + sell tax + sell fee).
    Used by Emergency Runway Recall to liquidate lowest-friction positions first.
    """
    ac = AssetClass(asset_class)
    sell = calculate_net_execution(Side.SELL, ac, 100.0, units=1.0, broker_profile=broker_profile)
    return max(0.0, (1.0 - sell.net_value / 100.0) * 100.0)


def round_trip_cost_pct(
    asset_class: Union[AssetClass, str],
    broker_profile: Optional[Union[BrokerProfile, str]] = None,
) -> float:
    """Total % lost on an immediate buy-then-sell (spread + PMK 50/2025 taxes + broker fees)."""
    ac = AssetClass(asset_class)
    buy = calculate_net_execution(Side.BUY, ac, 100.0, gross_cash=100.0, broker_profile=broker_profile)
    sell = calculate_net_execution(Side.SELL, ac, 100.0, units=buy.units, broker_profile=broker_profile)
    return max(0.0, (1.0 - sell.net_value / 100.0) * 100.0)
