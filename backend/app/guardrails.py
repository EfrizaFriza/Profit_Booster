"""
Human-in-the-Loop (HITL) Execution Guardrails.

Enforces three non-negotiable safety invariants prior to committing any broker order:
1. Proposal TTL Check (default 10 minutes) -> auto-transitions stale proposals to EXPIRED.
2. Idempotency Guard (`proposal_id`) -> repeated Approve calls return existing receipts without
   re-submitting duplicate orders.
3. Pre-Commit Drift & Solvency Re-Check -> re-fetches live/mock prices and UMKM liquid IDR cash
   at the exact moment of human approval; aborts safely (`ABORTED_DRIFT` or `ABORTED_SOLVENCY`)
   if any traded symbol drifted > `max_slippage_pct` (default 1.0%) or if operational cash fell
   below the Bucket 1 Runway Firewall.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
import math
from typing import Optional

from app.config import ASSET_REGISTRY, MAX_SLIPPAGE_PCT, PROPOSAL_TTL_SECONDS
from app.models import ExecutionProposal, Portfolio, ProposalStatus, TradeInstruction, UMKMProfile
from app.solvency import compute_profile_bucket_1_floor_idr


def validate_bracket_and_leverage_invariants(
    instructions: list[TradeInstruction],
) -> tuple[bool, list[str], Optional[str]]:
    """
    Verify institutional execution invariants on every staged or committed instruction:
    1. ``leverage_used == 1.0`` (1:1 cash-only, zero margin/leverage).
    2. Every bracket or synthetic-guardrail order satisfies ``stop_loss_price < limit_price < take_profit_price``.
    3. Native ``BRACKET`` orders use whole shares (``units >= 1`` and ``units == floor(units)``) with ``extended_hours=False``.
    4. Bucket 2 cash-sweep instruments (``SGOV``, ``STIP``) never carry stop-loss legs.
    """
    notes: list[str] = []
    bracket_count = 0
    for ins in instructions:
        if ins.leverage_used != 1.0:
            err = f"Leverage violation on {ins.pluang_ticker}: leverage_used={ins.leverage_used} (must be 1.0)."
            notes.append(f"FAIL [LEVERAGE]: {err}")
            return False, notes, err

        if ins.action not in ("BUY", "SELL"):
            continue

        tier = str(ASSET_REGISTRY.get(ins.pluang_ticker.upper(), {}).get("bucket_tier", "")).upper()
        if tier == "BUCKET_2" and ins.stop_loss_price is not None:
            err = f"Bucket 2 cash sweep {ins.pluang_ticker} must never attach a stop-loss (got {ins.stop_loss_price})."
            notes.append(f"FAIL [BUCKET2_NO_SL]: {err}")
            return False, notes, err

        if ins.order_class == "BRACKET" or ins.stop_loss_price is not None or ins.take_profit_price is not None:
            entry_ref = ins.limit_price if ins.order_type == "LIMIT" else (ins.limit_price or ins.mid_price)
            if (
                entry_ref is None
                or ins.stop_loss_price is None
                or ins.take_profit_price is None
                or not (ins.stop_loss_price < entry_ref < ins.take_profit_price)
            ):
                err = (
                    f"Invalid bracket geometry on {ins.pluang_ticker}: "
                    f"SL={ins.stop_loss_price}, Entry={entry_ref}, TP={ins.take_profit_price} "
                    f"(must satisfy SL < Entry < TP)."
                )
                notes.append(f"FAIL [BRACKET_GEOMETRY]: {err}")
                return False, notes, err

            if ins.order_class == "BRACKET":
                if ins.units < 1.0 or abs(ins.units - math.floor(ins.units)) > 1e-6 or ins.extended_hours:
                    err = (
                        f"Alpaca whole-share bracket rule violated on {ins.pluang_ticker}: "
                        f"units={ins.units}, extended_hours={ins.extended_hours}."
                    )
                    notes.append(f"FAIL [BRACKET_WHOLE_SHARE]: {err}")
                    return False, notes, err
            bracket_count += 1

    notes.append(
        f"PASS [BRACKET & 1:1 LEVERAGE]: Verified 1.0x unleveraged cash invariant and SL < Limit < TP across {bracket_count} protected swing orders."
    )
    return True, notes, None


def compute_expiry_iso(created_at_iso: str, ttl_seconds: int = PROPOSAL_TTL_SECONDS) -> str:
    dt = datetime.fromisoformat(created_at_iso)
    return (dt + timedelta(seconds=ttl_seconds)).isoformat(timespec="seconds")


def is_proposal_expired(proposal: ExecutionProposal, now: Optional[datetime] = None) -> bool:
    ref = now or datetime.now().astimezone()
    expires = datetime.fromisoformat(proposal.expires_at)
    if ref.tzinfo is None and expires.tzinfo is not None:
        ref = ref.astimezone()
    return ref > expires


@dataclass
class GuardrailVerdict:
    passed: bool
    status: ProposalStatus
    reason: str
    checks: list[str] = field(default_factory=list)
    max_observed_drift_pct: float = 0.0


def verify_pre_commit_guardrails(
    proposal: ExecutionProposal,
    live_quotes: dict[str, float],
    current_profile: UMKMProfile,
    current_portfolio: Portfolio,
    max_slippage_pct: float = MAX_SLIPPAGE_PCT,
    now: Optional[datetime] = None,
) -> GuardrailVerdict:
    """
    Run atomic pre-commit safety checks right before placing broker orders.
    """
    checks: list[str] = []

    # 1. TTL Expiry Check
    if is_proposal_expired(proposal, now=now):
        msg = f"Proposal {proposal.proposal_id} expired at {proposal.expires_at} (TTL {proposal.ttl_seconds}s)."
        checks.append(f"FAIL [TTL]: {msg}")
        return GuardrailVerdict(
            passed=False,
            status=ProposalStatus.EXPIRED,
            reason=msg,
            checks=checks,
        )
    checks.append(f"PASS [TTL]: Within {proposal.ttl_seconds}s approval window (expires {proposal.expires_at}).")

    # 1b. Bracket Geometry & 1:1 No-Leverage Invariant Re-Check
    mech_ok, mech_notes, mech_err = validate_bracket_and_leverage_invariants(proposal.instructions)
    checks.extend(mech_notes)
    if not mech_ok:
        return GuardrailVerdict(
            passed=False,
            status=ProposalStatus.ABORTED_DRIFT,
            reason=mech_err or "Invalid bracket or leverage configuration",
            checks=checks,
        )

    # 2. Price Slippage Drift Re-Check on all executable instructions
    active_trades = [ins for ins in proposal.instructions if ins.action in ("BUY", "SELL")]
    max_drift = 0.0
    for ins in active_trades:
        ticker = ins.pluang_ticker.upper()
        snap_px = proposal.price_snapshots.get(ticker) or ins.mid_price
        live_px = live_quotes.get(ticker)
        if snap_px is None or snap_px <= 0 or live_px is None or live_px <= 0:
            msg = f"Pre-commit quote missing for {ticker} (snapshot={snap_px}, live={live_px})."
            checks.append(f"FAIL [QUOTE]: {msg}")
            return GuardrailVerdict(
                passed=False,
                status=ProposalStatus.ABORTED_DRIFT,
                reason=msg,
                checks=checks,
            )
        drift = abs(live_px - snap_px) / snap_px
        max_drift = max(max_drift, drift)
        if drift > max_slippage_pct + 1e-9:
            msg = (
                f"Price drift on {ticker} ({drift * 100:.2f}%) exceeds {max_slippage_pct * 100:.2f}% "
                f"guardrail limit (snapshot ${snap_px:,.4f} -> live ${live_px:,.4f})."
            )
            checks.append(f"FAIL [DRIFT]: {msg}")
            return GuardrailVerdict(
                passed=False,
                status=ProposalStatus.ABORTED_DRIFT,
                reason=msg,
                checks=checks,
                max_observed_drift_pct=round(drift * 100.0, 4),
            )
    checks.append(
        f"PASS [DRIFT]: Max price drift {max_drift * 100:.2f}% <= {max_slippage_pct * 100:.2f}% limit."
    )

    # 3. Live Solvency & Cash Sufficiency Re-Check (honoring Advanced CFO covenants, debt service & CCC)
    b1_floor_idr = compute_profile_bucket_1_floor_idr(current_profile)
    has_buys = any(ins.action == "BUY" for ins in active_trades)
    if has_buys:
        if current_profile.liquid_cash_idr + 1e-6 < b1_floor_idr:
            msg = (
                f"Live UMKM IDR cash (Rp {current_profile.liquid_cash_idr:,.0f}) fell below "
                f"Bucket 1 Runway Firewall (Rp {b1_floor_idr:,.0f}) before commit."
            )
            checks.append(f"FAIL [SOLVENCY]: {msg}")
            return GuardrailVerdict(
                passed=False,
                status=ProposalStatus.ABORTED_SOLVENCY,
                reason=msg,
                checks=checks,
                max_observed_drift_pct=round(max_drift * 100.0, 4),
            )

        # Verify total net cash outlay cannot breach Bucket 1 floor
        live_fx = live_quotes.get("IDR=X") or live_quotes.get("USDIDR") or proposal.usd_idr_snapshot
        excess_idr_usd = max(0.0, current_profile.liquid_cash_idr - b1_floor_idr) / live_fx
        sell_proceeds = sum(ins.net_value for ins in active_trades if ins.action == "SELL")
        total_buy_spend = sum(ins.total_value for ins in active_trades if ins.action == "BUY")
        total_cash_available = current_portfolio.cash_usd + excess_idr_usd + sell_proceeds
        if total_buy_spend > total_cash_available + 0.05:
            msg = (
                f"Insufficient non-runway cash for BUY orders: required ${total_buy_spend:,.2f}, "
                f"available ${total_cash_available:,.2f} without touching Bucket 1."
            )
            checks.append(f"FAIL [CASH_POOL]: {msg}")
            return GuardrailVerdict(
                passed=False,
                status=ProposalStatus.ABORTED_SOLVENCY,
                reason=msg,
                checks=checks,
                max_observed_drift_pct=round(max_drift * 100.0, 4),
            )

    checks.append(
        f"PASS [SOLVENCY]: Bucket 1 Runway Firewall (Rp {b1_floor_idr:,.0f}) verified intact."
    )
    return GuardrailVerdict(
        passed=True,
        status=ProposalStatus.EXECUTED,
        reason="All pre-commit TTL, slippage drift, and Bucket 1 solvency checks passed.",
        checks=checks,
        max_observed_drift_pct=round(max_drift * 100.0, 4),
    )
