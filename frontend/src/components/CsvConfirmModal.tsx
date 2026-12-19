import React, { useState } from 'react';
import { CheckCircle2, FileSpreadsheet, Sparkles, X } from 'lucide-react';
import { formatIdr } from '../format';
import type { CsvUploadAnalysisResponse, UMKMProfile } from '../types';

interface Props {
  preview: CsvUploadAnalysisResponse;
  onConfirm: (editedProfile: UMKMProfile) => Promise<void>;
  onCancel: () => void;
  isSubmitting: boolean;
}

export const CsvConfirmModal: React.FC<Props> = ({
  preview,
  onConfirm,
  onCancel,
  isSubmitting,
}) => {
  const [draft, setDraft] = useState<UMKMProfile>(preview.extracted_profile);

  const updateNum = (key: keyof UMKMProfile, raw: string) => {
    const val = Number(raw);
    setDraft((prev) => ({
      ...prev,
      [key]: Number.isFinite(val) ? Math.max(0, val) : 0,
    }));
  };

  return (
    <div className="fixed inset-0 z-50 bg-slate-950/80 backdrop-blur-sm flex items-center justify-center p-4">
      <div className="w-full max-w-2xl rounded-2xl bg-slate-900 border border-slate-700 shadow-2xl overflow-hidden flex flex-col max-h-[90vh]">
        {/* Header */}
        <div className="px-5 py-3.5 border-b border-slate-800 flex items-center justify-between gap-3 bg-slate-900/95">
          <div className="flex items-center gap-2.5">
            <div className="h-9 w-9 rounded-xl bg-emerald-500/15 border border-emerald-500/40 flex items-center justify-center text-emerald-400">
              <FileSpreadsheet className="h-5 w-5" />
            </div>
            <div>
              <h3 className="text-sm font-bold text-white">
                Confirm Smart-Mapped Financials (Zero Silent Overwrite)
              </h3>
              <div className="flex flex-wrap items-center gap-1.5 mt-0.5 text-[11px]">
                <span className="px-2 py-0.2 rounded bg-indigo-500/20 text-indigo-300 border border-indigo-500/40 font-semibold">
                  {preview.detected_format === 'CASHFLOW_LEDGER'
                    ? 'Cashflow Ledger'
                    : 'Summary Sheet'}
                </span>
                <span className="px-2 py-0.2 rounded bg-cyan-500/20 text-cyan-300 border border-cyan-500/40 font-semibold">
                  {preview.parser_used}
                </span>
                <span className="px-2 py-0.2 rounded bg-emerald-500/20 text-emerald-300 border border-emerald-500/40 font-semibold">
                  Confidence {(preview.confidence * 100).toFixed(0)}%
                </span>
              </div>
            </div>
          </div>
          <button
            type="button"
            onClick={onCancel}
            className="text-slate-400 hover:text-white p-1 cursor-pointer"
          >
            <X className="h-5 w-5" />
          </button>
        </div>

        {/* Scrollable Content */}
        <div className="p-5 overflow-y-auto space-y-4 text-xs">
          {/* Mapped Columns */}
          <div className="rounded-xl bg-slate-950 border border-slate-800 p-3 space-y-2">
            <div className="text-[11px] font-bold uppercase tracking-wider text-slate-300">
              Detected Column Mapping
            </div>
            <div className="flex flex-wrap gap-1.5">
              {Object.entries(preview.column_mapping).map(([srcCol, role]) => (
                <span
                  key={srcCol}
                  className="px-2 py-1 rounded-lg bg-slate-900 border border-slate-800 text-[11px] font-mono text-slate-200"
                >
                  {srcCol} &rarr; <strong className="text-emerald-300">{role}</strong>
                </span>
              ))}
            </div>
            {preview.unmapped_columns.length > 0 && (
              <div className="text-[11px] text-slate-400">
                Ignored non-financial columns: {preview.unmapped_columns.join(', ')}
              </div>
            )}
          </div>

          {/* Python-Derived Calculation Notes */}
          <div className="rounded-xl bg-slate-950 border border-slate-800 p-3 space-y-1.5">
            <div className="flex items-center gap-1.5 text-[11px] font-bold uppercase tracking-wider text-cyan-300">
              <Sparkles className="h-3.5 w-3.5" />
              Deterministic Python / Pandas Derivation Notes
            </div>
            <ul className="list-disc list-inside space-y-1 text-[11px] text-slate-300">
              {preview.derived_metrics_notes.map((note, idx) => (
                <li key={idx}>{note}</li>
              ))}
            </ul>
          </div>

          {/* Editable Extracted Profile Fields */}
          <div className="space-y-2.5">
            <div className="text-[11px] font-bold uppercase tracking-wider text-slate-300">
              Review &amp; Edit Extracted Numbers Before Applying
            </div>

            <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5">
              <div>
                <label className="block text-[11px] text-slate-400 mb-1">Business Name</label>
                <input
                  type="text"
                  value={draft.business_name}
                  onChange={(e) => setDraft({ ...draft, business_name: e.target.value })}
                  className="w-full px-2.5 py-1.5 rounded-lg bg-slate-950 border border-slate-800 text-slate-100"
                />
              </div>
              <div>
                <label className="block text-[11px] text-slate-400 mb-1">Sector</label>
                <input
                  type="text"
                  value={draft.sector}
                  onChange={(e) => setDraft({ ...draft, sector: e.target.value })}
                  className="w-full px-2.5 py-1.5 rounded-lg bg-slate-950 border border-slate-800 text-slate-100"
                />
              </div>

              <div>
                <label className="block text-[11px] text-slate-400 mb-1">
                  Liquid Cash IDR ({formatIdr(draft.liquid_cash_idr, true)})
                </label>
                <input
                  type="number"
                  min="0"
                  step="500000"
                  value={draft.liquid_cash_idr}
                  onChange={(e) => updateNum('liquid_cash_idr', e.target.value)}
                  className="w-full px-2.5 py-1.5 rounded-lg bg-slate-950 border border-slate-800 text-slate-100 tabular-nums"
                />
              </div>

              <div>
                <label className="block text-[11px] text-slate-400 mb-1">
                  Monthly OPEX IDR ({formatIdr(draft.monthly_opex_idr, true)})
                </label>
                <input
                  type="number"
                  min="100000"
                  step="500000"
                  value={draft.monthly_opex_idr}
                  onChange={(e) => updateNum('monthly_opex_idr', e.target.value)}
                  className="w-full px-2.5 py-1.5 rounded-lg bg-slate-950 border border-slate-800 text-slate-100 tabular-nums"
                />
              </div>

              <div>
                <label className="block text-[11px] text-slate-400 mb-1">
                  30-Day Payables IDR ({formatIdr(draft.payables_30d_idr, true)})
                </label>
                <input
                  type="number"
                  min="0"
                  step="500000"
                  value={draft.payables_30d_idr}
                  onChange={(e) => updateNum('payables_30d_idr', e.target.value)}
                  className="w-full px-2.5 py-1.5 rounded-lg bg-slate-950 border border-slate-800 text-slate-100 tabular-nums"
                />
              </div>

              <div>
                <label className="block text-[11px] text-slate-400 mb-1">
                  Revenue StdDev IDR ({formatIdr(draft.revenue_stddev_idr, true)})
                </label>
                <input
                  type="number"
                  min="0"
                  step="500000"
                  value={draft.revenue_stddev_idr}
                  onChange={(e) => updateNum('revenue_stddev_idr', e.target.value)}
                  className="w-full px-2.5 py-1.5 rounded-lg bg-slate-950 border border-slate-800 text-slate-100 tabular-nums"
                />
              </div>

              <div className="sm:col-span-2">
                <label className="block text-[11px] text-slate-400 mb-1">
                  Imported / USD-Linked COGS (%): <strong>{draft.imported_cogs_pct}%</strong>
                </label>
                <input
                  type="number"
                  min="0"
                  max="100"
                  step="0.5"
                  value={draft.imported_cogs_pct}
                  onChange={(e) => updateNum('imported_cogs_pct', e.target.value)}
                  className="w-full px-2.5 py-1.5 rounded-lg bg-slate-950 border border-slate-800 text-slate-100 tabular-nums"
                />
              </div>
            </div>
          </div>
        </div>

        {/* Footer Actions */}
        <div className="px-5 py-3.5 border-t border-slate-800 bg-slate-900/95 flex items-center justify-end gap-2.5">
          <button
            type="button"
            disabled={isSubmitting}
            onClick={onCancel}
            className="px-4 py-2 rounded-xl text-xs font-semibold bg-slate-800 hover:bg-slate-700 text-slate-300 border border-slate-700 cursor-pointer"
          >
            Cancel
          </button>
          <button
            type="button"
            disabled={isSubmitting}
            onClick={() => onConfirm(draft)}
            className="inline-flex items-center gap-1.5 px-5 py-2 rounded-xl text-xs font-bold bg-emerald-500 hover:bg-emerald-400 text-slate-950 cursor-pointer"
          >
            <CheckCircle2 className="h-4 w-4" />
            {isSubmitting ? 'Applying...' : 'Apply to Solvency Waterfall'}
          </button>
        </div>
      </div>
    </div>
  );
};
