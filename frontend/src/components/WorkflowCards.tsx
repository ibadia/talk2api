"use client";

import React, { useEffect, useMemo, useState } from "react";
import {
  AlertTriangle,
  CheckCircle2,
  Clock,
  ExternalLink,
  KeyRound,
  Loader2,
  RefreshCw,
  Send,
  ShieldAlert,
  XCircle,
} from "lucide-react";
import type {
  PendingConfirmation,
  PendingPrompt,
  PendingPromptField,
  WorkflowRun,
} from "@/lib/types";
import { StatusBadge } from "./StatusBadge";

interface WorkflowCardProps {
  run: WorkflowRun;
  pendingPrompt: PendingPrompt | null;
  pendingConfirmation: PendingConfirmation | null;
  busy: boolean;
  upstreamToken: string;
  onChangeUpstreamToken: (value: string) => void;
  onSubmitSelection: (selection: Record<string, unknown>) => Promise<void>;
  onSubmitConfirmation: (action: "confirm" | "cancel") => Promise<void>;
  onCheckStatus: (force: boolean) => Promise<void>;
  onRetryReauth: () => Promise<void>;
  statusCheckInfo?: {
    throttled?: boolean;
    retryAfterSeconds?: number | null;
    message?: string;
  } | null;
}

function isDateLikeName(name: string): boolean {
  const lowered = name.toLowerCase();
  return lowered.includes("date");
}

function formatFieldLabel(name: string): string {
  return name
    .replace(/_/g, " ")
    .replace(/\b\w/g, (ch) => ch.toUpperCase());
}

function buildInitialFormValues(
  fields: PendingPromptField[]
): Record<string, unknown> {
  const initial: Record<string, unknown> = {};
  for (const f of fields) {
    if (f.options && (f.multiple || f.type === "array")) {
      initial[f.name] = [];
    } else if (f.type === "object" && f.properties) {
      const sub: Record<string, string> = {};
      for (const propKey of Object.keys(f.properties)) {
        sub[propKey] = "";
      }
      initial[f.name] = sub;
    } else if (f.type === "boolean") {
      initial[f.name] = false;
    } else if (f.enum && f.enum.length > 0) {
      initial[f.name] = f.enum[0];
    } else {
      initial[f.name] = "";
    }
  }
  return initial;
}

export function WorkflowInteractiveCard({
  run,
  pendingPrompt,
  pendingConfirmation,
  busy,
  upstreamToken,
  onChangeUpstreamToken,
  onSubmitSelection,
  onSubmitConfirmation,
  onCheckStatus,
  onRetryReauth,
  statusCheckInfo,
}: WorkflowCardProps) {
  const effectivePrompt = pendingPrompt || run.pending_prompt;
  const fields = useMemo(
    () => (effectivePrompt?.fields ? effectivePrompt.fields : []),
    [effectivePrompt]
  );

  // Reset form state whenever step or run changes
  const formKey = `${run.id}:${run.current_step}:${run.version}`;
  const [formValues, setFormValues] = useState<Record<string, unknown>>(() =>
    buildInitialFormValues(fields)
  );
  const [formError, setFormError] = useState<string | null>(null);
  const [forceCheck, setForceCheck] = useState(true);
  const [autoPoll, setAutoPoll] = useState(false);

  useEffect(() => {
    setFormValues(buildInitialFormValues(fields));
    setFormError(null);
  }, [formKey, fields]);

  // Auto-poll timer when QUEUED and toggle enabled
  useEffect(() => {
    if (run.status !== "queued" || !autoPoll) {
      return;
    }
    const timer = window.setInterval(() => {
      if (!busy) {
        void onCheckStatus(forceCheck);
      }
    }, 4000);
    return () => window.clearInterval(timer);
  }, [run.status, autoPoll, busy, forceCheck, onCheckStatus]);

  const handleFieldChange = (name: string, value: unknown) => {
    setFormValues((prev) => ({ ...prev, [name]: value }));
  };

  const toggleMultiOption = (fieldName: string, optionId: string) => {
    setFormValues((prev) => {
      const current = Array.isArray(prev[fieldName])
        ? (prev[fieldName] as string[])
        : [];
      const next = current.includes(optionId)
        ? current.filter((item) => item !== optionId)
        : [...current, optionId];
      return { ...prev, [fieldName]: next };
    });
  };

  const handleObjectPropChange = (
    fieldName: string,
    propKey: string,
    value: string
  ) => {
    setFormValues((prev) => {
      const current =
        prev[fieldName] && typeof prev[fieldName] === "object"
          ? (prev[fieldName] as Record<string, unknown>)
          : {};
      return {
        ...prev,
        [fieldName]: { ...current, [propKey]: value },
      };
    });
  };

  const handleSubmitForm = async (e: React.FormEvent) => {
    e.preventDefault();
    setFormError(null);

    const payload: Record<string, unknown> = {};
    for (const f of fields) {
      const val = formValues[f.name];
      if (f.options && (f.multiple || f.type === "array")) {
        const arr = Array.isArray(val) ? val : [];
        if (f.required && arr.length === 0) {
          setFormError(`Please select at least one option for "${formatFieldLabel(f.name)}".`);
          return;
        }
        payload[f.name] = arr;
      } else if (f.type === "object" && f.properties) {
        const obj =
          val && typeof val === "object"
            ? (val as Record<string, string>)
            : {};
        const reqProps = f.required_properties || [];
        for (const rp of reqProps) {
          if (!obj[rp] || !String(obj[rp]).trim()) {
            setFormError(
              `Please fill in "${formatFieldLabel(rp)}" under ${formatFieldLabel(f.name)}.`
            );
            return;
          }
        }
        payload[f.name] = obj;
      } else if (f.type === "integer" || f.type === "number") {
        if (val === "" || val === null || val === undefined) {
          if (f.required) {
            setFormError(`Field "${formatFieldLabel(f.name)}" is required.`);
            return;
          }
        } else {
          const parsed =
            f.type === "integer" ? parseInt(String(val), 10) : Number(val);
          if (Number.isNaN(parsed)) {
            setFormError(`Field "${formatFieldLabel(f.name)}" must be a valid number.`);
            return;
          }
          payload[f.name] = parsed;
        }
      } else if (f.type === "boolean") {
        payload[f.name] = Boolean(val);
      } else {
        const strVal = String(val ?? "").trim();
        if (f.required && !strVal) {
          setFormError(`Please provide "${formatFieldLabel(f.name)}".`);
          return;
        }
        if (strVal) {
          payload[f.name] = strVal;
        }
      }
    }

    await onSubmitSelection(payload);
  };

  // ---------- 1. WAITING_INPUT ----------
  if (run.status === "waiting_input") {
    const valErrors = effectivePrompt?.validation_errors || [];

    return (
      <div className="rounded-xl border border-sky-500/35 bg-slate-900/90 p-4 shadow-lg shadow-sky-950/20">
        <div className="flex flex-wrap items-center justify-between gap-2 mb-3">
          <div className="flex items-center gap-2">
            <StatusBadge value={run.status} />
            <span className="text-xs font-mono text-slate-400">
              {run.workflow_key} · step:{" "}
              <span className="text-slate-200">{run.current_step}</span>
            </span>
          </div>
          <span className="text-[11px] font-mono text-slate-500">
            run #{run.id} · v{run.version}
          </span>
        </div>

        <p className="text-sm font-medium text-slate-100 mb-3">
          {effectivePrompt?.prompt || "Provide the required workflow inputs:"}
        </p>

        {valErrors.length > 0 && (
          <div className="mb-3 rounded-lg border border-rose-500/40 bg-rose-500/10 px-3 py-2 text-xs text-rose-200">
            <p className="font-semibold mb-1">Validation issues:</p>
            <ul className="list-disc list-inside space-y-0.5">
              {valErrors.map((err, idx) => (
                <li key={idx}>{err}</li>
              ))}
            </ul>
          </div>
        )}

        {formError && (
          <div className="mb-3 rounded-lg border border-amber-500/40 bg-amber-500/10 px-3 py-2 text-xs text-amber-200">
            {formError}
          </div>
        )}

        <form onSubmit={handleSubmitForm} className="space-y-4">
          {fields.map((field) => {
            const label = formatFieldLabel(field.name);
            const val = formValues[field.name];

            // Option buttons (single-select)
            if (field.options && !field.multiple && field.type !== "array") {
              return (
                <div key={field.name} className="space-y-2">
                  <div className="flex items-baseline justify-between gap-2">
                    <label className="text-xs font-semibold text-slate-200">
                      {label}
                      {field.required && (
                        <span className="text-rose-400 ml-1">*</span>
                      )}
                    </label>
                    {field.description && (
                      <span className="text-[11px] text-slate-400">
                        {field.description}
                      </span>
                    )}
                  </div>
                  {field.options.length === 0 ? (
                    <p className="text-xs text-amber-300">
                      No options were returned by upstream API.
                    </p>
                  ) : (
                    <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
                      {field.options.map((opt) => {
                        const selected = val === opt.id;
                        return (
                          <button
                            key={opt.id}
                            type="button"
                            disabled={busy}
                            onClick={() => handleFieldChange(field.name, opt.id)}
                            className={`flex items-center justify-between gap-2 rounded-lg border px-3 py-2.5 text-left transition-all ${
                              selected
                                ? "border-cyan-400 bg-cyan-500/15 text-cyan-100 ring-1 ring-cyan-400/50"
                                : "border-slate-700/80 bg-slate-950/70 text-slate-300 hover:border-slate-600 hover:bg-slate-800/70"
                            }`}
                          >
                            <span className="text-xs font-medium truncate">
                              {opt.label}
                            </span>
                            <span className="text-[10px] font-mono text-slate-400 shrink-0">
                              {opt.id}
                            </span>
                          </button>
                        );
                      })}
                    </div>
                  )}
                </div>
              );
            }

            // Option checkboxes (multi-select)
            if (field.options && (field.multiple || field.type === "array")) {
              const selectedArr = Array.isArray(val) ? (val as string[]) : [];
              return (
                <div key={field.name} className="space-y-2">
                  <div className="flex items-baseline justify-between gap-2">
                    <label className="text-xs font-semibold text-slate-200">
                      {label}
                      {field.required && (
                        <span className="text-rose-400 ml-1">*</span>
                      )}
                      <span className="ml-2 text-[11px] font-mono text-cyan-400">
                        ({selectedArr.length} selected)
                      </span>
                    </label>
                    {field.description && (
                      <span className="text-[11px] text-slate-400">
                        {field.description}
                      </span>
                    )}
                  </div>
                  <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
                    {field.options.map((opt) => {
                      const checked = selectedArr.includes(opt.id);
                      return (
                        <label
                          key={opt.id}
                          className={`flex cursor-pointer items-center justify-between gap-2 rounded-lg border px-3 py-2 transition-all ${
                            checked
                              ? "border-cyan-400 bg-cyan-500/15 text-cyan-100"
                              : "border-slate-700/80 bg-slate-950/70 text-slate-300 hover:border-slate-600"
                          }`}
                        >
                          <div className="flex items-center gap-2 min-w-0">
                            <input
                              type="checkbox"
                              checked={checked}
                              disabled={busy}
                              onChange={() =>
                                toggleMultiOption(field.name, opt.id)
                              }
                              className="h-3.5 w-3.5 rounded border-slate-600 bg-slate-900 text-cyan-500 focus:ring-cyan-500"
                            />
                            <span className="text-xs font-medium truncate">
                              {opt.label}
                            </span>
                          </div>
                          <span className="text-[10px] font-mono text-slate-400 shrink-0">
                            {opt.id}
                          </span>
                        </label>
                      );
                    })}
                  </div>
                </div>
              );
            }

            // Object field with nested properties (e.g. date_range: start_date / end_date)
            if (field.type === "object" && field.properties) {
              const objVal =
                val && typeof val === "object"
                  ? (val as Record<string, string>)
                  : {};
              const reqProps = field.required_properties || [];
              return (
                <div
                  key={field.name}
                  className="rounded-lg border border-slate-800 bg-slate-950/60 p-3 space-y-2.5"
                >
                  <div className="flex items-baseline justify-between gap-2">
                    <span className="text-xs font-semibold text-slate-200">
                      {label}
                      {field.required && (
                        <span className="text-rose-400 ml-1">*</span>
                      )}
                    </span>
                    {field.description && (
                      <span className="text-[11px] text-slate-400">
                        {field.description}
                      </span>
                    )}
                  </div>
                  <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                    {Object.entries(field.properties).map(([propKey, propDef]) => {
                      const isReq = reqProps.includes(propKey);
                      const isDate = isDateLikeName(propKey);
                      return (
                        <div key={propKey} className="space-y-1">
                          <label className="block text-[11px] font-medium text-slate-300">
                            {formatFieldLabel(propKey)}
                            {isReq && (
                              <span className="text-rose-400 ml-1">*</span>
                            )}
                          </label>
                          {propDef.enum && propDef.enum.length > 0 ? (
                            <select
                              value={objVal[propKey] || ""}
                              disabled={busy}
                              onChange={(e) =>
                                handleObjectPropChange(
                                  field.name,
                                  propKey,
                                  e.target.value
                                )
                              }
                              className="w-full rounded-md border border-slate-700 bg-slate-900 px-2.5 py-1.5 text-xs text-slate-100 focus:border-cyan-500 focus:outline-none"
                            >
                              <option value="">Select…</option>
                              {propDef.enum.map((ev) => (
                                <option key={ev} value={ev}>
                                  {ev}
                                </option>
                              ))}
                            </select>
                          ) : (
                            <input
                              type={isDate ? "date" : "text"}
                              value={objVal[propKey] || ""}
                              disabled={busy}
                              placeholder={
                                isDate ? "YYYY-MM-DD" : `Enter ${propKey}`
                              }
                              onChange={(e) =>
                                handleObjectPropChange(
                                  field.name,
                                  propKey,
                                  e.target.value
                                )
                              }
                              className="w-full rounded-md border border-slate-700 bg-slate-900 px-2.5 py-1.5 text-xs font-mono text-slate-100 focus:border-cyan-500 focus:outline-none"
                            />
                          )}
                        </div>
                      );
                    })}
                  </div>
                </div>
              );
            }

            // Enum field
            if (field.enum && field.enum.length > 0) {
              return (
                <div key={field.name} className="space-y-1.5">
                  <div className="flex items-baseline justify-between gap-2">
                    <label className="text-xs font-semibold text-slate-200">
                      {label}
                      {field.required && (
                        <span className="text-rose-400 ml-1">*</span>
                      )}
                    </label>
                    {field.description && (
                      <span className="text-[11px] text-slate-400">
                        {field.description}
                      </span>
                    )}
                  </div>
                  <div className="flex flex-wrap gap-2">
                    {field.enum.map((item) => {
                      const active = val === item;
                      return (
                        <button
                          key={item}
                          type="button"
                          disabled={busy}
                          onClick={() => handleFieldChange(field.name, item)}
                          className={`rounded-md border px-3 py-1.5 text-xs font-mono uppercase transition-colors ${
                            active
                              ? "border-cyan-400 bg-cyan-500/20 text-cyan-200"
                              : "border-slate-700 bg-slate-950 text-slate-300 hover:border-slate-600"
                          }`}
                        >
                          {item}
                        </button>
                      );
                    })}
                  </div>
                </div>
              );
            }

            // Boolean field
            if (field.type === "boolean") {
              return (
                <label
                  key={field.name}
                  className="flex items-center gap-2 text-xs text-slate-200 cursor-pointer"
                >
                  <input
                    type="checkbox"
                    checked={Boolean(val)}
                    disabled={busy}
                    onChange={(e) =>
                      handleFieldChange(field.name, e.target.checked)
                    }
                    className="h-4 w-4 rounded border-slate-600 bg-slate-900 text-cyan-500"
                  />
                  <span className="font-semibold">{label}</span>
                  {field.description && (
                    <span className="text-slate-400">— {field.description}</span>
                  )}
                </label>
              );
            }

            // Generic string / date / number input
            const inputType =
              field.type === "integer" || field.type === "number"
                ? "number"
                : isDateLikeName(field.name)
                  ? "date"
                  : "text";

            return (
              <div key={field.name} className="space-y-1">
                <label className="block text-xs font-semibold text-slate-200">
                  {label}
                  {field.required && (
                    <span className="text-rose-400 ml-1">*</span>
                  )}
                </label>
                {field.description && (
                  <p className="text-[11px] text-slate-400">
                    {field.description}
                  </p>
                )}
                <input
                  type={inputType}
                  value={String(val ?? "")}
                  disabled={busy}
                  onChange={(e) =>
                    handleFieldChange(field.name, e.target.value)
                  }
                  className="w-full rounded-md border border-slate-700 bg-slate-950 px-3 py-2 text-xs text-slate-100 focus:border-cyan-500 focus:outline-none"
                />
              </div>
            );
          })}

          <div className="flex items-center justify-end pt-1">
            <button
              type="submit"
              disabled={busy}
              className="inline-flex items-center gap-2 rounded-lg bg-cyan-500 px-4 py-2 text-xs font-semibold text-slate-950 hover:bg-cyan-400 disabled:opacity-50 transition-colors"
            >
              {busy ? (
                <Loader2 className="h-3.5 w-3.5 animate-spin" />
              ) : (
                <Send className="h-3.5 w-3.5" />
              )}
              <span>Submit Selection</span>
            </button>
          </div>
        </form>
      </div>
    );
  }

  // ---------- 2. WAITING_CONFIRMATION ----------
  if (run.status === "waiting_confirmation") {
    const conf = pendingConfirmation || run.pending_confirmation;
    const summaryText =
      conf?.target_summary ||
      effectivePrompt?.target_summary ||
      "Review action parameters carefully before proceeding.";

    return (
      <div className="rounded-xl border border-amber-500/40 bg-slate-900/90 p-4 shadow-lg shadow-amber-950/20">
        <div className="flex flex-wrap items-center justify-between gap-2 mb-3">
          <div className="flex items-center gap-2">
            <ShieldAlert className="h-4 w-4 text-amber-400" />
            <StatusBadge value={run.status} />
            <span className="text-xs font-mono text-slate-400">
              step: <span className="text-slate-200">{run.current_step}</span>
            </span>
          </div>
          {conf?.id && (
            <span className="text-[11px] font-mono text-amber-300/80">
              confirmation #{conf.id}
            </span>
          )}
        </div>

        <p className="text-sm font-medium text-slate-100 mb-2">
          {effectivePrompt?.prompt || "Please confirm this action."}
        </p>

        {conf?.operation_key && (
          <div className="mb-2 text-xs font-mono text-amber-300">
            Operation: {conf.operation_key}
          </div>
        )}

        <div className="rounded-lg border border-slate-800 bg-slate-950 p-3 text-xs font-mono text-slate-200 break-words mb-3">
          {summaryText}
        </div>

        {conf?.expires_at && (
          <p className="text-[11px] font-mono text-slate-500 mb-3">
            Expires at: {new Date(conf.expires_at).toLocaleString()}
          </p>
        )}

        <div className="flex flex-wrap items-center gap-2.5">
          <button
            type="button"
            disabled={busy}
            onClick={() => void onSubmitConfirmation("confirm")}
            className="inline-flex items-center gap-1.5 rounded-lg bg-emerald-500 px-4 py-2 text-xs font-semibold text-slate-950 hover:bg-emerald-400 disabled:opacity-50 transition-colors"
          >
            {busy ? (
              <Loader2 className="h-3.5 w-3.5 animate-spin" />
            ) : (
              <CheckCircle2 className="h-3.5 w-3.5" />
            )}
            <span>Confirm Action</span>
          </button>
          <button
            type="button"
            disabled={busy}
            onClick={() => void onSubmitConfirmation("cancel")}
            className="inline-flex items-center gap-1.5 rounded-lg border border-rose-500/40 bg-rose-500/10 px-4 py-2 text-xs font-semibold text-rose-200 hover:bg-rose-500/20 disabled:opacity-50 transition-colors"
          >
            <XCircle className="h-3.5 w-3.5" />
            <span>Cancel</span>
          </button>
        </div>
      </div>
    );
  }

  // ---------- 3. QUEUED ----------
  if (run.status === "queued") {
    return (
      <div className="rounded-xl border border-indigo-500/40 bg-slate-900/90 p-4 shadow-lg shadow-indigo-950/20">
        <div className="flex flex-wrap items-center justify-between gap-2 mb-3">
          <div className="flex items-center gap-2">
            <Clock className="h-4 w-4 text-indigo-400" />
            <StatusBadge value={run.status} />
            <span className="text-xs font-mono text-slate-400">
              run #{run.id}
            </span>
          </div>
          <span className="text-[11px] font-mono text-slate-400">
            checks: {run.check_attempts}
          </span>
        </div>

        <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5 rounded-lg border border-slate-800 bg-slate-950/80 p-3 text-xs font-mono mb-3">
          <div>
            <span className="text-slate-500 block text-[10px] uppercase">
              Upstream Job ID
            </span>
            <span className="text-indigo-200">
              {run.upstream_job_id || "pending"}
            </span>
          </div>
          <div>
            <span className="text-slate-500 block text-[10px] uppercase">
              Next Backoff Window
            </span>
            <span className="text-slate-300">
              {run.next_check_after
                ? new Date(run.next_check_after).toLocaleTimeString()
                : "ready now"}
            </span>
          </div>
        </div>

        {statusCheckInfo?.throttled && (
          <div className="mb-3 rounded-lg border border-amber-500/30 bg-amber-500/10 px-3 py-2 text-xs text-amber-200">
            {statusCheckInfo.message || "Throttled by polling backoff."}
            {typeof statusCheckInfo.retryAfterSeconds === "number" && (
              <span className="font-mono ml-1">
                (retry in ~{statusCheckInfo.retryAfterSeconds}s or enable{" "}
                <code>force: true</code>)
              </span>
            )}
          </div>
        )}

        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex flex-wrap items-center gap-4 text-xs text-slate-300">
            <label className="inline-flex items-center gap-2 cursor-pointer">
              <input
                type="checkbox"
                checked={autoPoll}
                onChange={(e) => setAutoPoll(e.target.checked)}
                className="h-3.5 w-3.5 rounded border-slate-600 bg-slate-950 text-indigo-500"
              />
              <span>Auto-poll (4s)</span>
            </label>
            <label
              className="inline-flex items-center gap-2 cursor-pointer"
              title="Send force: true to bypass polling backoff during local testing"
            >
              <input
                type="checkbox"
                checked={forceCheck}
                onChange={(e) => setForceCheck(e.target.checked)}
                className="h-3.5 w-3.5 rounded border-slate-600 bg-slate-950 text-cyan-500"
              />
              <span className="font-mono text-[11px]">force: true</span>
            </label>
          </div>

          <button
            type="button"
            disabled={busy}
            onClick={() => void onCheckStatus(forceCheck)}
            className="inline-flex items-center gap-1.5 rounded-lg bg-indigo-500 px-3.5 py-2 text-xs font-semibold text-white hover:bg-indigo-400 disabled:opacity-50 transition-colors"
          >
            <RefreshCw className={`h-3.5 w-3.5 ${busy ? "animate-spin" : ""}`} />
            <span>Check Status Now</span>
          </button>
        </div>
      </div>
    );
  }

  // ---------- 4. REAUTH_REQUIRED ----------
  if (run.status === "reauth_required") {
    return (
      <div className="rounded-xl border border-orange-500/45 bg-slate-900/90 p-4 shadow-lg shadow-orange-950/20">
        <div className="flex items-center justify-between gap-2 mb-2.5">
          <div className="flex items-center gap-2">
            <KeyRound className="h-4 w-4 text-orange-400" />
            <StatusBadge value={run.status} />
            <span className="text-xs font-mono text-slate-400">
              step: <span className="text-slate-200">{run.current_step}</span>
            </span>
          </div>
          <span className="text-[11px] font-mono text-slate-500">
            run #{run.id}
          </span>
        </div>

        <p className="text-xs text-orange-200 mb-3">
          {(run.error_data?.message as string) ||
            "Upstream API rejected or lacked a bearer token (401/403). Your workflow state is preserved—enter a fresh upstream token below and retry the step."}
        </p>

        <div className="flex flex-col sm:flex-row gap-2">
          <input
            type="password"
            value={upstreamToken}
            onChange={(e) => onChangeUpstreamToken(e.target.value)}
            placeholder="Paste fresh upstream bearer token (memory-only)…"
            className="flex-1 rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-xs font-mono text-slate-100 focus:border-orange-400 focus:outline-none"
          />
          <button
            type="button"
            disabled={busy}
            onClick={() => void onRetryReauth()}
            className="inline-flex items-center justify-center gap-1.5 rounded-lg bg-orange-500 px-4 py-2 text-xs font-semibold text-slate-950 hover:bg-orange-400 disabled:opacity-50 transition-colors"
          >
            {busy ? (
              <Loader2 className="h-3.5 w-3.5 animate-spin" />
            ) : (
              <RefreshCw className="h-3.5 w-3.5" />
            )}
            <span>Retry Step</span>
          </button>
        </div>
      </div>
    );
  }

  // ---------- 5. COMPLETED / FAILED / CANCELLED / UNKNOWN_OUTCOME ----------
  if (
    run.status === "completed" ||
    run.status === "failed" ||
    run.status === "cancelled" ||
    run.status === "unknown_outcome"
  ) {
    const isSuccess = run.status === "completed";
    const borderColor = isSuccess
      ? "border-emerald-500/35"
      : run.status === "cancelled"
        ? "border-slate-700"
        : run.status === "unknown_outcome"
          ? "border-fuchsia-500/40"
          : "border-rose-500/40";

    const resultEntries = run.result_data ? Object.entries(run.result_data) : [];
    const downloadUrl =
      (run.result_data?.download_url as string | undefined) ||
      (run.result_data?.url as string | undefined) ||
      resultEntries.find(
        ([, v]) =>
          typeof v === "string" &&
          (v.startsWith("http://") || v.startsWith("https://"))
      )?.[1];

    return (
      <div className={`rounded-xl border ${borderColor} bg-slate-900/80 p-4`}>
        <div className="flex flex-wrap items-center justify-between gap-2 mb-3">
          <div className="flex items-center gap-2">
            {isSuccess ? (
              <CheckCircle2 className="h-4 w-4 text-emerald-400" />
            ) : (
              <AlertTriangle
                className={`h-4 w-4 ${
                  run.status === "unknown_outcome"
                    ? "text-fuchsia-400"
                    : run.status === "cancelled"
                      ? "text-slate-400"
                      : "text-rose-400"
                }`}
              />
            )}
            <StatusBadge value={run.status} />
            <span className="text-xs font-mono text-slate-400">
              {run.workflow_key} · run #{run.id}
            </span>
          </div>
          {run.upstream_job_id && (
            <span className="text-[11px] font-mono text-slate-500">
              job: {run.upstream_job_id}
            </span>
          )}
        </div>

        {typeof downloadUrl === "string" && downloadUrl.startsWith("http") && (
          <div className="mb-3">
            <a
              href={downloadUrl}
              target="_blank"
              rel="noopener noreferrer"
              className="inline-flex items-center gap-2 rounded-lg bg-emerald-500 px-3.5 py-2 text-xs font-semibold text-slate-950 hover:bg-emerald-400 transition-colors"
            >
              <span>Open / Download Result</span>
              <ExternalLink className="h-3.5 w-3.5" />
            </a>
          </div>
        )}

        {resultEntries.length > 0 && (
          <div className="rounded-lg border border-slate-800 bg-slate-950/80 p-3 space-y-1.5 mb-2">
            <div className="text-[10px] font-mono uppercase text-slate-500 mb-1">
              Result Metadata
            </div>
            <div className="grid grid-cols-1 sm:grid-cols-2 gap-x-4 gap-y-1.5 text-xs">
              {resultEntries.map(([k, v]) => {
                const strVal =
                  typeof v === "string" ? v : JSON.stringify(v);
                const isLink =
                  typeof v === "string" &&
                  (v.startsWith("http://") || v.startsWith("https://"));
                return (
                  <div key={k} className="min-w-0">
                    <span className="font-mono text-[11px] text-slate-500">
                      {k}:{" "}
                    </span>
                    {isLink ? (
                      <a
                        href={strVal}
                        target="_blank"
                        rel="noopener noreferrer"
                        className="font-mono text-cyan-300 hover:underline break-all"
                      >
                        {strVal}
                      </a>
                    ) : (
                      <span className="font-mono text-slate-200 break-all">
                        {strVal}
                      </span>
                    )}
                  </div>
                );
              })}
            </div>
          </div>
        )}

        {run.error_data && Object.keys(run.error_data).length > 0 && (
          <div className="rounded-lg border border-rose-500/30 bg-rose-950/20 p-3 text-xs space-y-1">
            <div className="text-[10px] font-mono uppercase text-rose-300/80">
              Sanitized Error Details
            </div>
            {typeof run.error_data.message === "string" && (
              <p className="text-rose-200">{run.error_data.message}</p>
            )}
            <div className="flex flex-wrap gap-3 text-[11px] font-mono text-rose-300/80">
              {typeof run.error_data.code === "string" && (
                <span>code: {run.error_data.code}</span>
              )}
              {typeof run.error_data.trace_id === "string" && (
                <span>trace_id: {run.error_data.trace_id}</span>
              )}
              {typeof run.error_data.operation_key === "string" && (
                <span>op: {run.error_data.operation_key}</span>
              )}
            </div>
          </div>
        )}
      </div>
    );
  }

  return null;
}
