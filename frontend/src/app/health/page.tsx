"use client";

import React, { useCallback, useEffect, useState } from "react";
import {
  Activity,
  CheckCircle2,
  ExternalLink,
  RefreshCw,
  Server,
  Timer,
  XCircle,
} from "lucide-react";
import { BACKEND_URL, checkHealth, type HealthCheckResult } from "@/lib/api";

export default function HealthPage() {
  const [result, setResult] = useState<HealthCheckResult | null>(null);
  const [loading, setLoading] = useState(true);
  const [checkedAt, setCheckedAt] = useState<string | null>(null);

  const runCheck = useCallback(async () => {
    setLoading(true);
    const res = await checkHealth();
    setResult(res);
    setCheckedAt(new Date().toLocaleTimeString());
    setLoading(false);
  }, []);

  useEffect(() => {
    void runCheck();
  }, [runCheck]);

  return (
    <div className="mx-auto w-full max-w-4xl px-4 sm:px-6 py-8 space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div className="flex items-center gap-3">
          <div className="flex h-10 w-10 items-center justify-center rounded-xl bg-cyan-500/15 border border-cyan-500/30 text-cyan-400">
            <Activity className="h-5 w-5" />
          </div>
          <div>
            <h1 className="text-xl font-semibold text-slate-100">
              Backend Health Status
            </h1>
            <p className="text-xs text-slate-400">
              Live probe against <code className="text-slate-300">GET /healthcheck/</code>
            </p>
          </div>
        </div>

        <button
          type="button"
          onClick={() => void runCheck()}
          disabled={loading}
          className="inline-flex items-center gap-2 rounded-lg border border-slate-700 bg-slate-900 px-3.5 py-2 text-xs font-medium text-slate-200 hover:bg-slate-800 disabled:opacity-50 transition-colors"
        >
          <RefreshCw className={`h-3.5 w-3.5 ${loading ? "animate-spin" : ""}`} />
          <span>Re-check</span>
        </button>
      </div>

      {/* Main Status Card */}
      <div className="rounded-2xl border border-slate-800 bg-slate-900/70 p-6">
        <div className="flex flex-wrap items-center justify-between gap-4 pb-6 border-b border-slate-800">
          <div className="flex items-center gap-3">
            {loading && !result ? (
              <div className="h-9 w-9 rounded-full bg-slate-800 animate-pulse" />
            ) : result?.ok ? (
              <CheckCircle2 className="h-9 w-9 text-emerald-400" />
            ) : (
              <XCircle className="h-9 w-9 text-rose-400" />
            )}
            <div>
              <div className="text-base font-semibold text-slate-100">
                {loading && !result
                  ? "Checking backend…"
                  : result?.ok
                    ? "Healthy — Backend Operational"
                    : "Unreachable / Degraded"}
              </div>
              <div className="text-xs font-mono text-slate-400">
                {checkedAt ? `Last checked at ${checkedAt}` : "Running initial probe…"}
              </div>
            </div>
          </div>

          {result && (
            <span
              className={`rounded-full border px-3 py-1 text-xs font-mono font-semibold ${
                result.ok
                  ? "border-emerald-500/35 bg-emerald-500/15 text-emerald-300"
                  : "border-rose-500/35 bg-rose-500/15 text-rose-300"
              }`}
            >
              HTTP {result.httpStatus || "ERR"}
            </span>
          )}
        </div>

        <div className="grid grid-cols-1 sm:grid-cols-3 gap-4 pt-6">
          <div className="rounded-xl border border-slate-800 bg-slate-950/70 p-4">
            <div className="flex items-center gap-2 text-xs text-slate-400 mb-1.5">
              <Server className="h-3.5 w-3.5 text-cyan-400" />
              <span>Backend URL</span>
            </div>
            <div className="text-xs font-mono text-slate-100 break-all">
              {BACKEND_URL}
            </div>
          </div>

          <div className="rounded-xl border border-slate-800 bg-slate-950/70 p-4">
            <div className="flex items-center gap-2 text-xs text-slate-400 mb-1.5">
              <Timer className="h-3.5 w-3.5 text-cyan-400" />
              <span>Round-trip Latency</span>
            </div>
            <div className="text-lg font-mono font-semibold text-slate-100">
              {result ? `${result.latencyMs} ms` : "—"}
            </div>
          </div>

          <div className="rounded-xl border border-slate-800 bg-slate-950/70 p-4">
            <div className="text-xs text-slate-400 mb-1.5">Quick Links</div>
            <div className="flex flex-col gap-1.5 text-xs">
              <a
                href={`${BACKEND_URL}/admin/`}
                target="_blank"
                rel="noopener noreferrer"
                className="inline-flex items-center gap-1.5 text-cyan-300 hover:text-cyan-200"
              >
                <span>Django Admin</span>
                <ExternalLink className="h-3 w-3" />
              </a>
              <a
                href={`${BACKEND_URL}/docs/`}
                target="_blank"
                rel="noopener noreferrer"
                className="inline-flex items-center gap-1.5 text-cyan-300 hover:text-cyan-200"
              >
                <span>Swagger UI (/docs/)</span>
                <ExternalLink className="h-3 w-3" />
              </a>
            </div>
          </div>
        </div>

        <div className="mt-5">
          <div className="text-[11px] font-mono uppercase text-slate-500 mb-2">
            Raw Response Payload
          </div>
          <pre className="rounded-xl border border-slate-800 bg-slate-950 p-4 text-xs font-mono text-slate-300 overflow-x-auto">
            {result?.error
              ? JSON.stringify({ error: result.error }, null, 2)
              : JSON.stringify(result?.payload ?? null, null, 2)}
          </pre>
        </div>
      </div>
    </div>
  );
}
