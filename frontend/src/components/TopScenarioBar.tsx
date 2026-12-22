import React, { useEffect, useRef, useState } from 'react';
import {
  AlertTriangle,
  Bot,
  Briefcase,
  ChevronDown,
  Clock,
  Cpu,
  Play,
  ShieldCheck,
  Sparkles,
  UserCheck,
  UserPlus,
} from 'lucide-react';
import type { AuthUserState, HealthResponse, ScenarioMeta } from '../types';

interface Props {
  health: HealthResponse | null;
  authUser: AuthUserState | null;
  scenarios: ScenarioMeta[];
  activeScenarioId: string | null;
  goal: string;
  recheckDays: number;
  onGoalChange: (goal: string) => void;
  onRecheckDaysChange: (days: number) => void;
  onSelectScenario: (scenarioId: string) => void;
  onRunAgent: () => void;
  onOpenAuthModal: () => void;
  isRunningAgent: boolean;
  isLoadingScenario: boolean;
}

const RECHECK_OPTIONS = [1, 7, 14, 30];

export const TopScenarioBar: React.FC<Props> = ({
  health,
  authUser,
  scenarios,
  activeScenarioId,
  goal,
  recheckDays,
  onGoalChange,
  onRecheckDaysChange,
  onSelectScenario,
  onRunAgent,
  onOpenAuthModal,
  isRunningAgent,
  isLoadingScenario,
}) => {
  const [samplesOpen, setSamplesOpen] = useState(false);
  const dropdownRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    const onDocClick = (e: MouseEvent) => {
      if (dropdownRef.current && !dropdownRef.current.contains(e.target as Node)) {
        setSamplesOpen(false);
      }
    };
    document.addEventListener('mousedown', onDocClick);
    return () => document.removeEventListener('mousedown', onDocClick);
  }, []);

  const badgeColorForOutcome = (outcome: string) => {
    if (outcome === 'EMERGENCY_RECALL') return 'bg-rose-500/20 text-rose-300 border-rose-500/40';
    if (outcome === 'PROACTIVE_HEDGE') return 'bg-amber-500/20 text-amber-300 border-amber-500/40';
    return 'bg-emerald-500/20 text-emerald-300 border-emerald-500/40';
  };

  const activeRunEngine = health?.active_agent_engine ?? 'RULE_FALLBACK';
  const engineLabel =
    activeRunEngine === 'GEMINI_INTERACTIONS' ? 'Gemini 3.5' : 'Deterministic Engine';
  const isManualMode =
    health?.execution_mode === 'MANUAL_TICKET' || health?.broker_fee_profile === 'PLUANG';
  const venueLabel = isManualMode
    ? 'Pluang OJK • Manual Ticket'
    : health?.broker_label ?? health?.execution_mode ?? 'Treasury Rail';

  const isEmailUser = Boolean(authUser && !authUser.isAnonymous && authUser.email);

  return (
    <header className="border-b border-slate-800 bg-slate-900/95 backdrop-blur sticky top-0 z-30">
      <div className="max-w-[1680px] mx-auto px-4 py-3 space-y-2.5">
        {/* Top Row: Brand, Clean Status Pills, Sample Dropdown & Account */}
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-3">
            <div className="h-9 w-9 rounded-xl bg-emerald-500/15 border border-emerald-500/40 flex items-center justify-center text-emerald-400">
              <ShieldCheck className="h-5 w-5" />
            </div>
            <div>
              <h1 className="text-base sm:text-lg font-bold tracking-tight text-white leading-tight">
                UMKM Solvency-First Treasury Copilot
              </h1>
              <p className="text-[11px] text-slate-400">
                3-Bucket IDR Runway Firewall &bull; OJK Non-Custodial Manual Tickets &bull; HITL Guardrails
              </p>
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-2 text-xs font-medium">
            <span className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg bg-slate-800/90 border border-slate-700 text-cyan-300">
              <span
                className={`h-2 w-2 rounded-full ${
                  health?.offline_mode === false ? 'bg-emerald-400' : 'bg-amber-400'
                }`}
              />
              {venueLabel}
            </span>

            <span className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg bg-slate-800/90 border border-slate-700 text-violet-300">
              <Cpu className="h-3.5 w-3.5" />
              {engineLabel}
            </span>

            {health?.simulated_drift?.enabled && (
              <span className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg bg-rose-950/80 border border-rose-500/60 text-rose-300 animate-pulse">
                <AlertTriangle className="h-3.5 w-3.5" />
                DRIFT TEST (+{((health.simulated_drift.drift_pct ?? 0.025) * 100).toFixed(1)}%)
              </span>
            )}

            {/* Compact Sample Businesses Dropdown */}
            {scenarios.length > 0 && (
              <div className="relative" ref={dropdownRef}>
                <button
                  type="button"
                  disabled={isLoadingScenario || isRunningAgent}
                  onClick={() => setSamplesOpen((v) => !v)}
                  className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg bg-slate-800 hover:bg-slate-700 border border-slate-700 text-slate-200 cursor-pointer"
                >
                  <Briefcase className="h-3.5 w-3.5 text-amber-300" />
                  <span>Sample Business</span>
                  <ChevronDown className="h-3.5 w-3.5 text-slate-400" />
                </button>

                {samplesOpen && (
                  <div className="absolute right-0 mt-1.5 w-80 rounded-xl bg-slate-900 border border-slate-700 shadow-2xl p-1.5 space-y-1 z-40">
                    <div className="px-2 py-1 text-[10px] font-bold uppercase tracking-wider text-slate-400">
                      Load Sample UMKM Balance Sheet
                    </div>
                    {scenarios.map((sc) => {
                      const isActive = activeScenarioId === sc.scenario_id;
                      return (
                        <button
                          key={sc.scenario_id}
                          type="button"
                          onClick={() => {
                            setSamplesOpen(false);
                            onSelectScenario(sc.scenario_id);
                          }}
                          className={`w-full text-left p-2 rounded-lg border transition-colors cursor-pointer ${
                            isActive
                              ? 'bg-slate-800 border-emerald-500/60'
                              : 'bg-slate-950/60 border-transparent hover:bg-slate-800/70'
                          }`}
                        >
                          <div className="flex items-center justify-between gap-2">
                            <span className="text-xs font-bold text-slate-100 truncate">
                              {sc.title}
                            </span>
                            <span
                              className={`text-[9px] font-bold px-1.5 py-0.5 rounded-full border shrink-0 ${badgeColorForOutcome(
                                sc.expected_outcome
                              )}`}
                            >
                              {sc.badge}
                            </span>
                          </div>
                          <p className="text-[11px] text-slate-400 line-clamp-1 mt-0.5">
                            {sc.subtitle}
                          </p>
                        </button>
                      );
                    })}
                  </div>
                )}
              </div>
            )}

            {/* Account / Silent Session Upgrade Button */}
            <button
              type="button"
              onClick={onOpenAuthModal}
              className={`inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg border cursor-pointer transition-colors ${
                isEmailUser
                  ? 'bg-emerald-950/60 border-emerald-500/40 text-emerald-300 hover:bg-emerald-900/50'
                  : 'bg-indigo-600/20 border-indigo-500/40 text-indigo-200 hover:bg-indigo-600/30'
              }`}
              title={isEmailUser ? `Signed in as ${authUser?.email}` : 'Save guest workspace with Email'}
            >
              {isEmailUser ? (
                <>
                  <UserCheck className="h-3.5 w-3.5" />
                  <span className="max-w-[140px] truncate">{authUser?.email}</span>
                </>
              ) : (
                <>
                  <UserPlus className="h-3.5 w-3.5" />
                  <span>Save Account</span>
                </>
              )}
            </button>
          </div>
        </div>

        {/* Bottom Row: Goal Input + Recheck Horizon + Autonomous Agent Trigger */}
        <div className="flex flex-col sm:flex-row items-stretch sm:items-center gap-2">
          <div className="relative flex-1">
            <Bot className="h-4 w-4 text-emerald-400 absolute left-3 top-1/2 -translate-y-1/2" />
            <input
              type="text"
              value={goal}
              onChange={(e) => onGoalChange(e.target.value)}
              placeholder="Describe your UMKM treasury protection goal..."
              className="w-full pl-9 pr-3 py-2 text-xs sm:text-sm rounded-xl bg-slate-950 border border-slate-800 text-slate-100 placeholder-slate-500 focus:outline-none focus:border-emerald-500"
            />
          </div>

          <div
            className="inline-flex items-center gap-1 px-2 py-1 rounded-xl bg-slate-950 border border-slate-800 text-xs shrink-0"
            title="Portfolio review cadence (1-3d uses immediate Market entry; 7d+ uses Limit + ATR brackets)"
          >
            <Clock className="h-3.5 w-3.5 text-cyan-400 mr-0.5" />
            <span className="text-[11px] text-slate-400 mr-1">Recheck:</span>
            {RECHECK_OPTIONS.map((d) => (
              <button
                key={d}
                type="button"
                onClick={() => onRecheckDaysChange(d)}
                className={`px-2 py-1 rounded-lg text-[11px] font-bold transition-colors cursor-pointer ${
                  recheckDays === d
                    ? 'bg-cyan-500 text-slate-950'
                    : 'text-slate-400 hover:text-white hover:bg-slate-800'
                }`}
              >
                {d}d
              </button>
            ))}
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
                Running 6-Tool Agent...
              </>
            ) : (
              <>
                <Play className="h-4 w-4 fill-current" />
                Run Treasury Agent
              </>
            )}
          </button>
        </div>
      </div>
    </header>
  );
};
