import React, { useState } from 'react';
import {
  AlertOctagon,
  Brain,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  Code2,
  ListChecks,
  PauseCircle,
  Radio,
  ShieldCheck,
  Wrench,
  Zap,
} from 'lucide-react';
import type { AgentTraceEvent, AgentTraceEventType } from '../types';

interface Props {
  runId: string | null;
  events: AgentTraceEvent[];
  isStreaming: boolean;
}

export const RightTraceColumn: React.FC<Props> = ({ runId, events, isStreaming }) => {
  const [expandedIds, setExpandedIds] = useState<Record<string, boolean>>({});
  const [expandAll, setExpandAll] = useState(false);

  const toggleItem = (id: string) => {
    setExpandedIds((prev) => ({ ...prev, [id]: !prev[id] }));
  };

  const metaForType = (type: AgentTraceEventType) => {
    switch (type) {
      case 'TRIGGER':
        return {
          icon: <Zap className="h-3.5 w-3.5" />,
          badge: 'bg-indigo-500/20 text-indigo-300 border-indigo-500/40',
          dot: 'bg-indigo-400',
        };
      case 'SUBTASK_PLAN':
        return {
          icon: <ListChecks className="h-3.5 w-3.5" />,
          badge: 'bg-violet-500/20 text-violet-300 border-violet-500/40',
          dot: 'bg-violet-400',
        };
      case 'THOUGHT':
        return {
          icon: <Brain className="h-3.5 w-3.5" />,
          badge: 'bg-fuchsia-500/20 text-fuchsia-300 border-fuchsia-500/40',
          dot: 'bg-fuchsia-400',
        };
      case 'TOOL_CALL':
        return {
          icon: <Wrench className="h-3.5 w-3.5" />,
          badge: 'bg-cyan-500/20 text-cyan-300 border-cyan-500/40',
          dot: 'bg-cyan-400',
        };
      case 'TOOL_RESULT':
        return {
          icon: <Code2 className="h-3.5 w-3.5" />,
          badge: 'bg-sky-500/20 text-sky-300 border-sky-500/40',
          dot: 'bg-sky-400',
        };
      case 'GUARDRAIL_CHECK':
        return {
          icon: <ShieldCheck className="h-3.5 w-3.5" />,
          badge: 'bg-emerald-500/20 text-emerald-300 border-emerald-500/40',
          dot: 'bg-emerald-400',
        };
      case 'HITL_PAUSE':
        return {
          icon: <PauseCircle className="h-3.5 w-3.5" />,
          badge: 'bg-amber-500/25 text-amber-300 border-amber-500/50',
          dot: 'bg-amber-400',
        };
      case 'EXECUTED':
        return {
          icon: <CheckCircle2 className="h-3.5 w-3.5" />,
          badge: 'bg-emerald-500/30 text-emerald-200 border-emerald-400/60',
          dot: 'bg-emerald-400',
        };
      case 'ABORTED':
      case 'ERROR':
        return {
          icon: <AlertOctagon className="h-3.5 w-3.5" />,
          badge: 'bg-rose-500/25 text-rose-200 border-rose-500/60',
          dot: 'bg-rose-500',
        };
    }
  };

  return (
    <section className="rounded-2xl bg-slate-900 border border-slate-800 p-4 flex flex-col h-full max-h-[calc(100vh-190px)] min-h-[540px]">
      {/* Header */}
      <div className="flex items-center justify-between gap-2 pb-3 border-b border-slate-800 shrink-0">
        <div>
          <div className="flex items-center gap-2">
            <Radio
              className={`h-4 w-4 ${
                isStreaming ? 'text-emerald-400 animate-ping' : 'text-emerald-400'
              }`}
            />
            <h2 className="text-sm font-bold uppercase tracking-wider text-slate-100">
              Agent Glass Box Trace
            </h2>
          </div>
          <p className="text-[11px] text-slate-400 font-mono mt-0.5">
            {runId ? `SSE Run: ${runId} (${events.length} events)` : 'Ready for agent invocation'}
          </p>
        </div>

        {events.length > 0 && (
          <button
            type="button"
            onClick={() => setExpandAll((v) => !v)}
            className="px-2.5 py-1 rounded-lg text-[11px] font-semibold bg-slate-800 hover:bg-slate-700 text-slate-200 border border-slate-700 cursor-pointer"
          >
            {expandAll ? 'Collapse JSON' : 'Expand All JSON'}
          </button>
        )}
      </div>

      {/* Timeline Body */}
      <div className="flex-1 overflow-y-auto pt-3 pr-1 space-y-2.5">
        {events.length === 0 ? (
          <div className="py-12 text-center text-xs text-slate-500 space-y-1.5">
            <Code2 className="h-7 w-7 mx-auto text-slate-600" />
            <p className="font-semibold text-slate-400">Zero Hidden Spinners</p>
            <p className="max-w-xs mx-auto">
              Every autonomous tool call, deterministic output, and guardrail check streams here
              live over SSE.
            </p>
          </div>
        ) : (
          events.map((ev) => {
            const meta = metaForType(ev.event_type);
            const hasPayload = ev.payload && Object.keys(ev.payload).length > 0;
            const isOpen = expandAll || Boolean(expandedIds[ev.event_id]);

            return (
              <div
                key={ev.event_id}
                className="relative pl-5 border-l border-slate-800 pb-1"
              >
                <span
                  className={`h-2.5 w-2.5 rounded-full absolute -left-[5.5px] top-2.5 ring-4 ring-slate-900 ${meta.dot}`}
                />
                <div className="rounded-xl bg-slate-950 border border-slate-800/90 p-2.5 text-xs space-y-1.5">
                  <div className="flex flex-wrap items-center justify-between gap-1.5">
                    <div className="flex items-center gap-1.5">
                      <span
                        className={`inline-flex items-center gap-1 text-[10px] font-bold px-2 py-0.5 rounded border ${meta.badge}`}
                      >
                        {meta.icon}
                        {ev.event_type}
                      </span>
                      {ev.tool_name && (
                        <span className="font-mono text-[11px] font-semibold text-cyan-300">
                          {ev.tool_name}()
                        </span>
                      )}
                    </div>

                    <div className="flex items-center gap-1.5 text-[10px] text-slate-500 tabular-nums">
                      {ev.duration_ms !== null && (
                        <span className="px-1.5 py-0.2 rounded bg-slate-900 border border-slate-800 text-slate-400">
                          {ev.duration_ms.toFixed(1)} ms
                        </span>
                      )}
                      <span>#{ev.seq}</span>
                    </div>
                  </div>

                  <div className="font-semibold text-slate-100">{ev.title}</div>
                  {ev.detail && (
                    <p className="text-[11px] text-slate-400 leading-relaxed break-words">
                      {ev.detail}
                    </p>
                  )}

                  {hasPayload && (
                    <div>
                      <button
                        type="button"
                        onClick={() => toggleItem(ev.event_id)}
                        className="inline-flex items-center gap-1 text-[11px] font-semibold text-cyan-400 hover:text-cyan-300 cursor-pointer"
                      >
                        {isOpen ? (
                          <ChevronDown className="h-3.5 w-3.5" />
                        ) : (
                          <ChevronRight className="h-3.5 w-3.5" />
                        )}
                        {isOpen ? 'Hide JSON Payload' : 'Inspect JSON Payload'}
                      </button>

                      {isOpen && (
                        <pre className="mt-1.5 p-2 rounded-lg bg-slate-900 border border-slate-800 text-[10px] text-emerald-200/90 font-mono overflow-x-auto max-h-56">
                          {JSON.stringify(ev.payload, null, 2)}
                        </pre>
                      )}
                    </div>
                  )}
                </div>
              </div>
            );
          })
        )}
      </div>
    </section>
  );
};
