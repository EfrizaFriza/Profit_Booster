import React, { useEffect, useRef, useState } from 'react';
import {
  AlertOctagon,
  CheckCircle2,
  Download,
  ExternalLink,
  FileSpreadsheet,
  Info,
  Lock,
  RotateCcw,
  Save,
  Shield,
  Wallet,
} from 'lucide-react';
import { api } from '../api';
import { formatIdr, formatUsd } from '../format';
import { PortfolioEditorSection } from './PortfolioEditorSection';
import type {
  AdvancedCFOInputs,
  MacroSnapshot,
  PluangCatalogAsset,
  PortfolioUpdatePayload,
  SolvencyAssessment,
  UMKMProfile,
  Valuation,
} from '../types';

interface Props {
  profile: UMKMProfile | null;
  solvency: SolvencyAssessment | null;
  valuation: Valuation | null;
  macro: MacroSnapshot | null;
  catalog: PluangCatalogAsset[];
  onSaveProfile: (updated: UMKMProfile) => Promise<void>;
  onSavePortfolio: (payload: PortfolioUpdatePayload) => Promise<void>;
  onUploadCsv: (file: File) => Promise<void>;
  onResetWorkspace: () => Promise<void>;
  isSaving: boolean;
}

const CURRENCIES = ['USD', 'JPY', 'CNY', 'EUR'] as const;

function defaultAdvancedFromProfile(p: UMKMProfile): AdvancedCFOInputs {
  if (p.advanced_cfo) {
    return {
      ...p.advanced_cfo,
      cogs_fx_breakdown: p.advanced_cfo.cogs_fx_breakdown ?? {
        USD: p.imported_cogs_pct,
        JPY: 0,
        CNY: 0,
        EUR: 0,
      },
      export_fx_revenue: p.advanced_cfo.export_fx_revenue ?? {
        USD: 0,
        JPY: 0,
        CNY: 0,
        EUR: 0,
      },
    };
  }
  return {
    accounts_receivable_30d_idr: 0,
    ar_collection_haircut_pct: 70,
    monthly_debt_service_idr: 0,
    min_bank_covenant_idr: 0,
    scheduled_90d_outflows_idr: 0,
    cogs_fx_breakdown: { USD: p.imported_cogs_pct, JPY: 0, CNY: 0, EUR: 0 },
    export_fx_revenue: { USD: 0, JPY: 0, CNY: 0, EUR: 0 },
    cash_conversion_cycle_days: null,
    max_crypto_pct_of_bucket3: p.max_crypto_pct_bucket3 ?? 12,
    max_position_drawdown_pct: p.max_position_drawdown_pct ?? 8,
    shariah_compliant_only: Boolean(p.shariah_compliant_only),
  };
}

function cccPreviewMultiplier(days: number | null): string {
  if (days === null) return 'Default (2.0x)';
  if (days <= 30) return '1.5x Burn (Fast Cash)';
  if (days <= 60) return '2.0x Burn (Standard)';
  if (days <= 90) return '2.5x Burn (Extended)';
  return '3.0x Burn (Heavy Inventory)';
}

function blankProfileDraft(): UMKMProfile {
  return {
    profile_id: 'custom-umkm',
    business_name: '',
    sector: 'General Commerce',
    input_mode: 'SIMPLE',
    liquid_cash_idr: 0,
    monthly_opex_idr: 0,
    payables_30d_idr: 0,
    revenue_stddev_idr: 0,
    imported_cogs_pct: 0,
    target_runway_months: 2.0,
    volatility_buffer_k: 1.5,
    cash_sweep_months: 1.0,
    max_crypto_pct_bucket3: 12.0,
    max_position_drawdown_pct: 8.0,
    shariah_compliant_only: false,
    recheck_days: 7,
    advanced_cfo: null,
  };
}

export const LeftSolvencyColumn: React.FC<Props> = ({
  profile,
  solvency,
  valuation,
  macro,
  onSaveProfile,
  onUploadCsv,
  isSaving,
  catalog,
  onSavePortfolio,
  onResetWorkspace
}) => {
  const [draft, setDraft] = useState<UMKMProfile>(profile ?? blankProfileDraft());
  const [isBlankForm, setIsBlankForm] = useState<boolean>(profile === null);
  const [validationError, setValidationError] = useState<string | null>(null);
  const fileInputRef = useRef<HTMLInputElement | null>(null);

  useEffect(() => {
    setValidationError(null);
    if (profile) {
      setDraft(profile);
      setIsBlankForm(false);
    } else {
      setDraft(blankProfileDraft());
      setIsBlankForm(true);
    }
  }, [profile]);

  const setInputMode = (mode: 'SIMPLE' | 'ADVANCED_CFO') => {
    if (!draft) return;
    setDraft({
      ...draft,
      input_mode: mode,
      advanced_cfo:
        mode === 'ADVANCED_CFO' ? defaultAdvancedFromProfile(draft) : draft.advanced_cfo ?? null,
    });
  };

  const handleField = (key: keyof UMKMProfile, raw: string) => {
    setValidationError(null);
    if (key === 'business_name' || key === 'sector') {
      setDraft({ ...draft, [key]: raw });
      return;
    }
    setIsBlankForm(false);
    const num = Number(raw);
    setDraft({ ...draft, [key]: Number.isFinite(num) ? Math.max(0, num) : 0 });
  };

  const updateAdv = (patch: Partial<AdvancedCFOInputs>) => {
    if (!draft) return;
    const base = defaultAdvancedFromProfile(draft);
    setDraft({
      ...draft,
      input_mode: 'ADVANCED_CFO',
      advanced_cfo: { ...base, ...patch },
    });
  };

  const updateAdvFx = (
    kind: 'cogs_fx_breakdown' | 'export_fx_revenue',
    ccy: string,
    raw: string
  ) => {
    if (!draft) return;
    const base = defaultAdvancedFromProfile(draft);
    const num = Math.min(100, Math.max(0, Number(raw) || 0));
    const currentMap = { ...(base[kind] ?? { USD: 0, JPY: 0, CNY: 0, EUR: 0 }), [ccy]: num };
    updateAdv({ [kind]: currentMap });
  };

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!draft.business_name.trim()) {
      setValidationError('Please enter your business name.');
      return;
    }
    if (draft.monthly_opex_idr <= 0) {
      setValidationError('Monthly OPEX must be greater than Rp 0 to compute runway.');
      return;
    }
    setValidationError(null);
    await onSaveProfile({ ...draft, business_name: draft.business_name.trim() });
  };

  const handleFileChange = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const f = e.target.files?.[0];
    if (f) {
      await onUploadCsv(f);
      e.target.value = '';
    }
  };

  const waterfallBase = Math.max(
    1,
    solvency ? Math.max(solvency.liquid_cash_idr, solvency.bucket_1_floor_idr) : 1
  );
  const b1Pct = solvency ? Math.min(100, (solvency.bucket_1_funded_idr / waterfallBase) * 100) : 0;
  const deficitPct =
    solvency && solvency.runway_breach
      ? Math.min(100 - b1Pct, (solvency.runway_deficit_idr / waterfallBase) * 100)
      : 0;
  const b2Pct = solvency
    ? Math.min(100 - b1Pct, (solvency.bucket_2_target_idr / waterfallBase) * 100)
    : 0;
  const b3Pct = solvency
    ? Math.max(0, (solvency.bucket_3_surplus_idr / waterfallBase) * 100)
    : 0;

  const adv = draft ? defaultAdvancedFromProfile(draft) : null;
  const liveNaturalHedges =
    draft?.input_mode === 'ADVANCED_CFO' && adv
      ? CURRENCIES.filter(
          (c) => (adv.cogs_fx_breakdown?.[c] ?? 0) > 0 && (adv.export_fx_revenue?.[c] ?? 0) > 0
        )
      : [];

  return (
    <div className="space-y-4">
      {/* 1. 3-Bucket Capital Waterfall Card */}
      <section className="rounded-2xl bg-slate-900 border border-slate-800 p-4 space-y-3.5">
        <div className="flex items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <Wallet className="h-4 w-4 text-emerald-400" />
            <h2 className="text-sm font-bold uppercase tracking-wider text-slate-200">
              3-Bucket Solvency Waterfall
            </h2>
          </div>
          {solvency && (
            <span
              className={`inline-flex items-center gap-1 text-xs font-bold px-2.5 py-0.5 rounded-full border ${
                solvency.runway_breach
                  ? 'bg-rose-500/20 text-rose-300 border-rose-500/50 animate-pulse'
                  : 'bg-emerald-500/20 text-emerald-300 border-emerald-500/40'
              }`}
            >
              {solvency.runway_breach ? (
                <>
                  <AlertOctagon className="h-3.5 w-3.5" />
                  RUNWAY_BREACH
                </>
              ) : (
                <>
                  <CheckCircle2 className="h-3.5 w-3.5" />
                  HEALTHY ({solvency.runway_months.toFixed(2)} mo)
                </>
              )}
            </span>
          )}
        </div>

        {!solvency ? (
          <div className="rounded-xl bg-slate-950 border border-slate-800 p-3.5 text-xs text-slate-300 space-y-1.5">
            <div className="font-bold text-white">Start Your Isolated Treasury Workspace</div>
            <p className="text-[11px] text-slate-400 leading-relaxed">
              Enter your UMKM cashflow below and add any existing Pluang holdings, upload a CSV
              export, or pick a <strong>Sample Business</strong> from the top bar to preview the
              6-tool autonomous agent.
            </p>
          </div>
        ) : (
          <>
            {solvency.runway_breach && (
              <div className="rounded-xl bg-rose-950/70 border border-rose-500/50 p-3 text-xs text-rose-200 space-y-1">
                <div className="font-bold text-rose-300">
                  CIRCUIT BREAKER ACTIVE &mdash; ALL BUY ORDERS BLOCKED GLOBALLY
                </div>
                <p>
                  Hard bank IDR cash is{' '}
                  <strong className="tabular-nums">{formatIdr(solvency.runway_deficit_idr)}</strong>{' '}
                  ({formatUsd(solvency.runway_deficit_usd)}) below the Bucket 1 Firewall. Run the
                  agent to stage a MARKET Emergency Runway Recall.
                </p>
              </div>
            )}

            {solvency.natural_hedge_detected && (
              <div className="rounded-xl bg-emerald-950/60 border border-emerald-500/40 p-2.5 text-[11px] text-emerald-200 space-y-0.5">
                <div className="font-bold text-emerald-300">NATURAL FX EXPORT HEDGE ACTIVE</div>
                {solvency.natural_hedge_notes.map((n, idx) => (
                  <div key={idx}>{n}</div>
                ))}
              </div>
            )}

            {/* Segmented Waterfall Bar */}
            <div className="space-y-1.5">
              <div className="flex justify-between text-[11px] text-slate-400 tabular-nums">
                <span>Hard Bank Cash: {formatIdr(solvency.liquid_cash_idr)}</span>
                <span>FX Ref: {formatIdr(solvency.usd_idr_rate)} / USD</span>
              </div>
              {solvency.adjusted_ar_inflow_idr > 0 && (
                <div className="flex justify-between text-[11px] text-cyan-300 tabular-nums">
                  <span>
                    Projected 30d Liquidity (+Haircut AR):{' '}
                    <strong>{formatIdr(solvency.projected_30d_liquidity_idr, true)}</strong>
                  </span>
                  <span>Confidence {(solvency.liquidity_confidence_score * 100).toFixed(0)}%</span>
                </div>
              )}
              <div className="h-4 w-full rounded-full bg-slate-950 border border-slate-800 overflow-hidden flex">
                <div
                  style={{ width: `${b1Pct}%` }}
                  className="bg-emerald-500 transition-all"
                  title="Bucket 1: Operational Runway IDR Firewall (0% Market Exposure)"
                />
                {deficitPct > 0 && (
                  <div
                    style={{ width: `${deficitPct}%` }}
                    className="bg-rose-500/80 transition-all"
                    title="Bucket 1 Runway Deficit"
                  />
                )}
                <div
                  style={{ width: `${b2Pct}%` }}
                  className="bg-cyan-500 transition-all"
                  title="Bucket 2: Global Sovereign Cash Sweep (SGOV / STIP)"
                />
                <div
                  style={{ width: `${b3Pct}%` }}
                  className="bg-amber-400 transition-all"
                  title="Bucket 3: True Excess Global Macro-Swing Surplus"
                />
              </div>
            </div>

            {/* 3 Bucket Metric Rows */}
            <div className="space-y-2 text-xs">
              <div className="p-2.5 rounded-xl bg-slate-950/90 border border-slate-800/90 flex items-center justify-between">
                <div>
                  <div className="flex items-center gap-1.5 font-semibold text-emerald-300">
                    <Lock className="h-3.5 w-3.5" />
                    Bucket 1 &bull; IDR Runway Firewall (0% Risk)
                  </div>
                  <div className="text-[11px] text-slate-400">
                    {solvency.target_runway_months}x Burn + 30d Payables + 1.5&sigma;
                    {solvency.min_bank_covenant_idr > 0 ? ' + Bank Covenant' : ''}
                  </div>
                </div>
                <div className="text-right tabular-nums">
                  <div className="font-bold text-slate-100">
                    {formatIdr(solvency.bucket_1_floor_idr, true)}
                  </div>
                  <div className="text-[11px] text-slate-400">
                    {formatIdr(solvency.bucket_1_floor_idr)}
                  </div>
                </div>
              </div>

              <div className="p-2.5 rounded-xl bg-slate-950/90 border border-slate-800/90 flex items-center justify-between">
                <div>
                  <div className="font-semibold text-cyan-300">
                    Bucket 2 &bull; Sovereign Cash Sweep
                  </div>
                  <div className="text-[11px] text-slate-400">
                    30&ndash;90d Reserve (SGOV / STIP &bull; No Stop-Loss)
                  </div>
                </div>
                <div className="text-right tabular-nums">
                  <div className="font-bold text-slate-100">
                    {formatIdr(solvency.bucket_2_target_idr, true)}
                  </div>
                  <div className="text-[11px] text-slate-400">
                    {formatUsd(solvency.bucket_2_target_usd)}
                  </div>
                </div>
              </div>

              <div className="p-2.5 rounded-xl bg-slate-950/90 border border-slate-800/90 space-y-1.5">
                <div className="flex items-center justify-between">
                  <div>
                    <div className="font-semibold text-amber-300">
                      Bucket 3 &bull; Global Macro-Swing Surplus
                    </div>
                    <div className="text-[11px] text-slate-400">
                      New IDR Surplus:{' '}
                      <strong>{formatIdr(solvency.bucket_3_new_idr_surplus, true)}</strong> &bull;
                      Total B3 Pool: <strong>{formatUsd(solvency.bucket_3_total_usd_pool)}</strong>
                    </div>
                  </div>
                  <div className="text-right tabular-nums">
                    <div className="font-bold text-slate-100">
                      {formatUsd(solvency.bucket_3_total_usd_pool)}
                    </div>
                    <div className="text-[11px] text-slate-400">
                      FX Mult: <strong>{solvency.fx_vulnerability_multiplier.toFixed(2)}x</strong>
                    </div>
                  </div>
                </div>

                <div
                  className="flex items-center justify-between text-[11px] pt-1 border-t border-slate-800/80 text-slate-300"
                  title={solvency.crypto_cap_formula_note}
                >
                  <span className="inline-flex items-center gap-1 text-slate-400">
                    <Info className="h-3 w-3 text-amber-400" />
                    Crypto Cap (Max {solvency.max_crypto_pct_bucket3.toFixed(0)}% of Total B3 Pool):
                  </span>
                  <span className="font-bold text-amber-300 tabular-nums">
                    {formatUsd(solvency.crypto_cap_usd)}
                  </span>
                </div>
              </div>

              <div className="pt-1 flex items-center justify-between text-xs text-slate-300 border-t border-slate-800 tabular-nums">
                <span>Total Deployable Pool (IDR Surplus + Portfolio):</span>
                <span className="font-bold text-white">
                  {formatUsd(solvency.total_deployable_usd)}
                </span>
              </div>
            </div>
          </>
        )}
      </section>

      {/* 2. UMKM Balance Sheet Inputs: Simple (5 Inputs) vs Advanced CFO Mode + Smart CSV Toolbar */}
      {draft && (
        <section className="rounded-2xl bg-slate-900 border border-slate-800 p-4 space-y-3">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div>
              <h2 className="text-sm font-bold uppercase tracking-wider text-slate-200">
                UMKM Balance Sheet Inputs
              </h2>
              <p className="text-[11px] text-slate-400 truncate">
                {draft.business_name || 'Blank UMKM Workspace'}
              </p>
            </div>
            <div className="flex items-center gap-1.5">
              <a
                href={api.getCsvTemplateUrl(
                  draft.input_mode === 'ADVANCED_CFO' ? 'advanced' : 'simple'
                )}
                download
                className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg text-[11px] font-semibold bg-slate-950 hover:bg-slate-800 text-cyan-300 border border-slate-700"
                title="Download canonical UMKM Treasury CSV template"
              >
                <Download className="h-3.5 w-3.5" />
                Template CSV
              </a>

              <input
                ref={fileInputRef}
                type="file"
                accept=".csv,text/csv"
                onChange={handleFileChange}
                className="hidden"
              />
              <button
                type="button"
                onClick={() => fileInputRef.current?.click()}
                disabled={isSaving}
                className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg text-[11px] font-semibold bg-slate-800 hover:bg-slate-700 text-slate-200 border border-slate-700 cursor-pointer"
                title="Upload canonical template or messy POS / Mekari Jurnal / bank CSV"
              >
                <FileSpreadsheet className="h-3.5 w-3.5 text-emerald-400" />
                Upload CSV
              </button>

              {profile && (
                <button
                  type="button"
                  onClick={() => void onResetWorkspace()}
                  disabled={isSaving}
                  className="inline-flex items-center gap-1 px-2 py-1.5 rounded-lg text-[11px] font-semibold bg-slate-950 hover:bg-rose-950/60 text-slate-400 hover:text-rose-300 border border-slate-800 cursor-pointer"
                  title="Clear workspace back to empty inputs"
                >
                  <RotateCcw className="h-3.5 w-3.5" />
                </button>
              )}
            </div>
          </div>

          {/* Segmented Simple vs Advanced CFO Switch */}
          <div className="grid grid-cols-2 p-1 rounded-xl bg-slate-950 border border-slate-800 text-xs font-bold">
            <button
              type="button"
              onClick={() => setInputMode('SIMPLE')}
              className={`py-1.5 rounded-lg transition-colors cursor-pointer ${
                draft.input_mode !== 'ADVANCED_CFO'
                  ? 'bg-emerald-500 text-slate-950'
                  : 'text-slate-400 hover:text-slate-200'
              }`}
            >
              Simple (5 Inputs)
            </button>
            <button
              type="button"
              onClick={() => setInputMode('ADVANCED_CFO')}
              className={`py-1.5 rounded-lg transition-colors cursor-pointer ${
                draft.input_mode === 'ADVANCED_CFO'
                  ? 'bg-indigo-500 text-white'
                  : 'text-slate-400 hover:text-slate-200'
              }`}
            >
              Advanced CFO Mode
            </button>
          </div>

          <form onSubmit={handleSubmit} className="space-y-3 text-xs">
            <div>
              <label className="block text-[11px] text-slate-400 mb-1">Business Name</label>
              <input
                type="text"
                value={draft.business_name}
                onChange={(e) => handleField('business_name', e.target.value)}
                className="w-full px-2.5 py-1.5 rounded-lg bg-slate-950 border border-slate-800 text-slate-100"
              />
            </div>

            <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5">
              <div>
                <label className="block text-[11px] text-slate-400 mb-1">1. Liquid Cash (IDR)</label>
                <input
                  type="number"
                  step="1"
                  min="0"
                  placeholder="e.g. 150000000"
                  value={isBlankForm && draft.liquid_cash_idr === 0 ? '' : draft.liquid_cash_idr}
                  onChange={(e) => handleField('liquid_cash_idr', e.target.value)}
                  className="w-full px-2.5 py-1.5 rounded-lg bg-slate-950 border border-slate-800 text-slate-100 placeholder-slate-600 tabular-nums"
                />
              </div>
              <div>
                <label className="block text-[11px] text-slate-400 mb-1">2. Monthly OPEX (IDR)</label>
                <input
                  type="number"
                  step="1"
                  min="0"
                  placeholder="e.g. 45000000"
                  value={isBlankForm && draft.monthly_opex_idr === 0 ? '' : draft.monthly_opex_idr}
                  onChange={(e) => handleField('monthly_opex_idr', e.target.value)}
                  className="w-full px-2.5 py-1.5 rounded-lg bg-slate-950 border border-slate-800 text-slate-100 placeholder-slate-600 tabular-nums"
                />
              </div>
              <div>
                <label className="block text-[11px] text-slate-400 mb-1">
                  3. 30-Day Payables (IDR)
                </label>
                <input
                  type="number"
                  step="1"
                  min="0"
                  placeholder="e.g. 20000000"
                  value={isBlankForm && draft.payables_30d_idr === 0 ? '' : draft.payables_30d_idr}
                  onChange={(e) => handleField('payables_30d_idr', e.target.value)}
                  className="w-full px-2.5 py-1.5 rounded-lg bg-slate-950 border border-slate-800 text-slate-100 placeholder-slate-600 tabular-nums"
                />
              </div>
              <div>
                <label className="block text-[11px] text-slate-400 mb-1">
                  4. Revenue StdDev (IDR)
                </label>
                <input
                  type="number"
                  step="1"
                  min="0"
                  placeholder="e.g. 10000000"
                  value={isBlankForm && draft.revenue_stddev_idr === 0 ? '' : draft.revenue_stddev_idr}
                  onChange={(e) => handleField('revenue_stddev_idr', e.target.value)}
                  className="w-full px-2.5 py-1.5 rounded-lg bg-slate-950 border border-slate-800 text-slate-100 placeholder-slate-600 tabular-nums"
                />
              </div>
            </div>

            {draft.input_mode !== 'ADVANCED_CFO' && (
              <div>
                <div className="flex justify-between text-[11px] text-slate-400 mb-1">
                  <label>5. Imported / USD-Linked COGS (%)</label>
                  <span className="font-bold text-amber-300 tabular-nums">
                    {draft.imported_cogs_pct}%
                  </span>
                </div>
                <input
                  type="range"
                  min="0"
                  max="100"
                  step="1"
                  value={draft.imported_cogs_pct}
                  onChange={(e) => handleField('imported_cogs_pct', e.target.value)}
                  className="w-full accent-emerald-500 cursor-pointer"
                />
              </div>
            )}

            {/* Progressive Disclosure: Advanced CFO Mode Drawer */}
            {draft.input_mode === 'ADVANCED_CFO' && adv && (
              <div className="space-y-3 pt-2 border-t border-slate-800">
                {/* Group 1: Liquidity & Covenants */}
                <div className="rounded-xl bg-slate-950 border border-slate-800 p-3 space-y-2">
                  <div className="text-[11px] font-bold uppercase tracking-wider text-indigo-300">
                    A. Liquidity, Covenants &amp; Cash Conversion Cycle
                  </div>
                  <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
                    <div>
                      <label className="block text-[10px] text-slate-400 mb-0.5">
                        30d Accounts Receivable (IDR)
                      </label>
                      <input
                        type="number"
                        min="0"
                        step="1"
                        value={adv.accounts_receivable_30d_idr}
                        onChange={(e) =>
                          updateAdv({
                            accounts_receivable_30d_idr: Math.max(0, Number(e.target.value) || 0),
                          })
                        }
                        className="w-full px-2 py-1 rounded bg-slate-900 border border-slate-800 text-slate-100 tabular-nums"
                      />
                    </div>
                    <div>
                      <label className="block text-[10px] text-slate-400 mb-0.5">
                        AR Collection Haircut (%)
                      </label>
                      <input
                        type="number"
                        min="0"
                        max="100"
                        value={adv.ar_collection_haircut_pct}
                        onChange={(e) =>
                          updateAdv({
                            ar_collection_haircut_pct: Math.min(
                              100,
                              Math.max(0, Number(e.target.value) || 0)
                            ),
                          })
                        }
                        className="w-full px-2 py-1 rounded bg-slate-900 border border-slate-800 text-slate-100 tabular-nums"
                      />
                    </div>
                    <div>
                      <label className="block text-[10px] text-slate-400 mb-0.5">
                        Monthly Debt Service (IDR)
                      </label>
                      <input
                        type="number"
                        min="0"
                        step="500000"
                        value={adv.monthly_debt_service_idr}
                        onChange={(e) =>
                          updateAdv({
                            monthly_debt_service_idr: Math.max(0, Number(e.target.value) || 0),
                          })
                        }
                        className="w-full px-2 py-1 rounded bg-slate-900 border border-slate-800 text-slate-100 tabular-nums"
                      />
                    </div>
                    <div>
                      <label className="block text-[10px] text-slate-400 mb-0.5">
                        Min Bank Covenant (IDR)
                      </label>
                      <input
                        type="number"
                        min="0"
                        step="1"
                        value={adv.min_bank_covenant_idr}
                        onChange={(e) =>
                          updateAdv({
                            min_bank_covenant_idr: Math.max(0, Number(e.target.value) || 0),
                          })
                        }
                        className="w-full px-2 py-1 rounded bg-slate-900 border border-slate-800 text-slate-100 tabular-nums"
                      />
                    </div>
                    <div>
                      <label className="block text-[10px] text-slate-400 mb-0.5">
                        90d Lump-Sums (THR / Tax IDR)
                      </label>
                      <input
                        type="number"
                        min="0"
                        step="1"
                        value={adv.scheduled_90d_outflows_idr}
                        onChange={(e) =>
                          updateAdv({
                            scheduled_90d_outflows_idr: Math.max(0, Number(e.target.value) || 0),
                          })
                        }
                        className="w-full px-2 py-1 rounded bg-slate-900 border border-slate-800 text-slate-100 tabular-nums"
                      />
                    </div>
                    <div>
                      <label className="block text-[10px] text-slate-400 mb-0.5">
                        CCC Days ({cccPreviewMultiplier(adv.cash_conversion_cycle_days)})
                      </label>
                      <input
                        type="number"
                        min="0"
                        max="365"
                        placeholder="e.g. 45"
                        value={adv.cash_conversion_cycle_days ?? ''}
                        onChange={(e) =>
                          updateAdv({
                            cash_conversion_cycle_days:
                              e.target.value === ''
                                ? null
                                : Math.min(365, Math.max(0, Math.round(Number(e.target.value)))),
                          })
                        }
                        className="w-full px-2 py-1 rounded bg-slate-900 border border-slate-800 text-slate-100 tabular-nums"
                      />
                    </div>
                  </div>
                </div>

                {/* Group 2: Multi-Currency COGS vs Export Natural Hedge */}
                <div className="rounded-xl bg-slate-950 border border-slate-800 p-3 space-y-2">
                  <div className="flex items-center justify-between gap-1">
                    <span className="text-[11px] font-bold uppercase tracking-wider text-amber-300">
                      B. Multi-Currency COGS vs. Export Natural Hedge (%)
                    </span>
                    {liveNaturalHedges.length > 0 && (
                      <span className="text-[10px] font-bold px-2 py-0.2 rounded bg-emerald-500/20 text-emerald-300 border border-emerald-500/40">
                        Natural Hedge ({liveNaturalHedges.join(', ')})
                      </span>
                    )}
                  </div>

                  <div className="grid grid-cols-4 gap-1.5 text-[10px] text-center font-semibold text-slate-400">
                    {CURRENCIES.map((c) => (
                      <div key={c} className="space-y-1 bg-slate-900 p-1.5 rounded-lg border border-slate-800">
                        <div className="text-slate-200 font-bold">{c}</div>
                        <div>
                          <span className="block text-[9px] text-slate-400">COGS %</span>
                          <input
                            type="number"
                            min="0"
                            max="100"
                            value={adv.cogs_fx_breakdown?.[c] ?? 0}
                            onChange={(e) =>
                              updateAdvFx('cogs_fx_breakdown', c, e.target.value)
                            }
                            className="w-full text-center py-0.5 rounded bg-slate-950 border border-slate-800 text-slate-100 tabular-nums"
                          />
                        </div>
                        <div>
                          <span className="block text-[9px] text-emerald-400">Export %</span>
                          <input
                            type="number"
                            min="0"
                            max="100"
                            value={adv.export_fx_revenue?.[c] ?? 0}
                            onChange={(e) =>
                              updateAdvFx('export_fx_revenue', c, e.target.value)
                            }
                            className="w-full text-center py-0.5 rounded bg-slate-950 border border-slate-800 text-emerald-300 tabular-nums"
                          />
                        </div>
                        <div className="text-[9px] text-amber-300 tabular-nums">
                          Net:{' '}
                          {Math.max(
                            0,
                            (adv.cogs_fx_breakdown?.[c] ?? 0) - (adv.export_fx_revenue?.[c] ?? 0)
                          ).toFixed(0)}
                          %
                        </div>
                      </div>
                    ))}
                  </div>
                </div>

                {/* Group 3: CFO Risk & Shariah Policy */}
                <div className="rounded-xl bg-slate-950 border border-slate-800 p-3 space-y-2.5">
                  <div className="flex items-center gap-1.5 text-[11px] font-bold uppercase tracking-wider text-cyan-300">
                    <Shield className="h-3.5 w-3.5" />
                    C. CFO Risk &amp; Shariah Policy Overrides
                  </div>

                  <div>
                    <div className="flex justify-between text-[11px] text-slate-400 mb-0.5">
                      <span>Max Crypto Cap (% of Bucket 3 Pool)</span>
                      <span className="font-bold text-amber-300 tabular-nums">
                        {adv.max_crypto_pct_of_bucket3}%
                      </span>
                    </div>
                    <input
                      type="range"
                      min="0"
                      max="20"
                      step="1"
                      value={adv.max_crypto_pct_of_bucket3}
                      onChange={(e) =>
                        updateAdv({ max_crypto_pct_of_bucket3: Number(e.target.value) })
                      }
                      className="w-full accent-amber-400 cursor-pointer"
                    />
                  </div>

                  <div className="flex items-center justify-between gap-3">
                    <div className="flex-1">
                      <label className="block text-[10px] text-slate-400 mb-0.5">
                        Max Position Drawdown Stop Clamp (%)
                      </label>
                      <input
                        type="number"
                        min="1"
                        max="30"
                        step="0.5"
                        value={adv.max_position_drawdown_pct}
                        onChange={(e) =>
                          updateAdv({
                            max_position_drawdown_pct: Math.min(
                              50,
                              Math.max(1, Number(e.target.value) || 8)
                            ),
                          })
                        }
                        className="w-full px-2 py-1 rounded bg-slate-900 border border-slate-800 text-slate-100 tabular-nums"
                      />
                    </div>

                    <label className="inline-flex items-center gap-2 pt-3 cursor-pointer select-none">
                      <input
                        type="checkbox"
                        checked={adv.shariah_compliant_only}
                        onChange={(e) =>
                          updateAdv({ shariah_compliant_only: e.target.checked })
                        }
                        className="accent-emerald-500 h-4 w-4"
                      />
                      <span className="text-[11px] font-semibold text-emerald-300">
                        Shariah-Only (Zero Bond ETFs)
                      </span>
                    </label>
                  </div>
                </div>
              </div>
            )}

            <div>
              <div className="flex justify-between text-[11px] text-slate-400 mb-1">
                <label>Bucket 3 Review Horizon (recheck_days)</label>
                <span className="font-bold text-cyan-300 tabular-nums">
                  {draft.recheck_days ?? 7}d
                </span>
              </div>
              <input
                type="number"
                min="1"
                max="60"
                step="1"
                value={draft.recheck_days ?? 7}
                onChange={(e) => {
                  const val = Math.min(60, Math.max(1, Math.round(Number(e.target.value) || 7)));
                  setDraft({ ...draft, recheck_days: val });
                }}
                className="w-full px-2.5 py-1.5 rounded-lg bg-slate-950 border border-slate-800 text-slate-100 tabular-nums"
              />
            </div>

            {validationError && (
              <div className="rounded-lg bg-rose-950/70 border border-rose-500/50 px-2.5 py-1.5 text-[11px] text-rose-200">
                {validationError}
              </div>
            )}

            <button
              type="submit"
              disabled={isSaving}
              className="w-full inline-flex items-center justify-center gap-1.5 py-2 rounded-xl text-xs font-bold bg-slate-800 hover:bg-slate-700 text-emerald-300 border border-slate-700 transition-colors cursor-pointer"
            >
              <Save className="h-3.5 w-3.5" />
              {isSaving ? 'Recalculating Waterfall...' : 'Update Solvency Waterfall'}
            </button>

            <button
              type="submit"
              disabled={isSaving}
              className="w-full inline-flex items-center justify-center gap-1.5 py-2 rounded-xl text-xs font-bold bg-slate-800 hover:bg-slate-700 text-emerald-300 border border-slate-700 transition-colors cursor-pointer"
            >
              <Save className="h-3.5 w-3.5" />
              {isSaving ? 'Recalculating Waterfall...' : 'Update Solvency Waterfall'}
            </button>
          </form>
        </section>
      )}

      {/* 3. Pluang Cash & Spot Holdings Editor */}
        <PortfolioEditorSection
          valuation={valuation}
          catalog={catalog}
          onSavePortfolio={onSavePortfolio}
          isSaving={isSaving}
        />

      {/* 4. Macro Feed Provenance & Degradation Transparency */}
      {macro && (
        <section className="rounded-2xl bg-slate-900 border border-slate-800 p-4 space-y-2.5">
          <h3 className="text-xs font-bold uppercase tracking-wider text-slate-300">
            Global &amp; Indonesian Feed Provenance
          </h3>
          <div className="grid grid-cols-2 gap-2 text-[11px]">
            {[
              {
                label: macro.bi_jisdor.stale ? 'BI JISDOR (Cached)' : 'BI JISDOR',
                val: macro.bi_jisdor.value?.jisdor_usd_idr
                  ? formatIdr(macro.bi_jisdor.value.jisdor_usd_idr)
                  : 'N/A',
                dp: macro.bi_jisdor,
              },
              {
                label: 'BPS IHK YoY',
                val:
                  macro.bps_cpi_id.value?.ihk_yoy_pct !== undefined
                    ? `${macro.bps_cpi_id.value.ihk_yoy_pct.toFixed(2)}%`
                    : 'N/A',
                dp: macro.bps_cpi_id,
              },
              {
                label: 'US CPI YoY',
                val:
                  macro.cpi.value?.yoy_pct !== undefined
                    ? `${macro.cpi.value.yoy_pct.toFixed(2)}%`
                    : 'N/A',
                dp: macro.cpi,
              },
              {
                label: 'UST 10Y / JGB 10Y',
                val:
                  macro.treasury_10y.value?.yield_pct !== undefined
                    ? `${macro.treasury_10y.value.yield_pct.toFixed(2)}%${
                        macro.treasury_10y.value?.japan_10y_jgb_pct !== undefined
                          ? ` / ${Number(macro.treasury_10y.value.japan_10y_jgb_pct).toFixed(2)}%`
                          : ''
                      }`
                    : 'N/A',
                dp: macro.treasury_10y,
              },
            ].map((item) => (
              <div
                key={item.label}
                className="p-2 rounded-xl bg-slate-950 border border-slate-800 flex flex-col justify-between"
              >
                <div className="flex items-center justify-between gap-1 text-slate-400">
                  <span>{item.label}</span>
                  {item.dp.source_url && (
                    <a
                      href={item.dp.source_url}
                      target="_blank"
                      rel="noreferrer"
                      className="text-cyan-400 hover:text-cyan-300"
                      title={item.dp.note ?? 'Source URL'}
                    >
                      <ExternalLink className="h-3 w-3" />
                    </a>
                  )}
                </div>
                <div className="flex items-baseline justify-between mt-1">
                  <span className="font-bold text-slate-100 tabular-nums">{item.val}</span>
                  <span
                    className={`text-[9px] px-1.5 py-0.2 rounded font-semibold ${
                      !item.dp.available
                        ? 'bg-rose-950 text-rose-300'
                        : item.dp.stale
                        ? 'bg-amber-950/70 text-amber-300'
                        : 'bg-emerald-950/70 text-emerald-300'
                    }`}
                  >
                    {!item.dp.available ? 'UNAVAIL' : item.dp.stale ? 'CACHED' : 'LIVE'}
                  </span>
                </div>
              </div>
            ))}
          </div>
        </section>
      )}
    </div>
  );
};
