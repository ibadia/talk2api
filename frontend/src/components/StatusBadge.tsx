"use client";

import React from "react";

const STATUS_STYLES: Record<string, string> = {
  // Workflow & turn statuses
  completed: "bg-emerald-500/15 text-emerald-300 border-emerald-500/30",
  running: "bg-cyan-500/15 text-cyan-300 border-cyan-500/30",
  waiting_input: "bg-sky-500/15 text-sky-300 border-sky-500/30",
  waiting_confirmation: "bg-amber-500/15 text-amber-300 border-amber-500/30",
  queued: "bg-indigo-500/15 text-indigo-300 border-indigo-500/30",
  reauth_required: "bg-orange-500/15 text-orange-300 border-orange-500/30",
  unknown_outcome: "bg-fuchsia-500/15 text-fuchsia-300 border-fuchsia-500/30",
  failed: "bg-rose-500/15 text-rose-300 border-rose-500/30",
  cancelled: "bg-slate-700/40 text-slate-300 border-slate-600/50",
  pending: "bg-slate-700/40 text-slate-300 border-slate-600/50",

  // Support statuses
  supported: "bg-emerald-500/15 text-emerald-300 border-emerald-500/30",
  unsupported: "bg-rose-500/15 text-rose-300 border-rose-500/30",

  // Policies
  read: "bg-sky-500/15 text-sky-300 border-sky-500/30",
  write: "bg-amber-500/15 text-amber-300 border-amber-500/30",
  destructive: "bg-rose-500/15 text-rose-300 border-rose-500/30",

  // Exposure modes
  direct: "bg-cyan-500/15 text-cyan-300 border-cyan-500/30",
  workflow_only: "bg-violet-500/15 text-violet-300 border-violet-500/30",

  // HTTP methods
  get: "bg-emerald-500/15 text-emerald-300 border-emerald-500/30",
  post: "bg-sky-500/15 text-sky-300 border-sky-500/30",
  put: "bg-amber-500/15 text-amber-300 border-amber-500/30",
  patch: "bg-orange-500/15 text-orange-300 border-orange-500/30",
  delete: "bg-rose-500/15 text-rose-300 border-rose-500/30",
};

interface StatusBadgeProps {
  value: string;
  label?: string;
  className?: string;
  title?: string;
}

export function StatusBadge({
  value,
  label,
  className = "",
  title,
}: StatusBadgeProps) {
  const normalized = (value || "").toLowerCase();
  const style =
    STATUS_STYLES[normalized] ||
    "bg-slate-800 text-slate-300 border-slate-700";

  return (
    <span
      title={title}
      className={`inline-flex items-center rounded-md border px-2 py-0.5 text-[11px] font-mono font-medium uppercase tracking-wide ${style} ${className}`}
    >
      {label || value.replace(/_/g, " ")}
    </span>
  );
}
