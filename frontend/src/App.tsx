import React, { useCallback, useEffect, useRef, useState } from 'react';
import { api, apiUrlWithAuth } from './api';
import { CenterHitlColumn } from './components/CenterHitlColumn';
import { CsvConfirmModal } from './components/CsvConfirmModal';
import { LeftSolvencyColumn } from './components/LeftSolvencyColumn';
import { RightTraceColumn } from './components/RightTraceColumn';
import { TopScenarioBar } from './components/TopScenarioBar';
import { AuthModal } from './components/AuthModal';
import { initAuth } from './firebase';
import type {
  AgentTraceEvent,
  AuditLogEntry,
  CsvUploadAnalysisResponse,
  ExecutionProposal,
  HealthResponse,
  MacroSnapshot,
  ScenarioMeta,
  SolvencyAssessment,
  UMKMProfile,
  Valuation,
  AuthUserState,
  PluangCatalogAsset,
  PortfolioUpdatePayload
} from './types';

const DEFAULT_GOAL_BY_SCENARIO: Record<string, string> = {
  preset_1_roastery_hedge:
    "Protect my Bandung coffee roastery's idle cash against USD/IDR bean import inflation without risking supplier payroll.",
  preset_2_equipment_recall:
    'Emergency Rp 26M boiler repair drained bank cash below our payroll runway floor — restore Bucket 1 IDR solvency at lowest tax/fee cost.',
  preset_3_calm_hold:
    'Review weekly spice-packaging treasury allocation and avoid unnecessary trading fees if drift is minor.',
};

export const App: React.FC = () => {
  const [catalog, setCatalog] = useState<PluangCatalogAsset[]>([]);
  const [health, setHealth] = useState<HealthResponse | null>(null);
  const [authUser, setAuthUser] = useState<AuthUserState | null>(null);
  const [showAuthModal, setShowAuthModal] = useState(false);
  const [recheckDays, setRecheckDays] = useState<number>(7);
  const [scenarios, setScenarios] = useState<ScenarioMeta[]>([]);
  const [activeScenarioId, setActiveScenarioId] = useState<string | null>(null);
  const [goal, setGoal] = useState<string>(
    'Protect operational IDR payroll runway and hedge idle excess surplus against USD/IDR & inflation risk.'
  );

  const [profile, setProfile] = useState<UMKMProfile | null>(null);
  const [solvency, setSolvency] = useState<SolvencyAssessment | null>(null);
  const [valuation, setValuation] = useState<Valuation | null>(null);
  const [macro, setMacro] = useState<MacroSnapshot | null>(null);

  const [proposal, setProposal] = useState<ExecutionProposal | null>(null);
  const [auditLog, setAuditLog] = useState<AuditLogEntry[]>([]);
  const [runId, setRunId] = useState<string | null>(null);
  const [traceEvents, setTraceEvents] = useState<AgentTraceEvent[]>([]);
  const [csvPreview, setCsvPreview] = useState<CsvUploadAnalysisResponse | null>(null);

  const [isRunningAgent, setIsRunningAgent] = useState(false);
  const [isLoadingScenario, setIsLoadingScenario] = useState(false);
  const [isSavingProfile, setIsSavingProfile] = useState(false);
  const [isSubmittingAction, setIsSubmittingAction] = useState(false);
  const [isStreaming, setIsStreaming] = useState(false);
  const [errorBanner, setErrorBanner] = useState<string | null>(null);
  const [actionNotice, setActionNotice] = useState<string | null>(null);

  const sseRef = useRef<EventSource | null>(null);

  const closeSse = () => {
    if (sseRef.current) {
      sseRef.current.close();
      sseRef.current = null;
    }
    setIsStreaming(false);
  };

  const subscribeRunSse = useCallback(async (targetRunId: string) => {
    closeSse();
    if (typeof EventSource === 'undefined') return;
    try {
      setIsStreaming(true);
      const url = await apiUrlWithAuth(
        `/api/agent/runs/${encodeURIComponent(targetRunId)}/stream`
      );
      const es = new EventSource(url);
      sseRef.current = es;

      es.addEventListener('trace', (evt) => {
        try {
          const parsed = JSON.parse((evt as MessageEvent).data) as AgentTraceEvent;
          setTraceEvents((prev) => {
            if (prev.some((x) => x.seq === parsed.seq)) return prev;
            return [...prev, parsed].sort((a, b) => a.seq - b.seq);
          });
        } catch {
          // ignore malformed event
        }
      });

      es.addEventListener('done', () => {
        closeSse();
      });

      es.onerror = () => {
        closeSse();
      };
    } catch {
      setIsStreaming(false);
    }
  }, []);

  const refreshCoreState = useCallback(async () => {
    const [h, sc, catRes, profRes, portRes, macroRes, propRes, audRes, latestRun] =
      await Promise.all([
        api.getHealth(),
        api.getScenarios(),
        api.getPluangCatalog(),
        api.getProfile(),
        api.getPortfolio(),
        api.getMacro(),
        api.getProposals(),
        api.getAuditLog(),
        api.getLatestRun(),
      ]);
    setHealth(h);
    setScenarios(sc.scenarios);
    setCatalog(catRes.assets);
    setProfile(profRes.profile);
    if (profRes.profile?.recheck_days) {
      setRecheckDays(profRes.profile.recheck_days);
    }
    if (!profRes.profile) {
      setActiveScenarioId(null);
    } else {
      const bName = (profRes.profile.business_name || '').toLowerCase();
      const inferredId = bName.includes('rempah')
        ? 'preset_3_calm_hold'
        : bName.includes('tekstil')
          ? 'preset_2_equipment_recall'
          : bName.includes('kopi nusantara')
            ? 'preset_1_roastery_hedge'
            : null;
      if (inferredId) {
        setActiveScenarioId(inferredId);
        setGoal(
          DEFAULT_GOAL_BY_SCENARIO[inferredId] || DEFAULT_GOAL_BY_SCENARIO.preset_1_roastery_hedge
        );
      }
    }
    setSolvency(portRes.solvency);
    setValuation(portRes.valuation);
    setMacro(macroRes.snapshot);
    setProposal(propRes.proposals[0] ?? null);
    setAuditLog(audRes.entries);
    if (latestRun.run_id) {
      setRunId(latestRun.run_id);
      setTraceEvents(latestRun.events);
    } else {
      setRunId(null);
      setTraceEvents([]);
    }
  }, []);

  useEffect(() => {
    let cancelled = false;
    (async () => {
      try {
        const user = await initAuth();
        if (cancelled) return;
        setAuthUser(user);
        await refreshCoreState();
      } catch (err: unknown) {
        if (cancelled) return;
        setErrorBanner(
          err instanceof Error
            ? `Backend connection error: ${err.message}.`
            : 'Failed to initialize session or connect to backend.'
        );
      }
    })();
    return () => {
      cancelled = true;
      closeSse();
    };
  }, [refreshCoreState]);

  const handleSelectScenario = async (scenarioId: string) => {
    setErrorBanner(null);
    setActionNotice(null);
    setIsLoadingScenario(true);
    try {
      const res = await api.loadScenario(scenarioId);
      setActiveScenarioId(scenarioId);
      setGoal(DEFAULT_GOAL_BY_SCENARIO[scenarioId] ?? goal);
      setProfile(res.profile);
      const nextRecheck = res.profile.recheck_days ?? recheckDays;
      setRecheckDays(nextRecheck);
      setSolvency(res.solvency);
      setValuation(res.valuation);

      const [h, macroRes, audRes] = await Promise.all([
        api.getHealth(),
        api.getMacro(),
        api.getAuditLog(),
      ]);
      setHealth(h);
      setMacro(macroRes.snapshot);
      setAuditLog(audRes.entries);

      setIsRunningAgent(true);
      setTraceEvents([]);
      const agentGoal = DEFAULT_GOAL_BY_SCENARIO[scenarioId] ?? goal;
      const runRes = await api.runAgent(agentGoal, undefined, nextRecheck);
      setRunId(runRes.run_id);
      setProposal(runRes.proposal);
      setTraceEvents(runRes.events);
      void subscribeRunSse(runRes.run_id);
      const updatedAud = await api.getAuditLog();
      setAuditLog(updatedAud.entries);
    } catch (err: unknown) {
      setErrorBanner(err instanceof Error ? err.message : 'Failed to load scenario');
    } finally {
      setIsLoadingScenario(false);
      setIsRunningAgent(false);
    }
  };

  const handleRunAgent = async () => {
    setErrorBanner(null);
    setActionNotice(null);
    setIsRunningAgent(true);
    setTraceEvents([]);
    try {
      const runRes = await api.runAgent(goal, undefined, recheckDays);
      setRunId(runRes.run_id);
      setProposal(runRes.proposal);
      setTraceEvents(runRes.events);
      void subscribeRunSse(runRes.run_id);
      const [audRes, h] = await Promise.all([api.getAuditLog(), api.getHealth()]);
      setAuditLog(audRes.entries);
      setHealth(h);
    } catch (err: unknown) {
      setErrorBanner(err instanceof Error ? err.message : 'Agent execution failed');
    } finally {
      setIsRunningAgent(false);
    }
  };

  const handleSaveProfile = async (updated: UMKMProfile) => {
    setErrorBanner(null);
    setIsSavingProfile(true);
    try {
      const res = await api.updateProfile(updated);
      setProfile(res.profile);
      if (res.profile?.recheck_days) {
        setRecheckDays(res.profile.recheck_days);
      }
      setSolvency(res.solvency);
      const aud = await api.getAuditLog();
      setAuditLog(aud.entries);
      setActionNotice(
        `UMKM Profile saved (${res.profile.input_mode}) & 3-Bucket Waterfall recalculated.`
      );
    } catch (err: unknown) {
      setErrorBanner(err instanceof Error ? err.message : 'Failed to save UMKM profile');
    } finally {
      setIsSavingProfile(false);
    }
  };

  const handleSavePortfolio = async (payload: PortfolioUpdatePayload) => {
    setErrorBanner(null);
    setIsSavingProfile(true);
    try {
      const res = await api.updatePortfolio(payload);
      setValuation(res.valuation);
      setSolvency(res.solvency);
      const aud = await api.getAuditLog();
      setAuditLog(aud.entries);
      setActionNotice(
        `Saved Pluang USD cash ($${res.valuation.cash_usd.toFixed(2)}) & ${res.valuation.positions.length} spot holding(s).`
      );
    } catch (err: unknown) {
      setErrorBanner(err instanceof Error ? err.message : 'Failed to save portfolio');
      throw err;
    } finally {
      setIsSavingProfile(false);
    }
  };

  const handleResetWorkspace = async () => {
    setErrorBanner(null);
    setIsSavingProfile(true);
    try {
      await api.resetWorkspace();
      setProfile(null);
      setSolvency(null);
      setProposal(null);
      setRunId(null);
      setTraceEvents([]);
      setActiveScenarioId(null);
      await refreshCoreState();
      setActionNotice('Workspace cleared back to blank inputs.');
    } catch (err: unknown) {
      setErrorBanner(err instanceof Error ? err.message : 'Failed to reset workspace');
    } finally {
      setIsSavingProfile(false);
    }
  };


  const handleUploadCsv = async (file: File) => {
    setErrorBanner(null);
    setIsSavingProfile(true);
    try {
      const res = await api.uploadCsv(file);
      if (res.status === 'NEEDS_CONFIRMATION') {
        setCsvPreview(res);
        setActionNotice(
          `Smart CSV Mapper analyzed "${file.name}" (${res.detected_format}) — please review & confirm before applying.`
        );
      } else {
        if (res.profile) setProfile(res.profile);
        if (res.solvency) setSolvency(res.solvency);
        const aud = await api.getAuditLog();
        setAuditLog(aud.entries);
        setActionNotice(
          `Imported canonical UMKM CSV "${file.name}" (${res.extracted_profile.business_name}).`
        );
      }
    } catch (err: unknown) {
      setErrorBanner(err instanceof Error ? err.message : 'CSV upload validation failed');
    } finally {
      setIsSavingProfile(false);
    }
  };

  const handleConfirmCsvModal = async (editedProfile: UMKMProfile) => {
    if (!csvPreview) return;
    setErrorBanner(null);
    setIsSavingProfile(true);
    try {
      const res = await api.confirmCsv(
        editedProfile,
        csvPreview.parser_used,
        csvPreview.detected_format
      );
      setProfile(res.profile);
      setSolvency(res.solvency);
      setCsvPreview(null);
      const aud = await api.getAuditLog();
      setAuditLog(aud.entries);
      setActionNotice(
        `Confirmed & applied Smart-Mapped CSV for "${res.profile.business_name}".`
      );
    } catch (err: unknown) {
      setErrorBanner(err instanceof Error ? err.message : 'Failed to confirm CSV profile');
    } finally {
      setIsSavingProfile(false);
    }
  };

  const handleToggleDrift = async (enabled: boolean) => {
    setErrorBanner(null);
    try {
      await api.setDrift(enabled, 0.025);
      const [h, aud] = await Promise.all([api.getHealth(), api.getAuditLog()]);
      setHealth(h);
      setAuditLog(aud.entries);
      setActionNotice(
        enabled
          ? 'Simulated Slippage Drift (+2.5%) ENABLED — next Approve will demonstrate live ABORTED_DRIFT protection.'
          : 'Simulated Slippage Drift DISABLED — quotes restored to normal snapshot prices.'
      );
    } catch (err: unknown) {
      setErrorBanner(err instanceof Error ? err.message : 'Failed to toggle drift simulator');
    }
  };

  const refreshAfterDecision = async (targetRunId: string) => {
    const [profRes, portRes, audRes, runEvents] = await Promise.all([
      api.getProfile(),
      api.getPortfolio(),
      api.getAuditLog(),
      api.getRunEvents(targetRunId),
    ]);
    setProfile(profRes.profile);
    const bName = (profRes.profile?.business_name || '').toLowerCase();
    const inferredId = bName.includes('rempah')
      ? 'preset_3_calm_hold'
      : bName.includes('tekstil')
        ? 'preset_2_equipment_recall'
        : bName.includes('kopi nusantara')
          ? 'preset_1_roastery_hedge'
          : null;
    if (inferredId) {
      setActiveScenarioId(inferredId);
      setGoal(DEFAULT_GOAL_BY_SCENARIO[inferredId] || DEFAULT_GOAL_BY_SCENARIO.preset_1_roastery_hedge);
    }
    setSolvency(portRes.solvency);
    setValuation(portRes.valuation);
    setAuditLog(audRes.entries);
    setTraceEvents(runEvents.events);
  };

  const handleApprove = async (proposalId: string) => {
    setErrorBanner(null);
    setIsSubmittingAction(true);
    try {
      const res = await api.approveProposal(proposalId);
      setProposal(res.proposal);
      if (res.idempotent_replay) {
        setActionNotice(
          `Idempotency Guard Verified: Proposal ${proposalId} was already EXECUTED — returned existing receipts with ZERO duplicate orders.`
        );
      } else if (res.aborted) {
        setActionNotice(
          `Pre-Commit Guardrail Aborted Execution (${res.proposal.status}): ${res.proposal.decision_note}`
        );
      } else {
        setActionNotice(
          `HITL Approved & Executed (${res.proposal.receipts.length} orders committed via ${res.proposal.broker_mode}).`
        );
      }
      await refreshAfterDecision(res.proposal.run_id);
    } catch (err: unknown) {
      setErrorBanner(err instanceof Error ? err.message : 'Approval request failed');
    } finally {
      setIsSubmittingAction(false);
    }
  };

  const handleReject = async (proposalId: string, reason: string) => {
    setErrorBanner(null);
    setIsSubmittingAction(true);
    try {
      const res = await api.rejectProposal(proposalId, reason);
      setProposal(res.proposal);
      setActionNotice(`Proposal ${proposalId} rejected — zero broker orders placed.`);
      await refreshAfterDecision(res.proposal.run_id);
    } catch (err: unknown) {
      setErrorBanner(err instanceof Error ? err.message : 'Reject request failed');
    } finally {
      setIsSubmittingAction(false);
    }
  };

  const handleModifyCap = async (proposalId: string, newCapPct: number, reason: string) => {
    setErrorBanner(null);
    setIsSubmittingAction(true);
    try {
      const res = await api.modifyProposalCap(proposalId, newCapPct, reason);
      setRunId(res.run_id);
      setProposal(res.proposal);
      setTraceEvents(res.events);
      subscribeRunSse(res.run_id);
      const aud = await api.getAuditLog();
      setAuditLog(aud.entries);
      setActionNotice(
        `Superseded ${res.superseded_proposal_id} and staged new proposal capped at ${newCapPct}% deployed exposure.`
      );
    } catch (err: unknown) {
      setErrorBanner(err instanceof Error ? err.message : 'Modify-cap request failed');
    } finally {
      setIsSubmittingAction(false);
    }
  };

  return (
    <div className="min-h-screen bg-slate-950 text-slate-100 flex flex-col">
      <TopScenarioBar
        health={health}
        authUser={authUser}
        scenarios={scenarios}
        activeScenarioId={activeScenarioId}
        goal={goal}
        recheckDays={recheckDays}
        onGoalChange={setGoal}
        onRecheckDaysChange={setRecheckDays}
        onSelectScenario={handleSelectScenario}
        onRunAgent={handleRunAgent}
        onOpenAuthModal={() => setShowAuthModal(true)}
        isRunningAgent={isRunningAgent}
        isLoadingScenario={isLoadingScenario}
      />

      {errorBanner && (
        <div className="max-w-[1680px] w-full mx-auto px-4 pt-3">
          <div className="rounded-xl bg-rose-950/90 border border-rose-500/60 px-4 py-2.5 text-xs text-rose-200 font-medium">
            {errorBanner}
          </div>
        </div>
      )}

      {showAuthModal && (
        <AuthModal
          authUser={authUser}
          onClose={() => setShowAuthModal(false)}
          onAuthChanged={async (nextUser, notice) => {
            setAuthUser(nextUser);
            setActionNotice(notice);
            await refreshCoreState();
          }}
        />
      )}

      {csvPreview && (
        <CsvConfirmModal
          preview={csvPreview}
          onConfirm={handleConfirmCsvModal}
          onCancel={() => setCsvPreview(null)}
          isSubmitting={isSavingProfile}
        />
      )}

      {/* 3-Column High-Contrast Responsive Workspace */}
      <main className="max-w-[1680px] w-full mx-auto px-4 py-4 flex-1 grid grid-cols-1 lg:grid-cols-12 gap-4 items-start">
        <div className="lg:col-span-4">
          <LeftSolvencyColumn
            profile={profile}
            solvency={solvency}
            valuation={valuation}
            macro={macro}
            catalog={catalog}
            onSaveProfile={handleSaveProfile}
            onSavePortfolio={handleSavePortfolio}
            onResetWorkspace={handleResetWorkspace}
            onUploadCsv={handleUploadCsv}
            isSaving={isSavingProfile}
          />
        </div>

        <div className="lg:col-span-5">
          <CenterHitlColumn
            proposal={proposal}
            auditLog={auditLog}
            driftEnabled={Boolean(health?.simulated_drift?.enabled)}
            driftPct={health?.simulated_drift?.drift_pct ?? 0.025}
            onToggleDrift={handleToggleDrift}
            onApprove={handleApprove}
            onReject={handleReject}
            onModifyCap={handleModifyCap}
            isSubmittingAction={isSubmittingAction}
            lastActionNotice={actionNotice}
          />
        </div>

        <div className="lg:col-span-3 lg:sticky lg:top-[128px]">
          <RightTraceColumn runId={runId} events={traceEvents} isStreaming={isStreaming} />
        </div>
      </main>
    </div>
  );
}
export default App;
