import { getAuthHeaders, getSseAuthQuery } from './firebase';

const RAW_BASE = (import.meta.env.VITE_API_BASE_URL as string | undefined) ?? '';
export const API_BASE_URL = RAW_BASE.replace(/\/+$/, '');

export function apiUrl(path: string): string {
  const clean = path.startsWith('/') ? path : `/${path}`;
  return `${API_BASE_URL}${clean}`;
}

export async function apiUrlWithAuth(path: string): Promise<string> {
  const base = apiUrl(path);
  const authQuery = await getSseAuthQuery();
  const sep = base.includes('?') ? '&' : '?';
  return `${base}${sep}${authQuery}`;
}

async function requestJson<T>(path: string, init?: RequestInit): Promise<T> {
  const authHeaders = await getAuthHeaders();
  const resp = await fetch(apiUrl(path), {
    ...init,
    headers: {
      ...authHeaders,
      ...(init?.body instanceof FormData ? {} : { 'Content-Type': 'application/json' }),
      ...(init?.headers ?? {}),
    },
  });

  if (!resp.ok) {
    let errText = `HTTP ${resp.status}`;
    try {
      const data = (await resp.json()) as { detail?: string };
      if (data.detail) errText = data.detail;
    } catch {
      // ignore json parse failure
    }
    throw new Error(errText);
  }
  return (await resp.json()) as T;
}

import type {
  AgentTraceEvent,
  AuditLogEntry,
  CsvUploadAnalysisResponse,
  ExecutionProposal,
  HealthResponse,
  MacroCatalyst,
  MacroSnapshot,
  ScenarioMeta,
  SolvencyAssessment,
  UMKMProfile,
  Valuation,
  PluangCatalogAsset,
  PortfolioUpdatePayload
} from './types';

export const api = {
  getHealth: () => requestJson<HealthResponse>('/api/health'),

  getScenarios: () => requestJson<{ scenarios: ScenarioMeta[] }>('/api/scenarios'),

  loadScenario: (scenarioId: string) =>
    requestJson<{
      scenario_id: string;
      profile: UMKMProfile;
      valuation: Valuation;
      solvency: SolvencyAssessment;
    }>(`/api/scenarios/${encodeURIComponent(scenarioId)}/load`, { method: 'POST' }),

  getPortfolio: () =>
    requestJson<{
      initialized?: boolean;
      valuation: Valuation;
      solvency: SolvencyAssessment | null;
    }>('/api/portfolio'),

  getProfile: () =>
    requestJson<{
      initialized?: boolean;
      profile: UMKMProfile | null;
      solvency: SolvencyAssessment | null;
    }>('/api/umkm/profile'),

  updateProfile: (profile: UMKMProfile) =>
    requestJson<{
      profile: UMKMProfile;
      solvency: SolvencyAssessment;
    }>('/api/umkm/profile', {
      method: 'PUT',
      body: JSON.stringify(profile),
    }),

  getPluangCatalog: (q = '', assetClass?: string) => {
    const params = new URLSearchParams();
    if (q.trim()) params.set('q', q.trim());
    if (assetClass) params.set('asset_class', assetClass);
    const qs = params.toString();
    return requestJson<{ assets: PluangCatalogAsset[] }>(
      `/api/catalog/pluang${qs ? `?${qs}` : ''}`
    );
  },

  getCatalogQuote: (ticker: string, assetClass = 'US_EQUITY') =>
    requestJson<{
      ticker: string;
      asset_class: string;
      price_usd: number | null;
      price_idr: number | null;
      usdidr: number;
      source: string;
    }>(
      `/api/catalog/quote?ticker=${encodeURIComponent(ticker)}&asset_class=${encodeURIComponent(assetClass)}`
    ),

  updatePortfolio: (payload: PortfolioUpdatePayload) =>
    requestJson<{
      initialized?: boolean;
      valuation: Valuation;
      solvency: SolvencyAssessment | null;
    }>('/api/portfolio', {
      method: 'PUT',
      body: JSON.stringify(payload),
    }),

  resetWorkspace: () =>
    requestJson<{ status: string; initialized: boolean }>('/api/workspace/reset', {
      method: 'POST',
    }),

  getCsvTemplateUrl: (mode: 'simple' | 'advanced' = 'simple') =>
    apiUrl(`/api/umkm/csv-template?mode=${encodeURIComponent(mode)}`),

  uploadCsv: (file: File) => {
    const fd = new FormData();
    fd.append('file', file);
    return requestJson<CsvUploadAnalysisResponse>('/api/umkm/upload-csv', {
      method: 'POST',
      body: fd,
    });
  },

  confirmCsv: (profile: UMKMProfile, parserUsed: string, detectedFormat: string) =>
    requestJson<{
      status: string;
      profile: UMKMProfile;
      solvency: SolvencyAssessment;
    }>('/api/umkm/confirm-csv', {
      method: 'POST',
      body: JSON.stringify({
        profile,
        parser_used: parserUsed,
        detected_format: detectedFormat,
      }),
    }),

  getMacro: () =>
    requestJson<{
      snapshot: MacroSnapshot;
      catalysts: MacroCatalyst[];
    }>('/api/macro'),

  runAgent: (goal: string, capOverridePct?: number, recheckDays?: number) =>
    requestJson<{
      run_id: string;
      agent_engine: string;
      fallback_reason: string | null;
      proposal: ExecutionProposal;
      events: AgentTraceEvent[];
    }>('/api/agent/run', {
      method: 'POST',
      body: JSON.stringify({
        goal,
        ...(capOverridePct !== undefined ? { cap_override_pct: capOverridePct } : {}),
        ...(recheckDays !== undefined ? { recheck_days: recheckDays } : {}),
      }),
    }),

  getLatestRun: () =>
    requestJson<{ run_id: string | null; events: AgentTraceEvent[] }>('/api/agent/runs/latest'),

  getRunEvents: (runId: string) =>
    requestJson<{ run_id: string; events: AgentTraceEvent[] }>(
      `/api/agent/runs/${encodeURIComponent(runId)}`
    ),

  getProposals: () => requestJson<{ proposals: ExecutionProposal[] }>('/api/proposals'),

  approveProposal: (proposalId: string, reason = 'Approved by UMKM treasury operator') =>
    requestJson<{
      proposal: ExecutionProposal;
      idempotent_replay: boolean;
      aborted: boolean;
    }>(`/api/proposals/${encodeURIComponent(proposalId)}/approve`, {
      method: 'POST',
      body: JSON.stringify({ reason }),
    }),

  rejectProposal: (proposalId: string, reason = 'Rejected by UMKM treasury operator') =>
    requestJson<{ proposal: ExecutionProposal }>(
      `/api/proposals/${encodeURIComponent(proposalId)}/reject`,
      {
        method: 'POST',
        body: JSON.stringify({ reason }),
      }
    ),

  modifyProposalCap: (proposalId: string, maxDeployedCapPct: number, reason: string) =>
    requestJson<{
      superseded_proposal_id: string;
      run_id: string;
      proposal: ExecutionProposal;
      events: AgentTraceEvent[];
    }>(`/api/proposals/${encodeURIComponent(proposalId)}/modify-cap`, {
      method: 'POST',
      body: JSON.stringify({
        max_deployed_cap_pct: maxDeployedCapPct,
        reason,
      }),
    }),

  setDrift: (enabled: boolean, driftPct = 0.025) =>
    requestJson<{ enabled: boolean; drift_pct: number }>('/api/demo/drift', {
      method: 'POST',
      body: JSON.stringify({ enabled, drift_pct: driftPct }),
    }),

  getAuditLog: () => requestJson<{ entries: AuditLogEntry[] }>('/api/audit-log'),
};
