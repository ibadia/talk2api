"use client";

import React, { useState } from "react";
import {
  ChevronDown,
  ChevronRight,
  Copy,
  Check,
  Radio,
  Trash2,
} from "lucide-react";
import type { InspectorEventEntry } from "@/lib/types";

interface EventInspectorProps {
  events: InspectorEventEntry[];
  onClear: () => void;
  open: boolean;
  onToggleOpen: () => void;
}

function getEventBadgeStyle(eventType: string): string {
  if (eventType.startsWith("workflow.")) {
    return "bg-indigo-500/15 text-indigo-300 border-indigo-500/30";
  }
  if (eventType.startsWith("tool.")) {
    return "bg-amber-500/15 text-amber-300 border-amber-500/30";
  }
  if (eventType === "message.delta") {
    return "bg-cyan-500/15 text-cyan-300 border-cyan-500/30";
  }
  if (eventType === "turn.completed") {
    return "bg-emerald-500/15 text-emerald-300 border-emerald-500/30";
  }
  if (eventType === "error") {
    return "bg-rose-500/15 text-rose-300 border-rose-500/30";
  }
  return "bg-slate-800 text-slate-300 border-slate-700";
}

export function EventInspector({
  events,
  onClear,
  open,
  onToggleOpen,
}: EventInspectorProps) {
  const [expandedIds, setExpandedIds] = useState<Record<string, boolean>>({});
  const [copiedId, setCopiedId] = useState<string | null>(null);

  const toggleItem = (id: string) => {
    setExpandedIds((prev) => ({ ...prev, [id]: !prev[id] }));
  };

  const copyPayload = async (id: string, payload: Record<string, unknown>) => {
    try {
      await navigator.clipboard.writeText(JSON.stringify(payload, null, 2));
      setCopiedId(id);
      setTimeout(() => setCopiedId(null), 1500);
    } catch {
      // ignore clipboard errors
    }
  };

  return (
    <aside
      className={`border-t xl:border-t-0 xl:border-l border-slate-800 bg-slate-950/90 flex flex-col transition-all ${
        open ? "xl:w-[390px] w-full" : "xl:w-12 w-full"
      }`}
    >
      <div className="flex items-center justify-between gap-2 border-b border-slate-800 px-3 py-2.5 bg-slate-900/60">
        <button
          type="button"
          onClick={onToggleOpen}
          className="flex items-center gap-2 text-xs font-semibold text-slate-200 hover:text-cyan-300 transition-colors"
          title={open ? "Collapse Event Inspector" : "Expand Event Inspector"}
        >
          <Radio className="h-3.5 w-3.5 text-cyan-400 shrink-0" />
          {open && <span>SSE / Event Inspector</span>}
          {open && (
            <span className="rounded bg-slate-800 px-1.5 py-0.5 text-[10px] font-mono text-slate-400">
              {events.length}
            </span>
          )}
        </button>

        {open && (
          <div className="flex items-center gap-1">
            {events.length > 0 && (
              <button
                type="button"
                onClick={onClear}
                className="rounded p-1 text-slate-400 hover:bg-slate-800 hover:text-slate-200 transition-colors"
                title="Clear events"
              >
                <Trash2 className="h-3.5 w-3.5" />
              </button>
            )}
            <button
              type="button"
              onClick={onToggleOpen}
              className="rounded p-1 text-slate-400 hover:bg-slate-800 hover:text-slate-200 transition-colors"
              title="Collapse"
            >
              <ChevronRight className="h-4 w-4" />
            </button>
          </div>
        )}
      </div>

      {open && (
        <div className="flex-1 overflow-y-auto p-3 space-y-2 max-h-[380px] xl:max-h-[calc(100vh-8rem)]">
          {events.length === 0 ? (
            <div className="rounded-lg border border-dashed border-slate-800 p-6 text-center text-xs text-slate-500">
              Live SSE frames, JSON turn events, and status-check responses will
              appear here with their <code className="text-slate-300">client_turn_id</code>.
            </div>
          ) : (
            events.map((entry) => {
              const isExpanded = Boolean(expandedIds[entry.id]);
              return (
                <div
                  key={entry.id}
                  className="rounded-lg border border-slate-800 bg-slate-900/60 overflow-hidden"
                >
                  <div className="flex items-center justify-between gap-2 px-2.5 py-2">
                    <button
                      type="button"
                      onClick={() => toggleItem(entry.id)}
                      className="flex items-center gap-1.5 min-w-0 text-left flex-1"
                    >
                      {isExpanded ? (
                        <ChevronDown className="h-3.5 w-3.5 text-slate-500 shrink-0" />
                      ) : (
                        <ChevronRight className="h-3.5 w-3.5 text-slate-500 shrink-0" />
                      )}
                      <span
                        className={`truncate rounded border px-1.5 py-0.5 text-[10px] font-mono font-medium ${getEventBadgeStyle(
                          entry.eventType
                        )}`}
                      >
                        {entry.eventType}
                      </span>
                      <span className="text-[10px] font-mono uppercase text-slate-500 shrink-0">
                        {entry.source}
                      </span>
                    </button>
                    <div className="flex items-center gap-1.5 shrink-0">
                      <span className="text-[10px] font-mono text-slate-500">
                        {entry.timestamp}
                      </span>
                      <button
                        type="button"
                        onClick={() => copyPayload(entry.id, entry.payload)}
                        className="rounded p-1 text-slate-500 hover:bg-slate-800 hover:text-slate-200"
                        title="Copy JSON"
                      >
                        {copiedId === entry.id ? (
                          <Check className="h-3 w-3 text-emerald-400" />
                        ) : (
                          <Copy className="h-3 w-3" />
                        )}
                      </button>
                    </div>
                  </div>

                  {entry.clientTurnId && (
                    <div className="border-t border-slate-800/70 bg-slate-950/40 px-2.5 py-1 text-[10px] font-mono text-slate-400 truncate">
                      client_turn_id:{" "}
                      <span className="text-slate-300">{entry.clientTurnId}</span>
                    </div>
                  )}

                  {isExpanded && (
                    <pre className="border-t border-slate-800 bg-slate-950 p-2.5 text-[11px] font-mono text-slate-300 overflow-x-auto leading-relaxed">
                      {JSON.stringify(entry.payload, null, 2)}
                    </pre>
                  )}
                </div>
              );
            })
          )}
        </div>
      )}
    </aside>
  );
}
