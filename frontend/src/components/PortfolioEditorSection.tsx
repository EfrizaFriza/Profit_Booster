import React, { useEffect, useMemo, useState } from 'react';
import { Pencil, Plus, Save, Search, Trash2, TrendingUp, X } from 'lucide-react';
import { api } from '../api';
import { formatIdr, formatPct, formatUsd } from '../format';
import type {
  HoldingInputItem,
  PluangCatalogAsset,
  PortfolioUpdatePayload,
  Valuation,
} from '../types';

interface Props {
  valuation: Valuation | null;
  catalog: PluangCatalogAsset[];
  onSavePortfolio: (payload: PortfolioUpdatePayload) => Promise<void>;
  isSaving: boolean;
}

type SpotClass = PluangCatalogAsset['asset_class'];

interface DraftHoldingRow {
  id: string;
  ticker: string;
  asset_class: SpotClass;
  input_mode: 'VALUE' | 'UNITS';
  value_amount: string;
  value_currency: 'IDR' | 'USD';
  units: string;
  avg_cost_usd: string;
  live_price_usd: number | null;
  quote_source: string;
}

const ASSET_CLASSES: { value: SpotClass; label: string }[] = [
  { value: 'US_EQUITY', label: 'US ETF / Stock' },
  { value: 'IDX_EQUITY', label: 'IDX Stock (BEI)' },
  { value: 'CRYPTO', label: 'Spot Crypto' },
  { value: 'DIGITAL_GOLD', label: 'Pluang Gold' },
  { value: 'MUTUAL_FUND', label: 'Mutual Fund' },
];

function inferDefaultCurrency(ac: string): 'IDR' | 'USD' {
  return ac === 'IDX_EQUITY' || ac === 'DIGITAL_GOLD' || ac === 'MUTUAL_FUND' ? 'IDR' : 'USD';
}

function normalizeSpotClass(raw: string | null | undefined): SpotClass {
  const up = (raw || 'US_EQUITY').toUpperCase();
  if (
    up === 'US_EQUITY' ||
    up === 'IDX_EQUITY' ||
    up === 'CRYPTO' ||
    up === 'DIGITAL_GOLD' ||
    up === 'MUTUAL_FUND'
  ) {
    return up;
  }
  return 'US_EQUITY';
}

export const PortfolioEditorSection: React.FC<Props> = ({
  valuation,
  catalog,
  onSavePortfolio,
  isSaving,
}) => {
  const [isEditing, setIsEditing] = useState(false);
  const [cashUsdStr, setCashUsdStr] = useState('');
  const [rows, setRows] = useState<DraftHoldingRow[]>([]);
  const [searchQuery, setSearchQuery] = useState('');
  const [customClass, setCustomClass] = useState<SpotClass>('US_EQUITY');
  const [formError, setFormError] = useState<string | null>(null);

  const fxRate = valuation?.usdidr && valuation.usdidr > 0 ? valuation.usdidr : 18400;

  const hydrateEditorFromValuation = () => {
    setFormError(null);
    const cash = valuation?.cash_usd ?? 0;
    setCashUsdStr(cash > 0 ? String(Number(cash.toFixed(2))) : '');
    const initialRows: DraftHoldingRow[] = (valuation?.positions ?? []).map((pos, idx) => {
      const ac = normalizeSpotClass(pos.asset_class);
      const ccy = inferDefaultCurrency(ac);
      const valAmt = ccy === 'IDR' ? Math.round(pos.market_value_idr) : Number(pos.market_value.toFixed(2));
      return {
        id: `${pos.ticker}-${idx}`,
        ticker: pos.ticker.toUpperCase(),
        asset_class: ac,
        input_mode: 'VALUE',
        value_amount: valAmt > 0 ? String(valAmt) : '',
        value_currency: ccy,
        units: String(Number(pos.units.toFixed(6))),
        avg_cost_usd: pos.avg_cost > 0 ? String(Number(pos.avg_cost.toFixed(4))) : '',
        live_price_usd: pos.price ?? pos.avg_cost ?? null,
        quote_source: pos.price_source,
      };
    });
    setRows(initialRows);
  };

  useEffect(() => {
    if (!isEditing) {
      hydrateEditorFromValuation();
    }
  }, [valuation, isEditing]);

  const filteredCatalog = useMemo(() => {
    const q = searchQuery.trim().toLowerCase();
    const existing = new Set(rows.map((r) => r.ticker.toUpperCase()));
    return catalog
      .filter((a) => !existing.has(a.symbol.toUpperCase()))
      .filter(
        (a) =>
          !q ||
          a.symbol.toLowerCase().includes(q) ||
          a.name.toLowerCase().includes(q) ||
          a.asset_class.toLowerCase().includes(q)
      )
      .slice(0, 8);
  }, [catalog, rows, searchQuery]);

  const cleanedQueryTicker = searchQuery
    .trim()
    .toUpperCase()
    .replace(/[^A-Z0-9._-]/g, '');

  const exactCatalogMatch = useMemo(
    () => catalog.some((a) => a.symbol.toUpperCase() === cleanedQueryTicker),
    [catalog, cleanedQueryTicker]
  );

  const addHoldingRow = async (symbol: string, assetClass: SpotClass, fallbackPx?: number | null) => {
    const sym = symbol.trim().toUpperCase();
    if (!sym) return;
    if (rows.some((r) => r.ticker === sym)) {
      setSearchQuery('');
      return;
    }
    const rowId = `${sym}-${Date.now()}`;
    const ccy = inferDefaultCurrency(assetClass);
    const newRow: DraftHoldingRow = {
      id: rowId,
      ticker: sym,
      asset_class: assetClass,
      input_mode: 'VALUE',
      value_amount: '',
      value_currency: ccy,
      units: '',
      avg_cost_usd: fallbackPx ? String(fallbackPx) : '',
      live_price_usd: fallbackPx ?? null,
      quote_source: fallbackPx ? 'catalog' : 'loading',
    };
    setRows((prev) => [...prev, newRow]);
    setSearchQuery('');
    setFormError(null);

    try {
      const q = await api.getCatalogQuote(sym, assetClass);
      setRows((prev) =>
        prev.map((r) =>
          r.id === rowId
            ? {
                ...r,
                live_price_usd: q.price_usd,
                quote_source: q.source,
                avg_cost_usd: r.avg_cost_usd || (q.price_usd ? String(q.price_usd) : ''),
              }
            : r
        )
      );
    } catch {
      setRows((prev) =>
        prev.map((r) => (r.id === rowId ? { ...r, quote_source: 'manual' } : r))
      );
    }
  };

  const updateRow = (id: string, patch: Partial<DraftHoldingRow>) => {
    setRows((prev) => prev.map((r) => (r.id === id ? { ...r, ...patch } : r)));
  };

  const removeRow = (id: string) => {
    setRows((prev) => prev.filter((r) => r.id !== id));
  };

  const handleSave = async (e: React.FormEvent) => {
    e.preventDefault();
    setFormError(null);
    const cashUsd = cashUsdStr.trim() === '' ? 0 : Number(cashUsdStr);
    if (!Number.isFinite(cashUsd) || cashUsd < 0) {
      setFormError('Broker USD cash must be a non-negative number.');
      return;
    }

    const holdingsPayload: HoldingInputItem[] = [];
    for (const r of rows) {
      if (r.input_mode === 'VALUE') {
        const amt = Number(r.value_amount);
        if (!Number.isFinite(amt) || amt <= 0) {
          setFormError(`Enter a positive value for ${r.ticker} (or remove the row).`);
          return;
        }
        const costOpt = r.avg_cost_usd.trim() !== '' ? Number(r.avg_cost_usd) : undefined;
        holdingsPayload.push({
          ticker: r.ticker,
          asset_class: r.asset_class,
          input_mode: 'VALUE',
          value_amount: amt,
          value_currency: r.value_currency,
          ...(costOpt && costOpt > 0 ? { avg_cost_usd: costOpt } : {}),
        });
      } else {
        const u = Number(r.units);
        if (!Number.isFinite(u) || u <= 0) {
          setFormError(`Enter positive units for ${r.ticker} (or remove the row).`);
          return;
        }
        const costOpt = r.avg_cost_usd.trim() !== '' ? Number(r.avg_cost_usd) : undefined;
        holdingsPayload.push({
          ticker: r.ticker,
          asset_class: r.asset_class,
          input_mode: 'UNITS',
          units: u,
          ...(costOpt && costOpt > 0 ? { avg_cost_usd: costOpt } : {}),
        });
      }
    }

    try {
      await onSavePortfolio({
        cash_usd: cashUsd,
        cash_idr: valuation?.cash_idr ?? 0,
        holdings: holdingsPayload,
      });
      setIsEditing(false);
    } catch (err: unknown) {
      setFormError(err instanceof Error ? err.message : 'Failed to save portfolio');
    }
  };

  return (
    <section className="rounded-2xl bg-slate-900 border border-slate-800 p-4 space-y-3">
      <div className="flex items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <TrendingUp className="h-4 w-4 text-cyan-400" />
          <h2 className="text-sm font-bold uppercase tracking-wider text-slate-200">
            Pluang Cash &amp; Spot Holdings
          </h2>
        </div>

        <div className="flex items-center gap-2">
          {!isEditing && valuation && (
            <span className="text-xs font-semibold text-slate-300 tabular-nums">
              USD Cash: {formatUsd(valuation.cash_usd)}
            </span>
          )}
          <button
            type="button"
            onClick={() => {
              if (!isEditing) hydrateEditorFromValuation();
              setIsEditing((v) => !v);
            }}
            className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg text-[11px] font-semibold bg-slate-800 hover:bg-slate-700 text-cyan-300 border border-slate-700 cursor-pointer"
          >
            {isEditing ? (
              <>
                <X className="h-3 w-3" /> Cancel
              </>
            ) : (
              <>
                <Pencil className="h-3 w-3" /> Edit
              </>
            )}
          </button>
        </div>
      </div>

      {isEditing ? (
        <form onSubmit={handleSave} className="space-y-3 text-xs">
          {/* Broker USD Cash */}
          <div>
            <label className="block text-[11px] text-slate-400 mb-1">
              Pluang Idle USD Cash Balance (USD)
            </label>
            <input
              type="number"
              min="0"
              step="0.01"
              placeholder="e.g. 250.00 (leave blank if $0)"
              value={cashUsdStr}
              onChange={(e) => setCashUsdStr(e.target.value)}
              className="w-full px-2.5 py-1.5 rounded-lg bg-slate-950 border border-slate-800 text-slate-100 tabular-nums placeholder-slate-600"
            />
          </div>

          {/* Search Catalog or Add Custom Ticker */}
          <div className="rounded-xl bg-slate-950 border border-slate-800 p-2.5 space-y-2">
            <div className="relative">
              <Search className="h-3.5 w-3.5 text-slate-500 absolute left-2.5 top-1/2 -translate-y-1/2" />
              <input
                type="text"
                value={searchQuery}
                onChange={(e) => setSearchQuery(e.target.value)}
                placeholder="Search Pluang spot asset (SGOV, BBCA, SOL, NVDA, PLUANG_GOLD) or type custom ticker..."
                className="w-full pl-8 pr-2.5 py-1.5 rounded-lg bg-slate-900 border border-slate-800 text-slate-100 placeholder-slate-500 text-xs"
              />
            </div>

            {searchQuery.trim().length > 0 && (
              <div className="space-y-1 max-h-44 overflow-y-auto">
                {filteredCatalog.map((item) => (
                  <button
                    key={item.symbol}
                    type="button"
                    onClick={() =>
                      void addHoldingRow(item.symbol, item.asset_class, item.fallback_price_usd)
                    }
                    className="w-full flex items-center justify-between gap-2 px-2 py-1.5 rounded-lg bg-slate-900 hover:bg-slate-800 border border-slate-800 text-left cursor-pointer"
                  >
                    <div className="min-w-0">
                      <span className="font-bold text-white">{item.symbol}</span>
                      <span className="text-[11px] text-slate-400 ml-2 truncate">{item.name}</span>
                    </div>
                    <span className="text-[10px] font-semibold px-1.5 py-0.5 rounded bg-slate-950 text-cyan-300 border border-slate-700 shrink-0">
                      {item.asset_class}
                    </span>
                  </button>
                ))}

                {cleanedQueryTicker.length >= 2 && !exactCatalogMatch && (
                  <div className="flex flex-wrap items-center gap-1.5 p-2 rounded-lg bg-indigo-950/40 border border-indigo-500/40">
                    <span className="text-[11px] text-indigo-200 font-semibold">
                      Custom spot ticker: <strong>{cleanedQueryTicker}</strong>
                    </span>
                    <select
                      value={customClass}
                      onChange={(e) => setCustomClass(e.target.value as SpotClass)}
                      className="px-2 py-1 rounded bg-slate-950 border border-slate-700 text-[11px] text-slate-100"
                    >
                      {ASSET_CLASSES.map((c) => (
                        <option key={c.value} value={c.value}>
                          {c.label}
                        </option>
                      ))}
                    </select>
                    <button
                      type="button"
                      onClick={() => void addHoldingRow(cleanedQueryTicker, customClass)}
                      className="ml-auto inline-flex items-center gap-1 px-2.5 py-1 rounded bg-indigo-500 hover:bg-indigo-400 text-white text-[11px] font-bold cursor-pointer"
                    >
                      <Plus className="h-3 w-3" /> Add
                    </button>
                  </div>
                )}
              </div>
            )}

            {searchQuery.trim().length === 0 && (
              <div className="flex flex-wrap gap-1.5">
                {['SGOV', 'GLD', 'BTC', 'SOL', 'BBCA', 'PLUANG_GOLD', 'NVDA'].map((sym) => {
                  const found = catalog.find((c) => c.symbol === sym);
                  if (!found || rows.some((r) => r.ticker === sym)) return null;
                  return (
                    <button
                      key={sym}
                      type="button"
                      onClick={() =>
                        void addHoldingRow(found.symbol, found.asset_class, found.fallback_price_usd)
                      }
                      className="inline-flex items-center gap-1 px-2 py-0.5 rounded-md bg-slate-900 hover:bg-slate-800 border border-slate-800 text-[10px] font-semibold text-slate-300 cursor-pointer"
                    >
                      <Plus className="h-2.5 w-2.5 text-emerald-400" />
                      {sym}
                    </button>
                  );
                })}
              </div>
            )}
          </div>

          {/* Active Editable Holding Rows */}
          <div className="space-y-2">
            {rows.map((row) => {
              const valNum = Number(row.value_amount) || 0;
              const valUsd = row.value_currency === 'IDR' ? valNum / fxRate : valNum;
              const derivedUnits =
                row.live_price_usd && row.live_price_usd > 0 && valUsd > 0
                  ? valUsd / row.live_price_usd
                  : null;

              return (
                <div
                  key={row.id}
                  className="rounded-xl bg-slate-950 border border-slate-800 p-2.5 space-y-2"
                >
                  <div className="flex items-center justify-between gap-2">
                    <div className="flex items-center gap-1.5">
                      <span className="font-bold text-white">{row.ticker}</span>
                      <span className="text-[10px] px-1.5 py-0.2 rounded bg-slate-900 text-cyan-300 border border-slate-700">
                        {row.asset_class}
                      </span>
                    </div>

                    <div className="flex items-center gap-1.5">
                      <div className="inline-flex rounded-lg bg-slate-900 border border-slate-800 p-0.5 text-[10px] font-bold">
                        <button
                          type="button"
                          onClick={() => updateRow(row.id, { input_mode: 'VALUE' })}
                          className={`px-1.5 py-0.5 rounded cursor-pointer ${
                            row.input_mode === 'VALUE'
                              ? 'bg-emerald-500 text-slate-950'
                              : 'text-slate-400 hover:text-white'
                          }`}
                        >
                          By Value
                        </button>
                        <button
                          type="button"
                          onClick={() => updateRow(row.id, { input_mode: 'UNITS' })}
                          className={`px-1.5 py-0.5 rounded cursor-pointer ${
                            row.input_mode === 'UNITS'
                              ? 'bg-indigo-500 text-white'
                              : 'text-slate-400 hover:text-white'
                          }`}
                        >
                          Exact Units
                        </button>
                      </div>
                      <button
                        type="button"
                        onClick={() => removeRow(row.id)}
                        className="text-slate-500 hover:text-rose-400 cursor-pointer"
                        title="Remove holding"
                      >
                        <Trash2 className="h-3.5 w-3.5" />
                      </button>
                    </div>
                  </div>

                  {row.input_mode === 'VALUE' ? (
                    <div className="space-y-1">
                      <div className="flex items-center gap-1.5">
                        <select
                          value={row.value_currency}
                          onChange={(e) =>
                            updateRow(row.id, {
                              value_currency: e.target.value as 'IDR' | 'USD',
                            })
                          }
                          className="px-2 py-1.5 rounded-lg bg-slate-900 border border-slate-800 text-slate-200 font-bold"
                        >
                          <option value="IDR">IDR</option>
                          <option value="USD">USD</option>
                        </select>
                        <input
                          type="number"
                          min="0"
                          step="any"
                          placeholder={
                            row.value_currency === 'IDR' ? 'Current value (Rp)' : 'Current value ($)'
                          }
                          value={row.value_amount}
                          onChange={(e) => updateRow(row.id, { value_amount: e.target.value })}
                          className="flex-1 px-2.5 py-1.5 rounded-lg bg-slate-900 border border-slate-800 text-slate-100 tabular-nums placeholder-slate-600"
                        />
                      </div>
                      <div className="flex items-center justify-between text-[10px] text-slate-400 tabular-nums">
                        <span>
                          {row.live_price_usd
                            ? `Ref: ${formatUsd(row.live_price_usd)} (${row.quote_source})`
                            : 'No live quote — units default to 1:1 USD'}
                        </span>
                        {derivedUnits !== null && (
                          <span className="text-emerald-300 font-semibold">
                            &approx; {derivedUnits.toFixed(derivedUnits < 1 ? 6 : 3)} units
                          </span>
                        )}
                      </div>
                    </div>
                  ) : (
                    <div className="grid grid-cols-2 gap-2">
                      <div>
                        <label className="block text-[10px] text-slate-400 mb-0.5">
                          Exact Units / Shares
                        </label>
                        <input
                          type="number"
                          min="0"
                          step="any"
                          placeholder="e.g. 0.015"
                          value={row.units}
                          onChange={(e) => updateRow(row.id, { units: e.target.value })}
                          className="w-full px-2 py-1 rounded-lg bg-slate-900 border border-slate-800 text-slate-100 tabular-nums"
                        />
                      </div>
                      <div>
                        <label className="block text-[10px] text-slate-400 mb-0.5">
                          Avg Cost (USD, opt.)
                        </label>
                        <input
                          type="number"
                          min="0"
                          step="any"
                          placeholder={row.live_price_usd ? String(row.live_price_usd) : 'Live price'}
                          value={row.avg_cost_usd}
                          onChange={(e) => updateRow(row.id, { avg_cost_usd: e.target.value })}
                          className="w-full px-2 py-1 rounded-lg bg-slate-900 border border-slate-800 text-slate-100 tabular-nums"
                        />
                      </div>
                    </div>
                  )}
                </div>
              );
            })}

            {rows.length === 0 && (
              <div className="text-[11px] text-slate-500 text-center py-2">
                No Pluang holdings added yet. Use the search box above or leave empty if 100% cash.
              </div>
            )}
          </div>

          {formError && (
            <div className="rounded-lg bg-rose-950/70 border border-rose-500/50 px-2.5 py-1.5 text-[11px] text-rose-200">
              {formError}
            </div>
          )}

          <button
            type="submit"
            disabled={isSaving}
            className="w-full inline-flex items-center justify-center gap-1.5 py-2 rounded-xl text-xs font-bold bg-cyan-500 hover:bg-cyan-400 disabled:bg-slate-700 text-slate-950 transition-colors cursor-pointer"
          >
            <Save className="h-3.5 w-3.5" />
            {isSaving ? 'Saving Pluang Portfolio...' : 'Save Cash & Holdings'}
          </button>
        </form>
      ) : (
        <div className="overflow-x-auto">
          <table className="w-full text-xs text-left">
            <thead>
              <tr className="border-b border-slate-800 text-[11px] text-slate-400">
                <th className="py-1.5">Asset</th>
                <th className="py-1.5 text-right">Units / Price</th>
                <th className="py-1.5 text-right">Value (USD / IDR)</th>
                <th className="py-1.5 text-right">Wt / PnL</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-800/70 tabular-nums">
              {valuation?.positions.map((pos) => (
                <tr key={pos.ticker}>
                  <td className="py-2 pr-2">
                    <div className="font-bold text-slate-100">{pos.ticker}</div>
                    <span
                      className={`inline-block text-[10px] px-1.5 py-0.2 rounded border ${
                        pos.stale
                          ? 'bg-amber-950/60 text-amber-300 border-amber-700/60'
                          : 'bg-slate-800 text-slate-300 border-slate-700'
                      }`}
                    >
                      {pos.stale ? 'STALE' : pos.price_source.toUpperCase()}
                    </span>
                  </td>
                  <td className="py-2 px-1 text-right">
                    <div className="text-slate-200">
                      {pos.units.toFixed(pos.units < 1 ? 5 : 2)}
                    </div>
                    <div className="text-[11px] text-slate-400">{formatUsd(pos.price)}</div>
                  </td>
                  <td className="py-2 px-1 text-right">
                    <div className="font-semibold text-slate-100">
                      {formatUsd(pos.market_value)}
                    </div>
                    <div className="text-[11px] text-slate-400">
                      {formatIdr(pos.market_value_idr, true)}
                    </div>
                  </td>
                  <td className="py-2 pl-1 text-right">
                    <div className="text-slate-200">{formatPct(pos.weight_pct, 1)}</div>
                    <div
                      className={`text-[11px] font-medium ${
                        pos.unrealized_pnl >= 0 ? 'text-emerald-400' : 'text-rose-400'
                      }`}
                    >
                      {formatPct(pos.unrealized_pnl_pct, 1, true)}
                    </div>
                  </td>
                </tr>
              ))}
              {(!valuation || valuation.positions.length === 0) && (
                <tr>
                  <td colSpan={4} className="py-4 text-center space-y-2">
                    <div className="text-slate-400">No Pluang spot holdings recorded yet.</div>
                    <button
                      type="button"
                      onClick={() => {
                        hydrateEditorFromValuation();
                        setIsEditing(true);
                      }}
                      className="inline-flex items-center gap-1 px-3 py-1.5 rounded-lg bg-slate-800 hover:bg-slate-700 text-cyan-300 border border-slate-700 text-[11px] font-semibold cursor-pointer"
                    >
                      <Plus className="h-3.5 w-3.5" /> Add Broker Cash &amp; Holdings
                    </button>
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
};
