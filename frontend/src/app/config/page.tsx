"use client";

import React, { useCallback, useEffect, useMemo, useState } from "react";
import Link from "next/link";
import {
  AlertCircle,
  CheckCircle2,
  ExternalLink,
  FileJson,
  GitBranch,
  Loader2,
  LogIn,
  Plus,
  RefreshCw,
  Rocket,
  Search,
  ShieldCheck,
  Sliders,
} from "lucide-react";
import {
  ApiError,
  BACKEND_URL,
  createAssistant,
  getAssistant,
  listAssistantWorkflows,
  listAssistants,
  listIntegrationOperations,
  listIntegrations,
  publishAssistantRevision,
  publishAssistantWorkflow,
  validateAssistantWorkflow,
} from "@/lib/api";
import { useAuth } from "@/lib/auth";
import type {
  ApiIntegration,
  Assistant,
  ImportedOperation,
  OperationActionPolicy,
  OperationExposureMode,
  OperationGrant,
  OperationGrantInput,
  WorkflowRevisionDetail,
  WorkflowValidationIssue,
  WorkflowValidationResult,
} from "@/lib/types";
import { StatusBadge } from "@/components/StatusBadge";

const STARTER_WORKFLOW_TEMPLATE = {
  format_version: "1.0",
  workflow_key: "starter_guided_flow_v1",
  title: "Starter Guided Workflow",
  description:
    "Minimal valid workflow template that collects user input and finishes with a structured summary.",
  start_step: "collect_details",
  max_auto_transitions: 8,
  steps: {
    collect_details: {
      kind: "collect_input",
      prompt: "Provide a summary label for this request.",
      fields: [
        {
          name: "label",
          type: "string",
          required: true,
          description: "Short display label.",
        },
      ],
      next_step: "done",
    },
    done: {
      kind: "finish",
      outcome: "completed",
      message: "Workflow completed.",
      result_bindings: {
        label: "state.label",
      },
    },
  },
};

interface EditableGrantRow {
  operation: ImportedOperation;
  integrationName: string;
  is_enabled: boolean;
  exposure_mode: OperationExposureMode;
  action_policy: OperationActionPolicy;
  require_confirmation: boolean;
}

export default function ConfigStudioPage() {
  const { session, hydrated } = useAuth();

  const [assistants, setAssistants] = useState<Assistant[]>([]);
  const [selectedAssistantId, setSelectedAssistantId] = useState<number | null>(
    null
  );
  const [assistantDetail, setAssistantDetail] = useState<Assistant | null>(null);
  const [integrations, setIntegrations] = useState<ApiIntegration[]>([]);

  // Form state for active revision
  const [systemPrompt, setSystemPrompt] = useState("");
  const [modelName, setModelName] = useState("gpt-4o-mini");
  const [temperature, setTemperature] = useState("0.2");
  const [maxTokens, setMaxTokens] = useState("1024");
  const [allowBreaking, setAllowBreaking] = useState(false);

  // Operations & Grants table state
  const [grantRows, setGrantRows] = useState<EditableGrantRow[]>([]);
  const [searchQuery, setSearchQuery] = useState("");
  const [showEnabledOnly, setShowEnabledOnly] = useState(false);

  // New Assistant form
  const [showCreateAssistant, setShowCreateAssistant] = useState(false);
  const [newWorkspaceId, setNewWorkspaceId] = useState("1");
  const [newName, setNewName] = useState("");
  const [newDescription, setNewDescription] = useState("");
  const [creatingAssistant, setCreatingAssistant] = useState(false);

  // Loading & feedback
  const [loading, setLoading] = useState(false);
  const [loadingDetail, setLoadingDetail] = useState(false);
  const [publishing, setPublishing] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [successMsg, setSuccessMsg] = useState<string | null>(null);

  // Workflows studio state
  const [workflows, setWorkflows] = useState<WorkflowRevisionDetail[]>([]);
  const [selectedWorkflowId, setSelectedWorkflowId] = useState<number | null>(
    null
  );
  const [workflowJsonText, setWorkflowJsonText] = useState<string>("");
  const [workflowParseError, setWorkflowParseError] = useState<string | null>(
    null
  );
  const [workflowValidation, setWorkflowValidation] =
    useState<WorkflowValidationResult | null>(null);
  const [workflowFeedback, setWorkflowFeedback] = useState<string | null>(null);
  const [validatingWorkflow, setValidatingWorkflow] = useState(false);
  const [publishingWorkflow, setPublishingWorkflow] = useState(false);

  const loadAssistantsList = useCallback(async () => {
    if (!session) return;
    setLoading(true);
    setError(null);
    try {
      const list = await listAssistants();
      setAssistants(list);
      if (list.length > 0) {
        setSelectedAssistantId((prev) =>
          prev && list.some((a) => a.id === prev) ? prev : list[0].id
        );
        setNewWorkspaceId(String(list[0].workspace_id));
      }
    } catch (err) {
      setError(
        err instanceof ApiError ? err.message : "Failed to load assistants."
      );
    } finally {
      setLoading(false);
    }
  }, [session]);

  const loadSelectedAssistant = useCallback(async (assistantId: number) => {
    setLoadingDetail(true);
    setError(null);
    setSuccessMsg(null);
    try {
      const detail = await getAssistant(assistantId);
      setAssistantDetail(detail);

      const activeRev = detail.active_revision;
      setSystemPrompt(activeRev?.system_prompt ?? detail.system_prompt ?? "");
      const ms = activeRev?.model_settings ?? detail.model_settings ?? {};
      setModelName(typeof ms.model === "string" && ms.model ? ms.model : "gpt-4o-mini");
      setTemperature(
        ms.temperature !== undefined && ms.temperature !== null
          ? String(ms.temperature)
          : "0.2"
      );
      setMaxTokens(
        ms.max_tokens !== undefined && ms.max_tokens !== null
          ? String(ms.max_tokens)
          : "1024"
      );

      // Build grant map keyed by imported_operation_id
      const existingGrants: OperationGrant[] =
        detail.operation_grants || activeRev?.grants || [];
      const grantByOpId = new Map<number, OperationGrant>();
      const grantByOpKey = new Map<string, OperationGrant>();
      for (const g of existingGrants) {
        grantByOpId.set(g.imported_operation_id, g);
        grantByOpKey.set(g.operation_key, g);
      }

      // Load workspace integrations & their active operations
      const wsIntegrations = await listIntegrations(detail.workspace_id);
      setIntegrations(wsIntegrations);

      const opsArrays = await Promise.all(
        wsIntegrations.map(async (integ) => {
          if (!integ.active_spec_revision_id) return [];
          const ops = await listIntegrationOperations(integ.id, 200);
          return ops.map((op) => ({ op, integrationName: integ.display_name }));
        })
      );

      const rows: EditableGrantRow[] = [];
      for (const group of opsArrays) {
        for (const { op, integrationName } of group) {
          const existing =
            grantByOpId.get(op.id) || grantByOpKey.get(op.operation_key);
          const isUnsupported = op.support_status === "unsupported";
          const method = (op.private_http_mapping?.method || "GET").toUpperCase();
          const defaultPolicy: OperationActionPolicy =
            method === "DELETE"
              ? "destructive"
              : method === "GET" || method === "HEAD"
                ? "read"
                : "write";

          rows.push({
            operation: op,
            integrationName,
            is_enabled: isUnsupported ? false : Boolean(existing?.is_enabled),
            exposure_mode: existing?.exposure_mode || "direct",
            action_policy: existing?.action_policy || defaultPolicy,
            require_confirmation:
              existing?.action_policy === "destructive"
                ? true
                : Boolean(existing?.require_confirmation ?? defaultPolicy === "destructive"),
          });
        }
      }
      setGrantRows(rows);

      // Load published workflows for this assistant
      const publishedWorkflows = await listAssistantWorkflows(assistantId);
      setWorkflows(publishedWorkflows);
      setWorkflowValidation(null);
      setWorkflowParseError(null);
      setWorkflowFeedback(null);
      if (publishedWorkflows.length > 0) {
        setSelectedWorkflowId(publishedWorkflows[0].id);
        setWorkflowJsonText(
          JSON.stringify(publishedWorkflows[0].definition, null, 2)
        );
      } else {
        setSelectedWorkflowId(null);
        setWorkflowJsonText(JSON.stringify(STARTER_WORKFLOW_TEMPLATE, null, 2));
      }
    } catch (err) {
      setError(
        err instanceof ApiError
          ? err.message
          : "Failed to load assistant details and operations."
      );
    } finally {
      setLoadingDetail(false);
    }
  }, []);

  useEffect(() => {
    if (hydrated && session) {
      void loadAssistantsList();
    }
  }, [hydrated, session, loadAssistantsList]);

  useEffect(() => {
    if (selectedAssistantId && session) {
      void loadSelectedAssistant(selectedAssistantId);
    }
  }, [selectedAssistantId, session, loadSelectedAssistant]);

  const updateRow = (
    opId: number,
    updater: (row: EditableGrantRow) => EditableGrantRow
  ) => {
    setGrantRows((prev) =>
      prev.map((row) => (row.operation.id === opId ? updater(row) : row))
    );
  };

  const filteredRows = useMemo(() => {
    const q = searchQuery.trim().toLowerCase();
    return grantRows.filter((row) => {
      if (showEnabledOnly && !row.is_enabled) return false;
      if (!q) return true;
      return (
        row.operation.operation_key.toLowerCase().includes(q) ||
        row.operation.public_name.toLowerCase().includes(q) ||
        row.operation.summary.toLowerCase().includes(q) ||
        row.integrationName.toLowerCase().includes(q)
      );
    });
  }, [grantRows, searchQuery, showEnabledOnly]);

  const enabledCount = useMemo(
    () => grantRows.filter((r) => r.is_enabled).length,
    [grantRows]
  );

  const handleCreateAssistant = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    setSuccessMsg(null);
    setCreatingAssistant(true);
    try {
      const created = await createAssistant({
        workspace_id: Number(newWorkspaceId) || 1,
        name: newName.trim(),
        description: newDescription.trim(),
      });
      setAssistants((prev) => [created, ...prev]);
      setSelectedAssistantId(created.id);
      setShowCreateAssistant(false);
      setNewName("");
      setNewDescription("");
      setSuccessMsg(`Created assistant "${created.name}" (#${created.id}).`);
    } catch (err) {
      setError(
        err instanceof ApiError ? err.message : "Failed to create assistant."
      );
    } finally {
      setCreatingAssistant(false);
    }
  };

  const handlePublish = async () => {
    if (!selectedAssistantId) return;
    setError(null);
    setSuccessMsg(null);
    setPublishing(true);

    try {
      const parsedTemp = Number(temperature);
      const parsedMaxTokens = parseInt(maxTokens, 10);
      const modelSettings: Record<string, unknown> = {
        model: modelName.trim() || "gpt-4o-mini",
      };
      if (!Number.isNaN(parsedTemp)) modelSettings.temperature = parsedTemp;
      if (!Number.isNaN(parsedMaxTokens) && parsedMaxTokens > 0) {
        modelSettings.max_tokens = parsedMaxTokens;
      }

      const grants: OperationGrantInput[] = grantRows
        .filter((r) => r.is_enabled && r.operation.support_status === "supported")
        .map((r) => ({
          imported_operation_id: r.operation.id,
          exposure_mode: r.exposure_mode,
          action_policy: r.action_policy,
          require_confirmation:
            r.action_policy === "destructive" ? true : r.require_confirmation,
          is_enabled: true,
        }));

      const res = await publishAssistantRevision(selectedAssistantId, {
        system_prompt: systemPrompt,
        model_settings: modelSettings,
        grants,
        allow_breaking: allowBreaking,
      });

      setSuccessMsg(
        `Published AssistantRevision v${res.data.version_number} with ${res.data.grants?.length ?? grants.length} grant(s).`
      );
      await loadAssistantsList();
      await loadSelectedAssistant(selectedAssistantId);
    } catch (err) {
      if (err instanceof ApiError) {
        const detailText =
          err.details && typeof err.details === "object"
            ? ` — ${JSON.stringify(err.details)}`
            : "";
        setError(`${err.message}${detailText}`);
      } else {
        setError("Failed to publish assistant revision.");
      }
    } finally {
      setPublishing(false);
    }
  };

  const parseWorkflowEditorJson = (): Record<string, unknown> | null => {
    setWorkflowParseError(null);
    setWorkflowFeedback(null);
    try {
      const parsed: unknown = JSON.parse(workflowJsonText);
      if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
        setWorkflowParseError("Workflow definition must be a JSON object.");
        return null;
      }
      return parsed as Record<string, unknown>;
    } catch (err) {
      setWorkflowParseError(
        err instanceof Error ? `Invalid JSON: ${err.message}` : "Invalid JSON."
      );
      return null;
    }
  };

  const handleLoadStarterTemplate = () => {
    setSelectedWorkflowId(null);
    setWorkflowJsonText(JSON.stringify(STARTER_WORKFLOW_TEMPLATE, null, 2));
    setWorkflowParseError(null);
    setWorkflowValidation(null);
    setWorkflowFeedback(null);
  };

  const handleSelectWorkflow = (wf: WorkflowRevisionDetail) => {
    setSelectedWorkflowId(wf.id);
    setWorkflowJsonText(JSON.stringify(wf.definition, null, 2));
    setWorkflowParseError(null);
    setWorkflowValidation(null);
    setWorkflowFeedback(null);
  };

  const handleValidateWorkflow = async () => {
    if (!selectedAssistantId) return;
    const parsed = parseWorkflowEditorJson();
    if (!parsed) return;

    setValidatingWorkflow(true);
    setWorkflowValidation(null);
    try {
      const result = await validateAssistantWorkflow(
        selectedAssistantId,
        parsed
      );
      setWorkflowValidation(result);
    } catch (err) {
      setWorkflowParseError(
        err instanceof ApiError
          ? err.message
          : "Failed to validate workflow definition."
      );
    } finally {
      setValidatingWorkflow(false);
    }
  };

  const handlePublishWorkflow = async () => {
    if (!selectedAssistantId) return;
    const parsed = parseWorkflowEditorJson();
    if (!parsed) return;

    setPublishingWorkflow(true);
    setWorkflowValidation(null);
    setWorkflowFeedback(null);
    try {
      const res = await publishAssistantWorkflow(selectedAssistantId, parsed);
      const published = res.data;
      setWorkflowFeedback(
        `Published workflow "${published.workflow_key}" v${published.version_number}.`
      );
      const refreshed = await listAssistantWorkflows(selectedAssistantId);
      setWorkflows(refreshed);
      setSelectedWorkflowId(published.id);
      setWorkflowJsonText(JSON.stringify(published.definition, null, 2));
      setWorkflowValidation({
        valid: true,
        workflow_key: published.workflow_key,
        referenced_operation_keys: published.referenced_operation_keys,
        errors: [],
      });
      await loadAssistantsList();
    } catch (err) {
      if (err instanceof ApiError) {
        const detailsObj =
          err.details && typeof err.details === "object"
            ? (err.details as Record<string, unknown>)
            : null;
        if (detailsObj && Array.isArray(detailsObj.errors)) {
          setWorkflowValidation({
            valid: false,
            errors: detailsObj.errors as WorkflowValidationIssue[],
          });
        } else {
          setWorkflowParseError(err.message);
        }
      } else {
        setWorkflowParseError("Failed to publish workflow.");
      }
    } finally {
      setPublishingWorkflow(false);
    }
  };

  if (hydrated && !session) {
    return (
      <div className="flex-1 flex items-center justify-center p-6">
        <div className="max-w-md w-full rounded-2xl border border-slate-800 bg-slate-900/70 p-8 text-center space-y-4">
          <h1 className="text-lg font-semibold text-slate-100">
            Sign in to configure System Prompts &amp; Grants
          </h1>
          <p className="text-xs text-slate-400">
            Workspace admin privileges are required to publish new assistant
            revisions.
          </p>
          <Link
            href="/login"
            className="inline-flex items-center gap-2 rounded-lg bg-cyan-500 px-4 py-2 text-xs font-semibold text-slate-950 hover:bg-cyan-400"
          >
            <LogIn className="h-3.5 w-3.5" />
            <span>Sign In</span>
          </Link>
        </div>
      </div>
    );
  }

  return (
    <div className="mx-auto w-full max-w-[1440px] px-4 sm:px-6 py-6 space-y-6">
      {/* Header */}
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div className="flex items-center gap-3">
          <div className="flex h-10 w-10 items-center justify-center rounded-xl bg-cyan-500/15 border border-cyan-500/30 text-cyan-400">
            <Sliders className="h-5 w-5" />
          </div>
          <div>
            <h1 className="text-xl font-semibold text-slate-100">
              System Prompt, Model Settings &amp; Operation Grants Studio
            </h1>
            <p className="text-xs text-slate-400">
              Edit prompts, tune model parameters, grant OpenAPI operations, and
              atomically publish immutable revisions.
            </p>
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <a
            href={`${BACKEND_URL}/admin/conversations/workflowrevision/`}
            target="_blank"
            rel="noopener noreferrer"
            className="inline-flex items-center gap-1.5 rounded-lg border border-slate-800 bg-slate-950 px-2.5 py-2 text-[11px] font-medium text-slate-400 hover:text-slate-200 hover:bg-slate-900 transition-colors"
          >
            <span>Django Admin</span>
            <ExternalLink className="h-3 w-3 text-slate-500" />
          </a>
          <button
            type="button"
            onClick={() => setShowCreateAssistant((v) => !v)}
            className="inline-flex items-center gap-1.5 rounded-lg border border-cyan-500/40 bg-cyan-500/10 px-3 py-2 text-xs font-semibold text-cyan-300 hover:bg-cyan-500/20 transition-colors"
          >
            <Plus className="h-3.5 w-3.5" />
            <span>New Assistant</span>
          </button>
        </div>
      </div>

      {/* Create Assistant Drawer */}
      {showCreateAssistant && (
        <form
          onSubmit={handleCreateAssistant}
          className="rounded-xl border border-cyan-500/30 bg-slate-900/80 p-4 space-y-3"
        >
          <div className="text-xs font-semibold text-cyan-300">
            Create Workspace Assistant
          </div>
          <div className="grid grid-cols-1 sm:grid-cols-4 gap-3">
            <div>
              <label className="block text-[11px] text-slate-400 mb-1">
                Workspace ID
              </label>
              <input
                type="number"
                min={1}
                required
                value={newWorkspaceId}
                onChange={(e) => setNewWorkspaceId(e.target.value)}
                className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-xs font-mono text-slate-100"
              />
            </div>
            <div>
              <label className="block text-[11px] text-slate-400 mb-1">
                Assistant Name
              </label>
              <input
                type="text"
                required
                value={newName}
                onChange={(e) => setNewName(e.target.value)}
                placeholder="e.g. Acme Analytics Copilot"
                className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-xs text-slate-100"
              />
            </div>
            <div className="sm:col-span-2">
              <label className="block text-[11px] text-slate-400 mb-1">
                Description
              </label>
              <input
                type="text"
                value={newDescription}
                onChange={(e) => setNewDescription(e.target.value)}
                placeholder="Optional description"
                className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-xs text-slate-100"
              />
            </div>
          </div>
          <div className="flex justify-end gap-2">
            <button
              type="button"
              onClick={() => setShowCreateAssistant(false)}
              className="rounded-lg border border-slate-700 px-3 py-1.5 text-xs text-slate-300 hover:bg-slate-800"
            >
              Cancel
            </button>
            <button
              type="submit"
              disabled={creatingAssistant}
              className="inline-flex items-center gap-1.5 rounded-lg bg-cyan-500 px-4 py-1.5 text-xs font-semibold text-slate-950 hover:bg-cyan-400 disabled:opacity-50"
            >
              {creatingAssistant && <Loader2 className="h-3.5 w-3.5 animate-spin" />}
              <span>Create Assistant</span>
            </button>
          </div>
        </form>
      )}

      {/* Alerts */}
      {error && (
        <div className="flex items-start gap-2 rounded-xl border border-rose-500/40 bg-rose-500/10 p-3.5 text-xs text-rose-200">
          <AlertCircle className="h-4 w-4 shrink-0 text-rose-400 mt-0.5" />
          <span className="break-words">{error}</span>
        </div>
      )}
      {successMsg && (
        <div className="flex items-start gap-2 rounded-xl border border-emerald-500/40 bg-emerald-500/10 p-3.5 text-xs text-emerald-200">
          <CheckCircle2 className="h-4 w-4 shrink-0 text-emerald-400 mt-0.5" />
          <span>{successMsg}</span>
        </div>
      )}

      {/* Assistant Selector & Active Revision Bar */}
      <div className="grid grid-cols-1 lg:grid-cols-3 gap-4">
        <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-4 space-y-2">
          <div className="flex items-center justify-between">
            <label className="text-[11px] font-mono uppercase text-slate-400">
              Select Assistant
            </label>
            <button
              type="button"
              onClick={() => void loadAssistantsList()}
              disabled={loading}
              className="text-[11px] text-slate-400 hover:text-cyan-300 inline-flex items-center gap-1"
            >
              <RefreshCw className={`h-3 w-3 ${loading ? "animate-spin" : ""}`} />
              Refresh
            </button>
          </div>
          <select
            value={selectedAssistantId ?? ""}
            onChange={(e) => setSelectedAssistantId(Number(e.target.value) || null)}
            className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-xs text-slate-100 focus:border-cyan-500 focus:outline-none"
          >
            {assistants.length === 0 ? (
              <option value="">No assistants available</option>
            ) : (
              assistants.map((a) => (
                <option key={a.id} value={a.id}>
                  #{a.id} — {a.name} (workspace #{a.workspace_id})
                </option>
              ))
            )}
          </select>
        </div>

        <div className="lg:col-span-2 rounded-xl border border-slate-800 bg-slate-900/60 p-4 flex flex-wrap items-center justify-between gap-4">
          <div className="space-y-1">
            <div className="text-[11px] font-mono uppercase text-slate-400">
              Active Published Revision
            </div>
            {loadingDetail ? (
              <div className="text-xs text-slate-400 flex items-center gap-1.5">
                <Loader2 className="h-3.5 w-3.5 animate-spin text-cyan-400" />
                Loading revision…
              </div>
            ) : assistantDetail?.active_revision ? (
              <div className="flex flex-wrap items-center gap-2.5 text-xs">
                <span className="rounded-md border border-emerald-500/35 bg-emerald-500/15 px-2 py-0.5 font-mono font-semibold text-emerald-300">
                  v{assistantDetail.active_revision.version_number}
                </span>
                <span className="text-slate-300 font-mono">
                  Published:{" "}
                  {assistantDetail.active_revision.published_at
                    ? new Date(
                        assistantDetail.active_revision.published_at
                      ).toLocaleString()
                    : "—"}
                </span>
                <span className="text-slate-500">·</span>
                <span className="text-slate-400 font-mono">
                  {integrations.length} workspace integration(s)
                </span>
              </div>
            ) : (
              <div className="text-xs text-amber-300">
                No published revision yet — configure below and click Publish.
              </div>
            )}
          </div>

          <div className="flex items-center gap-3">
            <label className="inline-flex items-center gap-1.5 text-xs text-slate-300 cursor-pointer">
              <input
                type="checkbox"
                checked={allowBreaking}
                onChange={(e) => setAllowBreaking(e.target.checked)}
                className="h-3.5 w-3.5 rounded border-slate-600 bg-slate-950 text-amber-500"
              />
              <span className="font-mono text-[11px]">allow_breaking</span>
            </label>

            <button
              type="button"
              disabled={!selectedAssistantId || publishing || loadingDetail}
              onClick={() => void handlePublish()}
              className="inline-flex items-center gap-2 rounded-lg bg-cyan-500 px-4 py-2 text-xs font-semibold text-slate-950 hover:bg-cyan-400 disabled:opacity-50 transition-colors"
            >
              {publishing ? (
                <Loader2 className="h-3.5 w-3.5 animate-spin" />
              ) : (
                <Rocket className="h-3.5 w-3.5" />
              )}
              <span>Publish New Revision</span>
            </button>
          </div>
        </div>
      </div>

      {/* System Prompt & Model Settings */}
      <div className="grid grid-cols-1 lg:grid-cols-3 gap-4">
        <div className="lg:col-span-2 rounded-xl border border-slate-800 bg-slate-900/60 p-4 space-y-2">
          <div className="flex items-center justify-between">
            <label
              htmlFor="system-prompt"
              className="text-xs font-semibold text-slate-200"
            >
              System Prompt
            </label>
            <span className="text-[11px] font-mono text-slate-500">
              {systemPrompt.length} chars
            </span>
          </div>
          <textarea
            id="system-prompt"
            rows={7}
            value={systemPrompt}
            onChange={(e) => setSystemPrompt(e.target.value)}
            placeholder="Define persona, safety boundaries, and instructions for using granted OpenAPI tools…"
            className="w-full rounded-lg border border-slate-700 bg-slate-950 p-3 text-xs font-mono text-slate-100 leading-relaxed focus:border-cyan-500 focus:outline-none"
          />
        </div>

        <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-4 space-y-3.5">
          <div className="text-xs font-semibold text-slate-200">
            Model Settings
          </div>

          <div className="space-y-1.5">
            <label className="block text-[11px] text-slate-400 font-mono">
              model
            </label>
            <input
              type="text"
              value={modelName}
              onChange={(e) => setModelName(e.target.value)}
              placeholder="openai/gpt-4o"
              className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-xs font-mono text-slate-100 focus:border-cyan-500 focus:outline-none"
            />
            <div className="flex flex-wrap items-center gap-1.5 pt-0.5">
              {(["openai/gpt-5", "openai/gpt-4o", "openai/gpt-4o-mini"] as const).map(
                (preset) => {
                  const active = modelName.trim() === preset;
                  return (
                    <button
                      key={preset}
                      type="button"
                      onClick={() => setModelName(preset)}
                      className={`rounded-md border px-2 py-0.5 text-[10px] font-mono transition-colors ${
                        active
                          ? "border-cyan-400 bg-cyan-500/20 text-cyan-200 font-semibold"
                          : "border-slate-700 bg-slate-950 text-slate-400 hover:border-cyan-500/50 hover:text-slate-200"
                      }`}
                    >
                      {preset}
                    </button>
                  );
                }
              )}
            </div>
          </div>

          <div className="grid grid-cols-2 gap-3">
            <div className="space-y-1">
              <label className="block text-[11px] text-slate-400 font-mono">
                temperature
              </label>
              <input
                type="number"
                step="0.05"
                min="0"
                max="2"
                value={temperature}
                onChange={(e) => setTemperature(e.target.value)}
                className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-xs font-mono text-slate-100 focus:border-cyan-500 focus:outline-none"
              />
            </div>

            <div className="space-y-1">
              <label className="block text-[11px] text-slate-400 font-mono">
                max_tokens
              </label>
              <input
                type="number"
                step="64"
                min="64"
                value={maxTokens}
                onChange={(e) => setMaxTokens(e.target.value)}
                className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-xs font-mono text-slate-100 focus:border-cyan-500 focus:outline-none"
              />
            </div>
          </div>

          <p className="text-[11px] text-slate-500 leading-relaxed pt-1">
            Saved on the published{" "}
            <code className="text-slate-300">AssistantRevision</code>. Existing
            conversations stay pinned to their revision until a new conversation
            is created or revision updates take effect.
          </p>
        </div>
      </div>

      {/* Operation Grants Table */}
      <div className="rounded-xl border border-slate-800 bg-slate-900/60 overflow-hidden">
        <div className="flex flex-wrap items-center justify-between gap-3 border-b border-slate-800 px-4 py-3 bg-slate-900/80">
          <div className="flex items-center gap-2.5">
            <h2 className="text-sm font-semibold text-slate-100">
              Operation Grants
            </h2>
            <span className="rounded-full bg-cyan-500/15 border border-cyan-500/30 px-2 py-0.5 text-[11px] font-mono text-cyan-300">
              {enabledCount} / {grantRows.length} enabled
            </span>
          </div>

          <div className="flex flex-wrap items-center gap-3">
            <label className="inline-flex items-center gap-1.5 text-xs text-slate-300 cursor-pointer">
              <input
                type="checkbox"
                checked={showEnabledOnly}
                onChange={(e) => setShowEnabledOnly(e.target.checked)}
                className="h-3.5 w-3.5 rounded border-slate-600 bg-slate-950 text-cyan-500"
              />
              <span>Granted only</span>
            </label>
            <div className="relative">
              <Search className="h-3.5 w-3.5 text-slate-500 absolute left-2.5 top-1/2 -translate-y-1/2" />
              <input
                type="text"
                value={searchQuery}
                onChange={(e) => setSearchQuery(e.target.value)}
                placeholder="Filter operations…"
                className="rounded-lg border border-slate-700 bg-slate-950 pl-8 pr-3 py-1.5 text-xs text-slate-100 placeholder:text-slate-500 focus:border-cyan-500 focus:outline-none w-56"
              />
            </div>
          </div>
        </div>

        <div className="overflow-x-auto">
          <table className="w-full text-left border-collapse text-xs">
            <thead>
              <tr className="border-b border-slate-800 bg-slate-950/70 text-[11px] font-mono uppercase text-slate-400">
                <th className="px-4 py-2.5">Enabled</th>
                <th className="px-4 py-2.5">Operation</th>
                <th className="px-4 py-2.5">Support</th>
                <th className="px-4 py-2.5">Exposure Mode</th>
                <th className="px-4 py-2.5">Action Policy</th>
                <th className="px-4 py-2.5">Require Confirmation</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-800/70">
              {loadingDetail ? (
                <tr>
                  <td colSpan={6} className="px-4 py-8 text-center text-slate-400">
                    Loading workspace operations…
                  </td>
                </tr>
              ) : filteredRows.length === 0 ? (
                <tr>
                  <td colSpan={6} className="px-4 py-8 text-center text-slate-500">
                    No operations found. Import and activate an OpenAPI spec on the{" "}
                    <Link href="/specs" className="text-cyan-400 hover:underline">
                      Spec Importer
                    </Link>{" "}
                    page first.
                  </td>
                </tr>
              ) : (
                filteredRows.map((row) => {
                  const isUnsupported =
                    row.operation.support_status === "unsupported";
                  const isDestructive = row.action_policy === "destructive";
                  return (
                    <tr
                      key={row.operation.id}
                      className={`transition-colors ${
                        row.is_enabled
                          ? "bg-cyan-500/[0.03] hover:bg-cyan-500/[0.06]"
                          : "hover:bg-slate-900/60"
                      }`}
                    >
                      <td className="px-4 py-3">
                        <input
                          type="checkbox"
                          checked={row.is_enabled}
                          disabled={isUnsupported}
                          title={
                            isUnsupported
                              ? row.operation.support_reason ||
                                "Operation is unsupported and cannot be granted"
                              : "Toggle operation grant"
                          }
                          onChange={(e) =>
                            updateRow(row.operation.id, (r) => ({
                              ...r,
                              is_enabled: e.target.checked,
                            }))
                          }
                          className="h-4 w-4 rounded border-slate-600 bg-slate-950 text-cyan-500 disabled:opacity-35 disabled:cursor-not-allowed"
                        />
                      </td>
                      <td className="px-4 py-3 max-w-md">
                        <div className="flex items-center gap-2">
                          <StatusBadge
                            value={
                              row.operation.private_http_mapping?.method || "GET"
                            }
                          />
                          <span className="font-mono font-medium text-slate-100 truncate">
                            {row.operation.operation_key}
                          </span>
                        </div>
                        <div className="mt-1 flex items-center gap-2 text-[11px] text-slate-400">
                          <span className="font-mono text-slate-300">
                            {row.operation.public_name}
                          </span>
                          <span>·</span>
                          <span className="truncate">{row.integrationName}</span>
                        </div>
                        {row.operation.summary && (
                          <div className="text-[11px] text-slate-500 truncate mt-0.5">
                            {row.operation.summary}
                          </div>
                        )}
                      </td>
                      <td className="px-4 py-3">
                        <StatusBadge
                          value={row.operation.support_status}
                          title={row.operation.support_reason || undefined}
                        />
                        {isUnsupported && row.operation.support_reason && (
                          <div className="mt-1 text-[10px] text-rose-300/80 max-w-[200px] truncate" title={row.operation.support_reason}>
                            {row.operation.support_reason}
                          </div>
                        )}
                      </td>
                      <td className="px-4 py-3">
                        <select
                          value={row.exposure_mode}
                          disabled={isUnsupported || !row.is_enabled}
                          onChange={(e) =>
                            updateRow(row.operation.id, (r) => ({
                              ...r,
                              exposure_mode: e.target.value as OperationExposureMode,
                            }))
                          }
                          className="rounded-md border border-slate-700 bg-slate-950 px-2.5 py-1 text-xs font-mono text-slate-200 disabled:opacity-40"
                        >
                          <option value="direct">direct</option>
                          <option value="workflow_only">workflow_only</option>
                        </select>
                      </td>
                      <td className="px-4 py-3">
                        <select
                          value={row.action_policy}
                          disabled={isUnsupported || !row.is_enabled}
                          onChange={(e) => {
                            const nextPolicy = e.target
                              .value as OperationActionPolicy;
                            updateRow(row.operation.id, (r) => ({
                              ...r,
                              action_policy: nextPolicy,
                              require_confirmation:
                                nextPolicy === "destructive"
                                  ? true
                                  : r.require_confirmation,
                            }));
                          }}
                          className="rounded-md border border-slate-700 bg-slate-950 px-2.5 py-1 text-xs font-mono text-slate-200 disabled:opacity-40"
                        >
                          <option value="read">read</option>
                          <option value="write">write</option>
                          <option value="destructive">destructive</option>
                        </select>
                      </td>
                      <td className="px-4 py-3">
                        <label className="inline-flex items-center gap-2 cursor-pointer">
                          <input
                            type="checkbox"
                            checked={isDestructive || row.require_confirmation}
                            disabled={
                              isUnsupported || !row.is_enabled || isDestructive
                            }
                            onChange={(e) =>
                              updateRow(row.operation.id, (r) => ({
                                ...r,
                                require_confirmation: e.target.checked,
                              }))
                            }
                            className="h-4 w-4 rounded border-slate-600 bg-slate-950 text-amber-500 disabled:opacity-40"
                          />
                          <span className="text-[11px] font-mono text-slate-400">
                            {isDestructive ? "forced" : row.require_confirmation ? "yes" : "no"}
                          </span>
                        </label>
                      </td>
                    </tr>
                  );
                })
              )}
            </tbody>
          </table>
        </div>
      </div>

      {/* Declarative Workflows Studio */}
      <div className="rounded-xl border border-slate-800 bg-slate-900/60 overflow-hidden">
        <div className="flex flex-wrap items-center justify-between gap-3 border-b border-slate-800 px-4 py-3 bg-slate-900/80">
          <div className="flex items-center gap-2.5">
            <GitBranch className="h-4 w-4 text-indigo-400" />
            <h2 className="text-sm font-semibold text-slate-100">
              Declarative Workflows
            </h2>
            <span className="rounded-full bg-indigo-500/15 border border-indigo-500/30 px-2 py-0.5 text-[11px] font-mono text-indigo-300">
              {workflows.length} published
            </span>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              onClick={handleLoadStarterTemplate}
              disabled={!selectedAssistantId}
              className="inline-flex items-center gap-1.5 rounded-lg border border-slate-700 bg-slate-950 px-3 py-1.5 text-xs font-medium text-slate-200 hover:border-indigo-500/50 hover:text-indigo-200 disabled:opacity-40 transition-colors"
            >
              <FileJson className="h-3.5 w-3.5 text-indigo-400" />
              <span>Load Starter Template</span>
            </button>
            <button
              type="button"
              onClick={() => void handleValidateWorkflow()}
              disabled={!selectedAssistantId || validatingWorkflow || loadingDetail}
              className="inline-flex items-center gap-1.5 rounded-lg border border-cyan-500/40 bg-cyan-500/10 px-3 py-1.5 text-xs font-semibold text-cyan-200 hover:bg-cyan-500/20 disabled:opacity-40 transition-colors"
            >
              {validatingWorkflow ? (
                <Loader2 className="h-3.5 w-3.5 animate-spin" />
              ) : (
                <ShieldCheck className="h-3.5 w-3.5" />
              )}
              <span>Validate</span>
            </button>
            <button
              type="button"
              onClick={() => void handlePublishWorkflow()}
              disabled={!selectedAssistantId || publishingWorkflow || loadingDetail}
              className="inline-flex items-center gap-1.5 rounded-lg bg-indigo-500 px-3.5 py-1.5 text-xs font-semibold text-white hover:bg-indigo-400 disabled:opacity-40 transition-colors"
            >
              {publishingWorkflow ? (
                <Loader2 className="h-3.5 w-3.5 animate-spin" />
              ) : (
                <Rocket className="h-3.5 w-3.5" />
              )}
              <span>Publish Workflow</span>
            </button>
          </div>
        </div>

        <div className="grid grid-cols-1 lg:grid-cols-3 divide-y lg:divide-y-0 lg:divide-x divide-slate-800">
          {/* Left column: Published Workflows list */}
          <div className="p-4 space-y-2.5">
            <div className="text-[11px] font-mono uppercase text-slate-400">
              Published Revisions
            </div>
            {loadingDetail ? (
              <div className="text-xs text-slate-400 flex items-center gap-1.5 py-4">
                <Loader2 className="h-3.5 w-3.5 animate-spin text-indigo-400" />
                Loading workflows…
              </div>
            ) : workflows.length === 0 ? (
              <div className="rounded-lg border border-dashed border-slate-800 p-4 text-xs text-slate-500 leading-relaxed">
                No workflows published for this assistant yet. Click{" "}
                <strong className="text-slate-300">Load Starter Template</strong>{" "}
                or paste a{" "}
                <code className="text-slate-300">format_version: &quot;1.0&quot;</code>{" "}
                JSON definition to validate and publish.
              </div>
            ) : (
              <div className="space-y-1.5 max-h-[380px] overflow-y-auto pr-0.5">
                {workflows.map((wf) => {
                  const isSelected = wf.id === selectedWorkflowId;
                  return (
                    <button
                      key={wf.id}
                      type="button"
                      onClick={() => handleSelectWorkflow(wf)}
                      className={`w-full text-left rounded-lg border px-3 py-2.5 transition-colors ${
                        isSelected
                          ? "border-indigo-500/60 bg-indigo-500/10 text-slate-100"
                          : "border-slate-800 bg-slate-950/60 text-slate-300 hover:border-slate-700 hover:bg-slate-900"
                      }`}
                    >
                      <div className="flex items-center justify-between gap-2">
                        <span className="font-mono text-xs font-semibold truncate text-indigo-200">
                          {wf.workflow_key}
                        </span>
                        <span className="rounded bg-emerald-500/15 border border-emerald-500/30 px-1.5 py-0.5 font-mono text-[10px] text-emerald-300 shrink-0">
                          v{wf.version_number}
                        </span>
                      </div>
                      <div className="mt-1 flex items-center justify-between gap-2 text-[10px] font-mono text-slate-400">
                        <span>
                          {wf.referenced_operation_keys.length} operation(s)
                        </span>
                        <span>
                          {wf.published_at
                            ? new Date(wf.published_at).toLocaleDateString()
                            : "—"}
                        </span>
                      </div>
                    </button>
                  );
                })}
              </div>
            )}
          </div>

          {/* Right 2 columns: JSON Editor & Validation Feedback */}
          <div className="lg:col-span-2 p-4 space-y-3">
            <div className="flex items-center justify-between">
              <label
                htmlFor="workflow-json-editor"
                className="text-xs font-semibold text-slate-200"
              >
                Workflow Definition JSON (format_version 1.0)
              </label>
              <span className="text-[11px] font-mono text-slate-500">
                Click any revision on the left to load &amp; edit
              </span>
            </div>

            <textarea
              id="workflow-json-editor"
              rows={15}
              value={workflowJsonText}
              onChange={(e) => {
                setWorkflowJsonText(e.target.value);
                setWorkflowParseError(null);
              }}
              spellCheck={false}
              placeholder='{"format_version": "1.0", "workflow_key": "my_workflow_v1", ...}'
              className="w-full rounded-lg border border-slate-700 bg-slate-950 p-3 text-xs font-mono text-slate-100 leading-relaxed focus:border-indigo-500 focus:outline-none"
            />

            {workflowFeedback && (
              <div className="flex items-start gap-2 rounded-lg border border-emerald-500/40 bg-emerald-500/10 p-3 text-xs text-emerald-200">
                <CheckCircle2 className="h-4 w-4 shrink-0 text-emerald-400 mt-0.5" />
                <span>{workflowFeedback}</span>
              </div>
            )}

            {workflowParseError && (
              <div className="flex items-start gap-2 rounded-lg border border-rose-500/40 bg-rose-500/10 p-3 text-xs text-rose-200">
                <AlertCircle className="h-4 w-4 shrink-0 text-rose-400 mt-0.5" />
                <span className="break-words">{workflowParseError}</span>
              </div>
            )}

            {workflowValidation && (
              <div
                className={`rounded-lg border p-3 text-xs space-y-2 ${
                  workflowValidation.valid
                    ? "border-emerald-500/40 bg-emerald-500/10 text-emerald-200"
                    : "border-rose-500/40 bg-rose-500/10 text-rose-200"
                }`}
              >
                {workflowValidation.valid ? (
                  <>
                    <div className="flex flex-wrap items-center gap-2 font-semibold text-emerald-300">
                      <CheckCircle2 className="h-4 w-4" />
                      <span>Valid workflow</span>
                      {workflowValidation.workflow_key && (
                        <code className="rounded bg-emerald-950/80 border border-emerald-500/30 px-1.5 py-0.5 font-mono text-[11px] text-emerald-200">
                          {workflowValidation.workflow_key}
                        </code>
                      )}
                    </div>
                    <div className="text-[11px] text-emerald-200/90">
                      Referenced operations:{" "}
                      {workflowValidation.referenced_operation_keys &&
                      workflowValidation.referenced_operation_keys.length > 0 ? (
                        <span className="inline-flex flex-wrap gap-1 ml-1">
                          {workflowValidation.referenced_operation_keys.map(
                            (opKey) => (
                              <code
                                key={opKey}
                                className="rounded bg-slate-950/70 border border-emerald-500/30 px-1.5 py-0.5 font-mono text-[10px] text-emerald-200"
                              >
                                {opKey}
                              </code>
                            )
                          )}
                        </span>
                      ) : (
                        <span className="font-mono text-slate-300">none</span>
                      )}
                    </div>
                  </>
                ) : (
                  <>
                    <div className="flex items-center gap-2 font-semibold text-rose-300">
                      <AlertCircle className="h-4 w-4" />
                      <span>
                        Validation failed ({workflowValidation.errors.length}{" "}
                        issue{workflowValidation.errors.length === 1 ? "" : "s"})
                      </span>
                    </div>
                    <ul className="space-y-1.5 max-h-48 overflow-y-auto pr-1">
                      {workflowValidation.errors.map((issue, idx) => (
                        <li
                          key={`${issue.code}-${issue.path}-${idx}`}
                          className="rounded border border-rose-500/30 bg-slate-950/80 px-2.5 py-1.5 text-[11px]"
                        >
                          <div className="flex flex-wrap items-center gap-2 font-mono">
                            <span className="rounded bg-rose-500/20 px-1.5 py-0.5 text-[10px] text-rose-200">
                              {issue.code}
                            </span>
                            {issue.path && (
                              <span className="text-amber-300">{issue.path}</span>
                            )}
                          </div>
                          <p className="mt-1 text-slate-200">{issue.message}</p>
                        </li>
                      ))}
                    </ul>
                  </>
                )}
              </div>
            )}
          </div>
        </div>
      </div>
    </div>
  );
}
