import React, { useEffect, useState } from 'react';
import {
  AlertTriangle,
  ArrowRight,
  CheckCircle2,
  Clock,
  Copy,
  ExternalLink,
  FileCheck2,
  History,
  RefreshCw,
  Scale,
  ShieldAlert,
  Sliders,
  XCircle,
} from 'lucide-react';
import { formatCountdown, formatIdr, formatPct, formatUsd } from '../format';
import type { AuditLogEntry, ExecutionProposal, TradeInstruction } from '../types';

interface Props {
  proposal: ExecutionProposal | null;
  auditLog: AuditLogEntry[];
  driftEnabled: boolean;
  driftPct: number;
  onToggleDrift: (enabled: boolean) => Promise<void>;
  onApprove: (proposalId: string) => Promise<void>;
  onReject: (proposalId: string, reason: string) => Promise<void>;
  onModifyCap: (proposalId: string, newCapPct: number, reason: string) => Promise<void>;
  isSubmittingAction: boolean;
  lastActionNotice: string | null;
}

function renderOrderBadge(ins: TradeInstruction, proposalMode?: string) {
  if (ins.action === 'HOLD') return null;
  if (ins.order_type === 'MARKET') {
    const isEmergency = proposalMode === 'EMERGENCY_RECALL';
    return (
      <span
        className={`text-[10px] font-bold px-2 py-0.5 rounded border ${
          isEmergency
            ? 'bg-rose-500/20 text-rose-200 border-rose-500/40'
            : 'bg-cyan-500/20 text-cyan-200 border-cyan-500/40'
        }`}
      >
        {isEmergency ? 'MARKET • EMERGENCY' : 'MARKET • SHORT HORIZON'}
      </span>
    );
  }
  if (ins.order_class === 'BRACKET') {
    return (
      <span className="text-[10px] font-bold px-2 py-0.5 rounded bg-indigo-500/25 text-indigo-200 border border-indigo-400/50">
        LIMIT BRACKET (OCO)
      </span>
    );
  }
  if (ins.bracket_mode === 'SYNTHETIC_GUARDRAIL') {
    return (
      <span className="text-[10px] font-bold px-2 py-0.5 rounded bg-violet-500/20 text-violet-200 border border-violet-400/40">
        LIMIT &bull; SYNTHETIC SL/TP
      </span>
    );
  }
  return (
    <span className="text-[10px] font-bold px-2 py-0.5 rounded bg-cyan-500/20 text-cyan-200 border border-cyan-500/40">
      LIMIT ({ins.time_in_force})
    </span>
  );
}

export const CenterHitlColumn: React.FC<Props> = ({
  proposal,
  auditLog,
  driftEnabled,
  driftPct,
  onToggleDrift,
  onApprove,
  onReject,
  onModifyCap,
  isSubmittingAction,
  lastActionNotice,
}) => {
  const [countdown, setCountdown] = useState<{
    text: string;
    secondsLeft: number;
    expired: boolean;
  }>({
    text: '10:00',
    secondsLeft: 600,
    expired: false,
  });
  const [showCapEditor, setShowCapEditor] = useState(false);
  const [customCapPct, setCustomCapPct] = useState(50);
  const [copiedTicketId, setCopiedTicketId] = useState<string | null>(null);
  const [showDriftTools, setShowDriftTools] = useState(driftEnabled);
  const [copiedBrief, setCopiedBrief] = useState(false);

  useEffect(() => {
    if (!proposal) return;
    const tick = () => setCountdown(formatCountdown(proposal.expires_at));
    tick();
    const id = window.setInterval(tick, 1000);
    return () => window.clearInterval(id);
  }, [proposal]);

  const statusBadgeStyle = (status: string) => {
    switch (status) {
      case 'PENDING_APPROVAL':
        return 'bg-amber-500/20 text-amber-300 border-amber-500/50';
      case 'EXECUTED':
        return 'bg-emerald-500/20 text-emerald-300 border-emerald-500/50';
      case 'ABORTED_DRIFT':
      case 'ABORTED_SOLVENCY':
        return 'bg-rose-500/25 text-rose-200 border-rose-500/60';
      case 'REJECTED':
      case 'EXPIRED':
        return 'bg-slate-800 text-slate-300 border-slate-700';
      default:
        return 'bg-indigo-500/20 text-indigo-300 border-indigo-500/40';
    }
  };

  const modeBadgeStyle = (mode: string) => {
    if (mode === 'EMERGENCY_RECALL') return 'bg-rose-500/20 text-rose-300 border-rose-500/40';
    if (mode === 'PROACTIVE_HEDGE') return 'bg-cyan-500/20 text-cyan-300 border-cyan-500/40';
    return 'bg-slate-800 text-emerald-300 border-emerald-500/30';
  };

  const copyTicketJson = async (orderId: string, payload: unknown) => {
    try {
      await navigator.clipboard.writeText(JSON.stringify(payload, null, 2));
      setCopiedTicketId(orderId);
      setTimeout(() => setCopiedTicketId(null), 2000);
    } catch {
      // clipboard unavailable
    }
  };

  const copyBriefText = async (text: string) => {
    try {
      await navigator.clipboard.writeText(text);
      setCopiedBrief(true);
      setTimeout(() => setCopiedBrief(false), 2000);
    } catch {
      // clipboard unavailable
    }
  };

  const isPending = proposal?.status === 'PENDING_APPROVAL' && !countdown.expired;

  const evBadgeLabel =
    proposal?.mode === 'HOLD_NO_ACTION'
      ? proposal.fee_summary.ev_badge_text || 'HOLD • No-Trade Band / Anti-Churn Gate (0 Trades)'
      : proposal?.fee_summary.ev_badge_text ||
        `EV Ratio: ${(proposal?.fee_summary.ev_ratio ?? 0).toFixed(2)}x (Min 2.50x)`;

  return (
    <div className="space-y-4">
      {/* Collapsible Pre-Commit Guardrail Stress-Test Bar */}
      <section className="rounded-2xl bg-slate-900 border border-slate-800 px-4 py-2.5">
        <div className="flex items-center justify-between gap-2">
          <button
            type="button"
            onClick={() => setShowDriftTools((v) => !v)}
            className="inline-flex items-center gap-2 text-xs font-semibold text-slate-300 hover:text-white cursor-pointer"
          >
            <ShieldAlert className={`h-4 w-4 ${driftEnabled ? 'text-rose-400' : 'text-slate-400'}`} />
            <span>Pre-Commit Guardrail Stress-Test</span>
          </button>
          <span
            className={`text-[10px] font-bold px-2 py-0.5 rounded border ${
              driftEnabled
                ? 'bg-rose-500/20 text-rose-300 border-rose-500/40'
                : 'bg-slate-950 text-slate-400 border-slate-800'
            }`}
          >
            {driftEnabled ? `DRIFT +${(driftPct * 100).toFixed(1)}% ACTIVE` : 'GUARDRAILS NORMAL'}
          </span>
        </div>

        {(showDriftTools || driftEnabled) && (
          <div className="mt-2.5 pt-2.5 border-t border-slate-800 flex flex-wrap items-center justify-between gap-3">
            <div className="text-[11px] text-slate-400 max-w-md">
              Injects +{(driftPct * 100).toFixed(1)}% quote drift before commit so clicking{' '}
              <strong>Approve</strong> verifies the live <code>ABORTED_DRIFT</code> circuit breaker.
            </div>
            <label className="inline-flex items-center gap-2 cursor-pointer select-none">
              <input
                type="checkbox"
                checked={driftEnabled}
                onChange={(e) => onToggleDrift(e.target.checked)}
                className="sr-only peer"
              />
              <div className="w-10 h-5 bg-slate-800 rounded-full peer peer-checked:bg-rose-500 relative transition-colors border border-slate-700">
                <div
                  className={`h-3.5 w-3.5 rounded-full bg-white absolute top-0.5 transition-transform ${
                    driftEnabled ? 'translate-x-5' : 'translate-x-0.5'
                  }`}
                />
              </div>
              <span className={`text-xs font-bold ${driftEnabled ? 'text-rose-300' : 'text-slate-400'}`}>
                {driftEnabled ? 'DRIFT ON' : 'OFF'}
              </span>
            </label>
          </div>
        )}
      </section>

      {lastActionNotice && (
        <div className="rounded-xl bg-indigo-950/70 border border-indigo-500/40 px-3.5 py-2.5 text-xs text-indigo-200">
          {lastActionNotice}
        </div>
      )}

      {/* Main HITL Proposal Card */}
      {!proposal ? (
        <section className="rounded-2xl bg-slate-900 border border-slate-800 p-8 text-center space-y-2">
          <Scale className="h-8 w-8 text-slate-500 mx-auto" />
          <h2 className="text-sm font-bold text-slate-200">No Active Treasury Proposal Staged</h2>
          <p className="text-xs text-slate-400 max-w-md mx-auto">
            Enter your balance sheet on the left (or pick a sample from <strong>Sample Business</strong> above)
            and click <strong>Run Treasury Agent</strong> to stage a Human-in-the-Loop proposal.
          </p>
        </section>
      ) : (
        <section className="rounded-2xl bg-slate-900 border border-slate-800 p-4 space-y-4">
          {/* Header */}
          <div className="flex flex-wrap items-start justify-between gap-3 border-b border-slate-800 pb-3">
            <div className="space-y-1">
              <div className="flex flex-wrap items-center gap-2">
                <span
                  className={`text-[11px] font-bold px-2.5 py-0.5 rounded-full border ${modeBadgeStyle(
                    proposal.mode
                  )}`}
                >
                  {proposal.mode}
                </span>
                <span
                  className={`text-[11px] font-bold px-2.5 py-0.5 rounded-full border ${statusBadgeStyle(
                    proposal.status
                  )}`}
                >
                  {proposal.status === 'PENDING_APPROVAL' && countdown.expired
                    ? 'EXPIRED (TTL)'
                    : proposal.status}
                </span>
                <span className="text-[11px] font-semibold px-2 py-0.5 rounded bg-slate-800 text-slate-300 border border-slate-700">
                  Regime: {proposal.macro_regime} ({(proposal.conviction_score * 100).toFixed(0)}%)
                </span>
              </div>
              <div className="text-[11px] text-slate-400 font-mono">
                ID: {proposal.proposal_id} &bull; Idempotency: {proposal.idempotency_key}
              </div>
            </div>

            {proposal.status === 'PENDING_APPROVAL' && (
              <div
                className={`inline-flex items-center gap-1.5 px-3 py-1.5 rounded-xl border text-xs font-bold tabular-nums ${
                  countdown.expired
                    ? 'bg-rose-950/70 border-rose-600/60 text-rose-300'
                    : countdown.secondsLeft < 120
                    ? 'bg-amber-950/70 border-amber-500/60 text-amber-300'
                    : 'bg-slate-950 border-slate-800 text-emerald-300'
                }`}
              >
                <Clock className="h-3.5 w-3.5" />
                TTL: {countdown.expired ? 'EXPIRED' : countdown.text}
              </div>
            )}
          </div>

          {/* Abort Banner */}
          {(proposal.status === 'ABORTED_DRIFT' || proposal.status === 'ABORTED_SOLVENCY') && (
            <div className="rounded-xl bg-rose-950/80 border border-rose-500/60 p-3 text-xs text-rose-200 space-y-1">
              <div className="flex items-center gap-1.5 font-bold text-rose-300">
                <AlertTriangle className="h-4 w-4" />
                PRE-COMMIT GUARDRAIL ABORTED ORDER EXECUTION ({proposal.status})
              </div>
              <p>{proposal.decision_note}</p>
            </div>
          )}

          {/* Rationale */}
          <div className="rounded-xl bg-slate-950 border border-slate-800/90 p-3 text-xs text-slate-200 leading-relaxed">
            <div className="text-[10px] font-bold uppercase tracking-wider text-slate-400 mb-1">
              Treasury Strategy Rationale ({proposal.agent_engine})
            </div>
            {proposal.rationale}
          </div>

          {/* Before vs After 3-Bucket State Diff */}
          <div className="space-y-2">
            <h3 className="text-xs font-bold uppercase tracking-wider text-slate-300">
              Before vs. After 3-Bucket Solvency Impact
            </h3>
            <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5 text-xs tabular-nums">
              {[
                { label: 'BEFORE EXECUTION', st: proposal.before_state, highlight: false },
                { label: 'AFTER EXECUTION (PROJECTED)', st: proposal.after_state, highlight: true },
              ].map((col) => (
                <div
                  key={col.label}
                  className={`rounded-xl p-3 border space-y-1.5 ${
                    col.highlight
                      ? 'bg-slate-950/90 border-emerald-500/40'
                      : 'bg-slate-950/60 border-slate-800'
                  }`}
                >
                  <div className="flex items-center justify-between">
                    <span className="text-[10px] font-bold tracking-wider text-slate-400">
                      {col.label}
                    </span>
                    <span
                      className={`text-[10px] font-bold px-1.5 py-0.2 rounded ${
                        col.st.bucket_1_status === 'HEALTHY'
                          ? 'bg-emerald-500/20 text-emerald-300'
                          : 'bg-rose-500/20 text-rose-300'
                      }`}
                    >
                      {col.st.bucket_1_status} ({col.st.runway_months.toFixed(2)} mo)
                    </span>
                  </div>
                  <div className="flex justify-between">
                    <span className="text-slate-400">Liquid IDR Cash:</span>
                    <span className="font-bold text-slate-100">
                      {formatIdr(col.st.liquid_cash_idr)}
                    </span>
                  </div>
                  <div className="flex justify-between">
                    <span className="text-slate-400">Bucket 1 Firewall Floor:</span>
                    <span className="text-emerald-300 font-semibold">
                      {formatIdr(col.st.bucket_1_floor_idr)}
                    </span>
                  </div>
                  <div className="flex justify-between">
                    <span className="text-slate-400">Global Hedge Holdings:</span>
                    <span className="text-cyan-300 font-semibold">
                      {formatUsd(col.st.holdings_value_usd)}
                    </span>
                  </div>
                  <div className="flex justify-between">
                    <span className="text-slate-400">Broker USD Cash:</span>
                    <span className="text-slate-200">{formatUsd(col.st.broker_cash_usd)}</span>
                  </div>
                </div>
              ))}
            </div>

            {/* Sleeve Weight Allocation Diff */}
            <div className="rounded-xl bg-slate-950 border border-slate-800 p-2.5 text-[11px] tabular-nums">
              <div className="text-[10px] font-bold uppercase tracking-wider text-slate-400 mb-1.5">
                Global Non-IDR Sleeve Allocation Shift (% of Bucket 2 + Bucket 3 Pool)
              </div>
              <div className="grid grid-cols-2 sm:grid-cols-3 gap-2">
                {Array.from(
                  new Set([
                    ...Object.keys(proposal.before_state.sleeve_weights_pct),
                    ...Object.keys(proposal.after_state.sleeve_weights_pct),
                  ])
                ).map((sleeve) => {
                  const bef = proposal.before_state.sleeve_weights_pct[sleeve] ?? 0;
                  const aft = proposal.after_state.sleeve_weights_pct[sleeve] ?? 0;
                  return (
                    <div
                      key={sleeve}
                      className="px-2 py-1.5 rounded-lg bg-slate-900 border border-slate-800/80"
                    >
                      <div className="text-slate-400 truncate" title={sleeve}>
                        {sleeve}
                      </div>
                      <div className="font-bold text-slate-100 flex items-center gap-1 mt-0.5">
                        <span>{formatPct(bef, 1)}</span>
                        <ArrowRight className="h-3 w-3 text-slate-500" />
                        <span className="text-emerald-300">{formatPct(aft, 1)}</span>
                      </div>
                    </div>
                  );
                })}
              </div>
            </div>
          </div>

          {/* Ordered Execution Sequence: Limit + ATR Bracket Levels */}
          <div className="space-y-2">
            <div className="flex items-center justify-between">
              <h3 className="text-xs font-bold uppercase tracking-wider text-slate-300">
                Execution Sequence (Strict SELL &rarr; BUY &rarr; HOLD)
              </h3>
              <span className="text-[11px] text-slate-400">
                FX Snapshot: {formatIdr(proposal.usd_idr_snapshot)}/USD
              </span>
            </div>

            <div className="space-y-2">
              {proposal.instructions.map((ins, idx) => {
                const actionBadge =
                  ins.action === 'SELL'
                    ? 'bg-rose-500/20 text-rose-300 border-rose-500/40'
                    : ins.action === 'BUY'
                    ? 'bg-emerald-500/20 text-emerald-300 border-emerald-500/40'
                    : 'bg-slate-800 text-slate-300 border-slate-700';

                const entryPrice = ins.limit_price ?? ins.mid_price;
                const hasBracketLevels =
                  ins.action === 'BUY' &&
                  entryPrice !== null &&
                  ins.stop_loss_price !== null &&
                  ins.take_profit_price !== null;

                const slPct =
                  hasBracketLevels && entryPrice
                    ? ((ins.stop_loss_price! - entryPrice) / entryPrice) * 100
                    : 0;
                const tpPct =
                  hasBracketLevels && entryPrice
                    ? ((ins.take_profit_price! - entryPrice) / entryPrice) * 100
                    : 0;

                const isBucket2Sweep =
                  ins.action !== 'HOLD' &&
                  ins.order_type === 'LIMIT' &&
                  ins.stop_loss_price === null &&
                  (ins.pluang_ticker === 'SGOV' || ins.pluang_ticker === 'STIP');

                return (
                  <div
                    key={`${ins.pluang_ticker}-${ins.action}-${idx}`}
                    className="rounded-xl bg-slate-950 border border-slate-800 p-2.5 text-xs space-y-1.5"
                  >
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div className="flex flex-wrap items-center gap-1.5">
                        <span
                          className={`text-[10px] font-extrabold px-2 py-0.5 rounded border ${actionBadge}`}
                        >
                          {ins.action}
                        </span>
                        <span className="font-bold text-white">{ins.pluang_ticker}</span>
                        <span className="text-[11px] text-slate-400">({ins.asset})</span>
                        {renderOrderBadge(ins, proposal.mode)}
                        {ins.action !== 'HOLD' && (
                          <span className="text-[10px] font-bold px-1.5 py-0.5 rounded bg-emerald-950/80 text-emerald-300 border border-emerald-700/50">
                            {ins.leverage_used.toFixed(0)}:1 NO LEVERAGE
                          </span>
                        )}
                        {ins.effective_duration_yrs >= 5.0 && (
                          <span
                            className="text-[10px] font-bold px-1.5 py-0.5 rounded bg-amber-950/80 text-amber-300 border border-amber-600/50"
                            title={ins.duration_warning ?? 'Long sovereign bond duration'}
                          >
                            Duration: {ins.effective_duration_yrs.toFixed(1)}y
                          </span>
                        )}
                      </div>
                      <div className="text-right tabular-nums">
                        <span className="font-bold text-slate-100">
                          {formatUsd(ins.total_value)}
                        </span>
                        <span className="text-[11px] text-slate-400 ml-1.5">
                          ({formatIdr(ins.total_value_idr, true)})
                        </span>
                      </div>
                    </div>

                    {/* Institutional Price Levels Strip */}
                    {hasBracketLevels && (
                      <div className="rounded-lg bg-slate-900 border border-slate-800 px-2.5 py-1.5 flex flex-wrap items-center justify-between gap-2 text-[11px] tabular-nums">
                        <span>
                          {ins.order_type === 'MARKET' ? 'Market Ref:' : 'Buy At:'}{' '}
                          <strong className="text-cyan-300">{formatUsd(entryPrice)}</strong>
                        </span>
                        <span>
                          Cut Loss:{' '}
                          <strong className="text-rose-300">
                            {formatUsd(ins.stop_loss_price)} ({slPct.toFixed(1)}%)
                          </strong>
                        </span>
                        <span>
                          Take Profit:{' '}
                          <strong className="text-emerald-300">
                            {formatUsd(ins.take_profit_price)} (+{tpPct.toFixed(1)}%)
                          </strong>
                        </span>
                        {ins.risk_reward_ratio && (
                          <span className="font-bold text-amber-300">
                            R:R {ins.risk_reward_ratio.toFixed(2)}x
                          </span>
                        )}
                      </div>
                    )}

                    {isBucket2Sweep && (
                      <div className="rounded-lg bg-slate-900 border border-slate-800 px-2.5 py-1 flex flex-wrap items-center justify-between gap-2 text-[11px] tabular-nums">
                        <span>
                          Limit Entry/Exit:{' '}
                          <strong className="text-cyan-300">{formatUsd(ins.limit_price)}</strong>
                        </span>
                        <span className="text-[10px] font-semibold text-emerald-300">
                          No Stop-Loss (Bucket 2 Sovereign Cash Sweep)
                        </span>
                      </div>
                    )}

                    {ins.action === 'SELL' &&
                      ins.order_type === 'LIMIT' &&
                      ins.limit_price !== null &&
                      !isBucket2Sweep && (
                        <div className="text-[11px] text-slate-300 tabular-nums">
                          Sell Limit: <strong className="text-cyan-300">{formatUsd(ins.limit_price)}</strong>
                        </div>
                      )}

                    <div className="flex flex-wrap items-center justify-between gap-2 text-[11px] text-slate-400 tabular-nums">
                      <span>
                        Units:{' '}
                        <strong className="text-slate-200">
                          {ins.order_class === 'BRACKET'
                            ? `${ins.units.toFixed(0)} whole sh`
                            : ins.units.toFixed(6)}
                        </strong>
                        {ins.pluang_alt && ins.pluang_alt !== '-' ? ` • ${ins.pluang_alt}` : ''}
                      </span>
                      {ins.action !== 'HOLD' && (
                        <span>
                          Tax+Fee: {formatUsd(ins.est_fee)} &bull; Spread:{' '}
                          {formatUsd(ins.spread_cost_usd)}
                        </span>
                      )}
                    </div>
                    <div className="text-[11px] text-slate-300">{ins.note}</div>
                  </div>
                );
              })}
            </div>
          </div>

          {/* Itemized PMK 50/2025 Tax, Fee & EV Anti-Churn Breakdown */}
          <div className="rounded-xl bg-slate-950 border border-slate-800 p-3 space-y-2 text-xs tabular-nums">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <span className="text-[11px] font-bold uppercase tracking-wider text-slate-300">
                Itemized Friction &amp; Tax Breakdown (PMK No. 50 / 2025)
              </span>
              <span
                className={`text-[10px] font-bold px-2.5 py-0.5 rounded border ${
                  proposal.mode === 'HOLD_NO_ACTION'
                    ? 'bg-slate-800 text-emerald-300 border-emerald-500/40'
                    : proposal.fee_summary.ev_gate_passed
                    ? 'bg-emerald-500/20 text-emerald-300 border-emerald-500/40'
                    : 'bg-amber-500/20 text-amber-300 border-amber-500/40'
                }`}
              >
                {evBadgeLabel}
              </span>
            </div>
            <div className="grid grid-cols-2 sm:grid-cols-4 gap-2 text-[11px]">
              <div className="p-2 rounded-lg bg-slate-900 border border-slate-800/80">
                <div className="text-slate-400">PPN / Fee VAT</div>
                <div className="font-bold text-slate-100">
                  {formatUsd(proposal.fee_summary.total_tax_ppn_usd)}
                </div>
              </div>
              <div className="p-2 rounded-lg bg-slate-900 border border-slate-800/80">
                <div className="text-slate-400">PPh 22 Final (0.21%)</div>
                <div className="font-bold text-slate-100">
                  {formatUsd(proposal.fee_summary.total_tax_pph_usd)}
                </div>
              </div>
              <div className="p-2 rounded-lg bg-slate-900 border border-slate-800/80">
                <div className="text-slate-400">Broker / CFX Fee</div>
                <div className="font-bold text-slate-100">
                  {formatUsd(proposal.fee_summary.total_exchange_fee_usd)}
                </div>
              </div>
              <div className="p-2 rounded-lg bg-slate-900 border border-slate-800/80">
                <div className="text-slate-400">Bid/Ask Spread</div>
                <div className="font-bold text-slate-100">
                  {formatUsd(proposal.fee_summary.total_spread_cost_usd)}
                </div>
              </div>
            </div>
            <div className="flex flex-wrap justify-between text-[11px] text-slate-400 pt-1 border-t border-slate-800/80">
              <span>
                Total 1-Way Friction:{' '}
                <strong className="text-slate-200">
                  {formatUsd(proposal.fee_summary.total_one_way_friction_usd)} (
                  {formatIdr(proposal.fee_summary.total_one_way_friction_idr)})
                </strong>
              </span>
              <span>
                {proposal.mode === 'EMERGENCY_RECALL' ? 'Solvency Deficit Restored:' : 'Est. Hedge Benefit:'}{' '}
                <strong className="text-emerald-300">
                  {formatUsd(proposal.fee_summary.est_hedge_benefit_usd)}
                </strong>{' '}
                vs RT Friction {formatUsd(proposal.fee_summary.est_round_trip_friction_usd)}
              </span>
            </div>
          </div>

          {proposal.fee_summary.dividend_tax_note && (
            <div className="text-[10px] text-slate-500 px-1">
              Note: {proposal.fee_summary.dividend_tax_note}
              {(proposal.fee_summary.total_fx_conversion_fee_usd ?? 0) > 0 &&
                ` • IDR→USD FX Conversion Fee (0.2775% incl. VAT): ${formatUsd(
                  proposal.fee_summary.total_fx_conversion_fee_usd ?? 0
                )}`}
            </div>
          )}

          {/* 5-Section CFO Executive Consultation Brief */}
          {proposal.consultation_brief && (
            <details className="rounded-xl bg-slate-950 border border-slate-800 p-3 text-xs">
              <summary className="flex items-center justify-between cursor-pointer select-none font-bold text-slate-200">
                <span>
                  CFO Executive Consultation Brief (Recheck: {proposal.recheck_days ?? 7}d)
                </span>
                <button
                  type="button"
                  onClick={(e) => {
                    e.preventDefault();
                    copyBriefText(proposal.consultation_brief ?? '');
                  }}
                  className="inline-flex items-center gap-1 px-2 py-0.5 rounded bg-slate-800 hover:bg-slate-700 text-[11px] text-cyan-300 border border-slate-700 cursor-pointer"
                >
                  <Copy className="h-3 w-3" />
                  {copiedBrief ? 'Copied!' : 'Copy Brief'}
                </button>
              </summary>
              <pre className="mt-2.5 pt-2.5 border-t border-slate-800 whitespace-pre-wrap font-mono text-[11px] text-slate-300 leading-relaxed max-h-72 overflow-y-auto">
                {proposal.consultation_brief}
              </pre>
            </details>
          )}

          {/* Cited Macro Catalysts */}
          {proposal.catalysts.length > 0 && (
            <div className="space-y-1.5">
              <h3 className="text-xs font-bold uppercase tracking-wider text-slate-300">
                Macro Catalyst Citations
              </h3>
              <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
                {proposal.catalysts.map((cat) => (
                  <div
                    key={cat.code}
                    className="rounded-xl bg-slate-950 border border-slate-800 p-2.5 text-[11px] space-y-1"
                  >
                    <div className="flex items-center justify-between gap-1">
                      <span className="font-bold text-slate-100 truncate">{cat.title}</span>
                      <a
                        href={cat.source_url}
                        target="_blank"
                        rel="noreferrer"
                        className="inline-flex items-center gap-0.5 text-cyan-400 hover:text-cyan-300 shrink-0"
                      >
                        Cite <ExternalLink className="h-3 w-3" />
                      </a>
                    </div>
                    <p className="text-slate-400 leading-snug">{cat.summary}</p>
                  </div>
                ))}
              </div>
            </div>
          )}

          {/* HITL Action Gate Buttons */}
          {isPending && (
            <div className="space-y-3 pt-2 border-t border-slate-800">
              <div className="flex flex-wrap items-center gap-2.5">
                <button
                  type="button"
                  disabled={isSubmittingAction}
                  onClick={() => onApprove(proposal.proposal_id)}
                  className="flex-1 inline-flex items-center justify-center gap-2 py-2.5 px-4 rounded-xl text-xs sm:text-sm font-bold bg-emerald-500 hover:bg-emerald-400 disabled:bg-slate-700 text-slate-950 transition-colors cursor-pointer"
                >
                  <CheckCircle2 className="h-4 w-4" />
                  {proposal.mode === 'HOLD_NO_ACTION'
                    ? 'Acknowledge HOLD Decision'
                    : 'Approve & Commit Orders'}
                </button>

                {proposal.mode === 'PROACTIVE_HEDGE' && (
                  <button
                    type="button"
                    disabled={isSubmittingAction}
                    onClick={() => setShowCapEditor((v) => !v)}
                    className="inline-flex items-center justify-center gap-1.5 py-2.5 px-3.5 rounded-xl text-xs font-bold bg-slate-800 hover:bg-slate-700 text-amber-300 border border-slate-700 cursor-pointer"
                  >
                    <Sliders className="h-4 w-4" />
                    Modify Cap
                  </button>
                )}

                <button
                  type="button"
                  disabled={isSubmittingAction}
                  onClick={() =>
                    onReject(proposal.proposal_id, 'Operator rejected proposal at HITL gate')
                  }
                  className="inline-flex items-center justify-center gap-1.5 py-2.5 px-3.5 rounded-xl text-xs font-bold bg-rose-950/70 hover:bg-rose-900/70 text-rose-200 border border-rose-700/60 cursor-pointer"
                >
                  <XCircle className="h-4 w-4" />
                  Reject
                </button>
              </div>

              {showCapEditor && (
                <div className="rounded-xl bg-slate-950 border border-amber-500/40 p-3 space-y-2 text-xs">
                  <div className="flex justify-between font-semibold text-amber-300">
                    <span>Override Maximum Deployed Surplus Cap:</span>
                    <span className="tabular-nums">{customCapPct}%</span>
                  </div>
                  <input
                    type="range"
                    min="15"
                    max="85"
                    step="5"
                    value={customCapPct}
                    onChange={(e) => setCustomCapPct(Number(e.target.value))}
                    className="w-full accent-amber-400 cursor-pointer"
                  />
                  <button
                    type="button"
                    disabled={isSubmittingAction}
                    onClick={async () => {
                      setShowCapEditor(false);
                      await onModifyCap(
                        proposal.proposal_id,
                        customCapPct,
                        `Human capped max deployed exposure at ${customCapPct}%`
                      );
                    }}
                    className="w-full py-2 rounded-lg font-bold bg-amber-400 hover:bg-amber-300 text-slate-950 cursor-pointer"
                  >
                    Re-Run Deterministic Rebalancer at {customCapPct}% Cap
                  </button>
                </div>
              )}
            </div>
          )}

          {/* Broker Execution Receipts & Armed Child OCO Bracket Legs */}
          {proposal.status === 'EXECUTED' && (
            <div className="space-y-2.5 pt-2 border-t border-slate-800">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex items-center gap-1.5 text-xs font-bold text-emerald-300">
                  <FileCheck2 className="h-4 w-4" />
                  Broker Execution Receipts ({proposal.receipts.length} committed via{' '}
                  {proposal.broker_mode})
                </div>
                <button
                  type="button"
                  disabled={isSubmittingAction}
                  onClick={() => onApprove(proposal.proposal_id)}
                  className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg text-[11px] font-semibold bg-slate-800 hover:bg-slate-700 text-cyan-300 border border-slate-700 cursor-pointer"
                  title="Verify that double-clicking Approve returns existing receipts without duplicate orders"
                >
                  <RefreshCw className="h-3 w-3" />
                  Test Idempotent Replay
                </button>
              </div>

              {proposal.receipts.length === 0 ? (
                <div className="rounded-xl bg-slate-950 border border-slate-800 p-3 text-xs text-slate-400">
                  HOLD confirmed &mdash; zero broker orders submitted, zero fees paid.
                </div>
              ) : (
                <div className="space-y-2">
                  {proposal.receipts.map((rec) => (
                    <div
                      key={rec.order_id}
                      className="rounded-xl bg-slate-950 border border-emerald-500/30 p-2.5 text-xs tabular-nums space-y-1.5"
                    >
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <div className="flex flex-wrap items-center gap-2">
                          <span className="font-mono text-[11px] text-emerald-300 font-bold">
                            {rec.order_id}
                          </span>
                          <span className="font-bold text-white">
                            {rec.side} {rec.symbol}
                          </span>
                          <span className="text-[10px] px-1.5 py-0.2 rounded bg-slate-800 text-cyan-200 border border-slate-700 font-bold">
                            {rec.order_type} &bull; {rec.order_class}
                          </span>
                          <span className="text-[10px] px-1.5 py-0.2 rounded bg-emerald-500/20 text-emerald-300 font-bold">
                            {rec.status}
                          </span>
                          {rec.execution_venue === 'BINANCE_SPOT_TESTNET' ? (
                            <span className="text-[10px] px-1.5 py-0.2 rounded bg-cyan-500/20 text-cyan-200 border border-cyan-400/40 font-bold">
                              BINANCE SPOT TESTNET &bull; LIVE API
                            </span>
                          ) : rec.execution_venue === 'LIVE_QUOTED_ETF_PAPER' ? (
                            <span className="text-[10px] px-1.5 py-0.2 rounded bg-indigo-500/20 text-indigo-200 border border-indigo-400/40 font-bold">
                              LIVE-QUOTED ETF PAPER
                            </span>
                          ) : rec.execution_venue ? (
                            <span className="text-[10px] px-1.5 py-0.2 rounded bg-slate-700 text-slate-300 border border-slate-600 font-bold">
                              {rec.execution_venue.replace(/_/g, ' ')}
                            </span>
                          ) : null}
                        </div>
                        <span className="text-[11px] text-slate-400">{rec.executed_at}</span>
                      </div>

                      {(rec.client_order_id || rec.external_order_list_id) && (
                        <div className="flex flex-wrap gap-x-4 gap-y-0.5 text-[10px] font-mono text-slate-400">
                          {rec.external_order_id && (
                            <span>
                              Order ID: <strong className="text-slate-200">{rec.external_order_id}</strong>
                            </span>
                          )}
                          {rec.client_order_id && (
                            <span>
                              Client ID: <strong className="text-slate-200">{rec.client_order_id}</strong>
                            </span>
                          )}
                          {rec.external_order_list_id && (
                            <span>
                              OCO List ID: <strong className="text-cyan-300">{rec.external_order_list_id}</strong>
                            </span>
                          )}
                        </div>
                      )}

                      <div className="flex flex-wrap justify-between text-[11px] text-slate-300">
                        <span>
                          Filled: <strong>{rec.filled_units.toFixed(6)}</strong> @{' '}
                          {formatUsd(rec.fill_price_usd)}
                        </span>
                        <span>
                          Gross: {formatUsd(rec.gross_usd)} &bull; Net: {formatUsd(rec.net_usd)}{' '}
                          &bull; Fee: {formatUsd(rec.fee_usd)}
                        </span>
                      </div>

                      {rec.bracket_status !== 'NONE' && (
                        <div className="rounded-lg bg-slate-900 border border-indigo-500/30 px-2.5 py-1.5 flex flex-wrap items-center justify-between gap-2 text-[11px]">
                          <span className="text-[10px] font-bold px-1.5 py-0.2 rounded bg-indigo-500/20 text-indigo-300 border border-indigo-500/40">
                            BRACKET {rec.bracket_status.replace(/_/g, ' ')} ({rec.bracket_mode})
                          </span>
                          {typeof rec.metadata?.oco_fallback_reason === 'string' && (
                            <span className="text-amber-300">{rec.metadata.oco_fallback_reason}</span>
                          )}
                          {rec.child_stop_loss_id && (
                            <span className="font-mono text-rose-300">
                              Stop-Loss ID: <strong>{rec.child_stop_loss_id}</strong> (
                              {formatUsd(rec.stop_loss_price)})
                            </span>
                          )}
                          {rec.child_take_profit_id && (
                            <span className="font-mono text-emerald-300">
                              Take-Profit ID: <strong>{rec.child_take_profit_id}</strong> (
                              {formatUsd(rec.take_profit_price)})
                            </span>
                          )}
                        </div>
                      )}

                      {rec.manual_ticket && (
                        <div className="mt-1 p-2 rounded-lg bg-slate-900 border border-slate-800 space-y-1">
                          <div className="flex items-center justify-between">
                            <span className="text-[10px] font-bold text-amber-300">
                              MANUAL EXECUTION TICKET PREVIEW
                            </span>
                            <button
                              type="button"
                              onClick={() => copyTicketJson(rec.order_id, rec.manual_ticket)}
                              className="inline-flex items-center gap-1 text-[10px] text-cyan-300 hover:text-cyan-200 cursor-pointer"
                            >
                              <Copy className="h-3 w-3" />
                              {copiedTicketId === rec.order_id ? 'Copied!' : 'Copy JSON'}
                            </button>
                          </div>
                          <pre className="text-[10px] text-slate-300 overflow-x-auto font-mono">
                            {JSON.stringify(rec.manual_ticket, null, 2)}
                          </pre>
                        </div>
                      )}
                    </div>
                  ))}
                </div>
              )}
            </div>
          )}
        </section>
      )}

      {/* Immutable Audit Trail */}
      <section className="rounded-2xl bg-slate-900 border border-slate-800 p-4 space-y-2.5">
        <div className="flex items-center gap-2">
          <History className="h-4 w-4 text-indigo-400" />
          <h3 className="text-xs font-bold uppercase tracking-wider text-slate-200">
            Immutable Treasury Audit Trail ({auditLog.length})
          </h3>
        </div>
        <div className="max-h-56 overflow-y-auto divide-y divide-slate-800/80 text-xs">
          {auditLog.slice(0, 12).map((entry) => (
            <div key={entry.audit_id} className="py-2 space-y-0.5">
              <div className="flex items-center justify-between gap-2">
                <div className="flex items-center gap-1.5">
                  <span className="text-[10px] font-bold px-1.5 py-0.2 rounded bg-slate-800 text-indigo-300 border border-slate-700">
                    {entry.actor}
                  </span>
                  <span className="font-semibold text-slate-200">{entry.action}</span>
                </div>
                <span className="text-[10px] text-slate-500 tabular-nums">{entry.timestamp}</span>
              </div>
              <p className="text-[11px] text-slate-400">{entry.summary}</p>
            </div>
          ))}
          {auditLog.length === 0 && (
            <div className="py-4 text-center text-slate-500">No audit records yet.</div>
          )}
        </div>
      </section>
    </div>
  );
};
