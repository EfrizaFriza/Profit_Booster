import React from 'react';
import {
  Activity,
  AlertTriangle,
  Bot,
  Cpu,
  Play,
  ShieldCheck,
  Sparkles,
  Wifi,
  WifiOff,
} from 'lucide-react';
import type { HealthResponse, ScenarioMeta } from '../types';

interface Props {
  health: HealthResponse | null;
  scenarios: ScenarioMeta[];
  activeScenarioId: string | null;
  goal: string;
  onGoalChange: (goal: string) => void;
  onSelectScenario: (scenarioId: string) => void;
  onRunAgent: () => void;
  isRunningAgent: boolean;
  isLoadingScenario: boolean;
}

export const TopScenarioBar: React.FC<Props> = ({
  health,
  scenarios,
  activeScenarioId,
  goal,
  onGoalChange,
  onSelectScenario,
  onRunAgent,
  isRunningAgent,
  isLoadingScenario,
}) => {
  const badgeColorForOutcome = (outcome: string) => {
    if (outcome === 'EMERGENCY_RECALL') {
      return 'bg-rose-500/20 text-rose-300 border-rose-500/40';
    }
    if (outcome === 'PROACTIVE_HEDGE') {
      return 'bg-amber-500/20 text-amber-300 border-amber-500/40';
    }
    return 'bg-emerald-500/20 text-emerald-300 border-emerald-500/40';
  };

  const configuredEngine = health?.configured_agent_engine ?? health?.active_agent_engine ?? 'RULE_FALLBACK';
  const activeRunEngine = health?.active_agent_engine ?? 'RULE_FALLBACK';
  const isSdkFallback =
    (configuredEngine === 'GEMINI_INTERACTIONS' || configuredEngine === 'ANTIGRAVITY_LLM') &&
    activeRunEngine === 'RULE_FALLBACK';
  const engineLabel = isSdkFallback
    ? 'RULE_FALLBACK (FALLBACK)'
    : activeRunEngine === 'GEMINI_INTERACTIONS'
      ? 'GEMINI 3.5 FLASH-LITE'
      : activeRunEngine;
  return (
    <header className="border-b border-slate-800 bg-slate-900/95 backdrop-blur sticky top-0 z-30">
      <div className="max-w-[1680px] mx-auto px-4 py-3 space-y-3">
        {/* Top Row: Brand & Live Runtime Mode Badges */}
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-3">
            <div className="h-10 w-10 rounded-xl bg-emerald-500/15 border border-emerald-500/40 flex items-center justify-center text-emerald-400">
              <ShieldCheck className="h-6 w-6" />
            </div>
            <div>
              <div className="flex items-center gap-2">
                <h1 className="text-lg font-bold tracking-tight text-white">
                  UMKM Solvency-First Treasury Copilot
                </h1>
                <span className="text-[11px] font-semibold uppercase tracking-wider px-2 py-0.5 rounded-full bg-indigo-500/20 text-indigo-300 border border-indigo-500/30">
                  Tech League 2026
                </span>
              </div>
              <p className="text-xs text-slate-400">
                Non-Custodial 3-Bucket Operational Runway Firewall &bull; Autonomous Tool-Calling &bull; HITL Guardrails
              </p>
            </div>
          </div>

          {/* Runtime Provenance Badges */}
          <div className="flex flex-wrap items-center gap-2 text-xs font-medium">
            <span
              className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg bg-slate-800 border border-slate-700 text-cyan-300"
              title="Active Broker Execution Adapter"
            >
              <Activity className="h-3.5 w-3.5" />
              BROKER: {health?.broker_label ?? health?.execution_mode ?? 'MOCK'}
            </span>

            <span
              className={`inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg border ${
                health?.offline_mode !== false
                  ? 'bg-amber-950/60 border-amber-700/60 text-amber-300'
                  : 'bg-emerald-950/60 border-emerald-700/60 text-emerald-300'
              }`}
              title="Network Isolation Mode"
            >
              {health?.offline_mode !== false ? (
                <WifiOff className="h-3.5 w-3.5" />
              ) : (
                <Wifi className="h-3.5 w-3.5" />
              )}
              {health?.offline_mode !== false ? 'OFFLINE CACHE' : 'LIVE FEEDS'}
            </span>

            <span
              className={`inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg border ${
                isSdkFallback
                  ? 'bg-amber-950/60 border-amber-700/60 text-amber-300'
                  : 'bg-slate-800 border-slate-700 text-violet-300'
              }`}
              title={health?.llm_status_note ?? 'Active Agent Orchestration Engine'}
            >
              <Cpu className="h-3.5 w-3.5" />
              ENGINE: {engineLabel}
            </span>

            {health?.simulated_drift?.enabled && (
              <span className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg bg-rose-950/80 border border-rose-500/60 text-rose-300 animate-pulse">
                <AlertTriangle className="h-3.5 w-3.5" />
                DRIFT SIM (+{((health.simulated_drift.drift_pct ?? 0.025) * 100).toFixed(1)}%)
              </span>
            )}
          </div>
        </div>

        {/* Middle Row: 1-Click Deterministic Demo Scenario Switcher */}
        <div className="grid grid-cols-1 md:grid-cols-3 gap-2.5">
          {scenarios.map((sc) => {
            const isActive = activeScenarioId === sc.scenario_id;
            return (
              <button
                key={sc.scenario_id}
                type="button"
                disabled={isLoadingScenario || isRunningAgent}
                onClick={() => onSelectScenario(sc.scenario_id)}
                className={`text-left p-2.5 rounded-xl border transition-all cursor-pointer ${
                  isActive
                    ? 'bg-slate-800/90 border-emerald-500/70 ring-1 ring-emerald-500/30 shadow-md'
                    : 'bg-slate-900/70 border-slate-800 hover:border-slate-700 hover:bg-slate-800/50'
                }`}
              >
                <div className="flex items-center justify-between gap-2 mb-1">
                  <span className="text-xs font-bold text-slate-100 truncate">{sc.title}</span>
                  <span
                    className={`text-[10px] font-bold px-2 py-0.5 rounded-full border shrink-0 ${badgeColorForOutcome(
                      sc.expected_outcome
                    )}`}
                  >
                    {sc.badge}
                  </span>
                </div>
                <p className="text-[11px] text-slate-400 line-clamp-1">{sc.subtitle}</p>
              </button>
            );
          })}
        </div>

        {/* Bottom Row: High-Level UMKM Goal Input + Autonomous Agent Trigger */}
        <div className="flex flex-col sm:flex-row items-stretch sm:items-center gap-2.5">
          <div className="relative flex-1">
            <Bot className="h-4 w-4 text-emerald-400 absolute left-3 top-1/2 -translate-y-1/2" />
            <input
              type="text"
              value={goal}
              onChange={(e) => onGoalChange(e.target.value)}
              placeholder="Enter high-level UMKM treasury goal..."
              className="w-full pl-9 pr-3 py-2 text-xs sm:text-sm rounded-xl bg-slate-950 border border-slate-800 text-slate-100 placeholder-slate-500 focus:outline-none focus:border-emerald-500"
            />
          </div>
          <button
            type="button"
            onClick={onRunAgent}
            disabled={isRunningAgent || isLoadingScenario}
            className="inline-flex items-center justify-center gap-2 px-5 py-2 rounded-xl text-xs sm:text-sm font-bold bg-emerald-500 hover:bg-emerald-400 disabled:bg-slate-700 disabled:text-slate-400 text-slate-950 transition-colors cursor-pointer shrink-0 shadow-lg shadow-emerald-500/10"
          >
            {isRunningAgent ? (
              <>
                <Sparkles className="h-4 w-4 animate-spin" />
                Executing 6-Tool Pipeline...
              </>
            ) : (
              <>
                <Play className="h-4 w-4 fill-current" />
                Run Autonomous Treasury Agent
              </>
            )}
          </button>
        </div>
      </div>
    </header>
  );
};
