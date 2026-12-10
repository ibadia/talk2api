"use client";

import React, { useCallback, useEffect, useMemo, useState } from "react";
import Link from "next/link";
import {
  AlertCircle,
  CheckCircle2,
  Code2,
  FileCode2,
  GitCompare,
  Loader2,
  LogIn,
  Plus,
  RefreshCw,
  Search,
  Upload,
  X,
} from "lucide-react";
import {
  ApiError,
  createIntegration,
  importSpec,
  listIntegrationOperations,
  listIntegrations,
} from "@/lib/api";
import { useAuth } from "@/lib/auth";
import type {
  ApiIntegration,
  ImportedOperation,
  IntegrationAuthMode,
  OperationDiffItem,
  SpecImportResponseData,
  SpecSourceType,
} from "@/lib/types";
import { StatusBadge } from "@/components/StatusBadge";

function DiffListSection({
  title,
  items,
  tone,
}: {
  title: string;
  items: OperationDiffItem[];
  tone: "emerald" | "amber" | "rose" | "slate";
}) {
  const toneStyles = {
    emerald: "border-emerald-500/30 bg-emerald-500/5 text-emerald-300",
    amber: "border-amber-500/30 bg-amber-500/5 text-amber-300",
    rose: "border-rose-500/30 bg-rose-500/5 text-rose-300",
    slate: "border-slate-700 bg-slate-900/60 text-slate-300",
  };

  return (
    <div className={`rounded-xl border p-3.5 space-y-2 ${toneStyles[tone]}`}>
      <div className="flex items-center justify-between text-xs font-semibold">
        <span>{title}</span>
        <span className="font-mono">{items.length}</span>
      </div>
      {items.length === 0 ? (
        <p className="text-[11px] text-slate-500">None</p>
      ) : (
        <ul className="space-y-1.5 max-h-44 overflow-y-auto pr-1">
          {items.map((item, idx) => (
            <li
              key={`${item.operation_key}-${idx}`}
              className="rounded-lg border border-slate-800 bg-slate-950/80 p-2 text-[11px]"
            >
              <div className="flex items-center justify-between gap-2">
                <span className="font-mono text-slate-100 break-all">
                  {item.operation_key}
                </span>
                {item.is_breaking && (
                  <span className="rounded bg-rose-500/20 border border-rose-500/40 px-1.5 py-0.5 text-[9px] font-mono uppercase text-rose-300 shrink-0">
                    breaking
                  </span>
                )}
              </div>
              {item.reasons && item.reasons.length > 0 && (
                <ul className="mt-1 list-disc list-inside text-[10px] text-slate-400">
                  {item.reasons.map((reason, rIdx) => (
                    <li key={rIdx}>{reason}</li>
                  ))}
                </ul>
              )}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

export default function SpecsImporterPage() {
  const { session, hydrated } = useAuth();

  // Integrations list & selection
  const [integrations, setIntegrations] = useState<ApiIntegration[]>([]);
  const [selectedIntegrationId, setSelectedIntegrationId] = useState<
    number | null
  >(null);
  const [operations, setOperations] = useState<ImportedOperation[]>([]);
  const [opSearch, setOpSearch] = useState("");
  const [inspectedOp, setInspectedOp] = useState<ImportedOperation | null>(null);

  // Create Integration drawer
  const [showCreateForm, setShowCreateForm] = useState(false);
  const [newWorkspaceId, setNewWorkspaceId] = useState("1");
  const [newDisplayName, setNewDisplayName] = useState("");
  const [newUpstreamOrigin, setNewUpstreamOrigin] = useState("");
  const [newAuthMode, setNewAuthMode] =
    useState<IntegrationAuthMode>("user_bearer");
  const [creatingIntegration, setCreatingIntegration] = useState(false);

  // Spec import form
  const [sourceType, setSourceType] = useState<SpecSourceType>("json");
  const [specContent, setSpecContent] = useState("");
  const [specFile, setSpecFile] = useState<File | null>(null);
  const [sourceUrl, setSourceUrl] = useState("");
  const [sourceBaseUrl, setSourceBaseUrl] = useState("");
  const [activate, setActivate] = useState(true);
  const [convertSwagger2, setConvertSwagger2] = useState(true);

  // Import result
  const [importResult, setImportResult] =
    useState<SpecImportResponseData | null>(null);
  const [importMessage, setImportMessage] = useState<string | null>(null);

  // Loading & errors
  const [loadingList, setLoadingList] = useState(false);
  const [loadingOps, setLoadingOps] = useState(false);
  const [importing, setImporting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const loadIntegrationsList = useCallback(async () => {
    if (!session) return;
    setLoadingList(true);
    setError(null);
    try {
      const list = await listIntegrations();
      setIntegrations(list);
      if (list.length > 0) {
        setSelectedIntegrationId((prev) =>
          prev && list.some((i) => i.id === prev) ? prev : list[0].id
        );
        setNewWorkspaceId(String(list[0].workspace_id));
      }
    } catch (err) {
      setError(
        err instanceof ApiError ? err.message : "Failed to load integrations."
      );
    } finally {
      setLoadingList(false);
    }
  }, [session]);

  const loadOperations = useCallback(async (integrationId: number) => {
    setLoadingOps(true);
    try {
      const ops = await listIntegrationOperations(integrationId, 200);
      setOperations(ops);
    } catch (err) {
      setError(
        err instanceof ApiError
          ? err.message
          : "Failed to load imported operations."
      );
    } finally {
      setLoadingOps(false);
    }
  }, []);

  useEffect(() => {
    if (hydrated && session) {
      void loadIntegrationsList();
    }
  }, [hydrated, session, loadIntegrationsList]);

  useEffect(() => {
    if (selectedIntegrationId && session) {
      void loadOperations(selectedIntegrationId);
    } else {
      setOperations([]);
    }
  }, [selectedIntegrationId, session, loadOperations]);

  const selectedIntegration = useMemo(
    () => integrations.find((i) => i.id === selectedIntegrationId) || null,
    [integrations, selectedIntegrationId]
  );

  const filteredOperations = useMemo(() => {
    const q = opSearch.trim().toLowerCase();
    if (!q) return operations;
    return operations.filter(
      (op) =>
        op.operation_key.toLowerCase().includes(q) ||
        op.public_name.toLowerCase().includes(q) ||
        op.summary.toLowerCase().includes(q)
    );
  }, [operations, opSearch]);

  const handleCreateIntegration = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    setCreatingIntegration(true);
    try {
      const created = await createIntegration({
        workspace_id: Number(newWorkspaceId) || 1,
        display_name: newDisplayName.trim(),
        upstream_origin: newUpstreamOrigin.trim(),
        auth_mode: newAuthMode,
      });
      setIntegrations((prev) => [created, ...prev]);
      setSelectedIntegrationId(created.id);
      setShowCreateForm(false);
      setNewDisplayName("");
      setNewUpstreamOrigin("");
    } catch (err) {
      setError(
        err instanceof ApiError
          ? err.message
          : "Failed to create API integration."
      );
    } finally {
      setCreatingIntegration(false);
    }
  };

  const handleImportSpec = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!selectedIntegrationId) {
      setError("Select or register an API integration first.");
      return;
    }
    setError(null);
    setImportMessage(null);
    setImporting(true);
    try {
      const res = await importSpec(selectedIntegrationId, {
        source_type: sourceType,
        content: sourceType === "url" ? undefined : specContent,
        spec_file: sourceType === "url" ? null : specFile,
        source_url: sourceType === "url" ? sourceUrl.trim() : undefined,
        source_base_url: sourceBaseUrl.trim() || undefined,
        activate,
        convert_swagger2: convertSwagger2,
      });
      setImportResult(res.data);
      setImportMessage(res.message);
      await loadIntegrationsList();
      await loadOperations(selectedIntegrationId);
    } catch (err) {
      setError(
        err instanceof ApiError ? err.message : "Failed to import OpenAPI spec."
      );
    } finally {
      setImporting(false);
    }
  };

  if (hydrated && !session) {
    return (
      <div className="flex-1 flex items-center justify-center p-6">
        <div className="max-w-md w-full rounded-2xl border border-slate-800 bg-slate-900/70 p-8 text-center space-y-4">
          <h1 className="text-lg font-semibold text-slate-100">
            Sign in to import OpenAPI Specifications
          </h1>
          <p className="text-xs text-slate-400">
            Import JSON, YAML, Swagger HTML, or remote OpenAPI URLs, inspect
            breaking diffs, and compare argument schemas against private HTTP
            mappings.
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
            <FileCode2 className="h-5 w-5" />
          </div>
          <div>
            <h1 className="text-xl font-semibold text-slate-100">
              OpenAPI Spec Importer, Diff Preview &amp; Operations Inspector
            </h1>
            <p className="text-xs text-slate-400">
              Register upstream integrations, import OpenAPI 3.0/3.1 or Swagger
              2.0 specs, review breaking diffs, and inspect model schemas vs.
              private HTTP mappings.
            </p>
          </div>
        </div>

        <button
          type="button"
          onClick={() => setShowCreateForm((v) => !v)}
          className="inline-flex items-center gap-1.5 rounded-lg border border-cyan-500/40 bg-cyan-500/10 px-3 py-2 text-xs font-semibold text-cyan-300 hover:bg-cyan-500/20 transition-colors"
        >
          <Plus className="h-3.5 w-3.5" />
          <span>New Integration</span>
        </button>
      </div>

      {/* Create Integration Drawer */}
      {showCreateForm && (
        <form
          onSubmit={handleCreateIntegration}
          className="rounded-xl border border-cyan-500/30 bg-slate-900/80 p-4 space-y-3"
        >
          <div className="text-xs font-semibold text-cyan-300">
            Register API Integration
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
                Display Name
              </label>
              <input
                type="text"
                required
                value={newDisplayName}
                onChange={(e) => setNewDisplayName(e.target.value)}
                placeholder="e.g. Acme Analytics API"
                className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-xs text-slate-100"
              />
            </div>
            <div>
              <label className="block text-[11px] text-slate-400 mb-1">
                Upstream Origin
              </label>
              <input
                type="url"
                required
                value={newUpstreamOrigin}
                onChange={(e) => setNewUpstreamOrigin(e.target.value)}
                placeholder="https://api.example.com"
                className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-xs font-mono text-slate-100"
              />
            </div>
            <div>
              <label className="block text-[11px] text-slate-400 mb-1">
                Auth Mode
              </label>
              <select
                value={newAuthMode}
                onChange={(e) =>
                  setNewAuthMode(e.target.value as IntegrationAuthMode)
                }
                className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-xs font-mono text-slate-100"
              >
                <option value="user_bearer">user_bearer</option>
                <option value="none">none</option>
              </select>
            </div>
          </div>
          <div className="flex justify-end gap-2">
            <button
              type="button"
              onClick={() => setShowCreateForm(false)}
              className="rounded-lg border border-slate-700 px-3 py-1.5 text-xs text-slate-300 hover:bg-slate-800"
            >
              Cancel
            </button>
            <button
              type="submit"
              disabled={creatingIntegration}
              className="inline-flex items-center gap-1.5 rounded-lg bg-cyan-500 px-4 py-1.5 text-xs font-semibold text-slate-950 hover:bg-cyan-400 disabled:opacity-50"
            >
              {creatingIntegration && (
                <Loader2 className="h-3.5 w-3.5 animate-spin" />
              )}
              <span>Create Integration</span>
            </button>
          </div>
        </form>
      )}

      {error && (
        <div className="flex items-start gap-2 rounded-xl border border-rose-500/40 bg-rose-500/10 p-3.5 text-xs text-rose-200">
          <AlertCircle className="h-4 w-4 shrink-0 text-rose-400 mt-0.5" />
          <span className="break-words">{error}</span>
        </div>
      )}

      {/* Integration Selection + Spec Import Form */}
      <div className="grid grid-cols-1 lg:grid-cols-3 gap-5">
        {/* Left: Integration Selector & Metadata */}
        <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-4 space-y-4">
          <div className="flex items-center justify-between">
            <label className="text-[11px] font-mono uppercase text-slate-400">
              API Integration
            </label>
            <button
              type="button"
              onClick={() => void loadIntegrationsList()}
              disabled={loadingList}
              className="text-[11px] text-slate-400 hover:text-cyan-300 inline-flex items-center gap-1"
            >
              <RefreshCw
                className={`h-3 w-3 ${loadingList ? "animate-spin" : ""}`}
              />
              Refresh
            </button>
          </div>

          <select
            value={selectedIntegrationId ?? ""}
            onChange={(e) => {
              setSelectedIntegrationId(Number(e.target.value) || null);
              setImportResult(null);
              setImportMessage(null);
            }}
            className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-xs text-slate-100 focus:border-cyan-500 focus:outline-none"
          >
            {integrations.length === 0 ? (
              <option value="">No integrations registered</option>
            ) : (
              integrations.map((integ) => (
                <option key={integ.id} value={integ.id}>
                  #{integ.id} — {integ.display_name}
                </option>
              ))
            )}
          </select>

          {selectedIntegration && (
            <div className="rounded-lg border border-slate-800 bg-slate-950/70 p-3 text-xs space-y-2 font-mono">
              <div>
                <span className="text-[10px] uppercase text-slate-500 block">
                  Upstream Origin
                </span>
                <span className="text-cyan-300 break-all">
                  {selectedIntegration.upstream_origin}
                </span>
              </div>
              <div className="flex items-center justify-between">
                <span className="text-slate-500 text-[11px]">Workspace</span>
                <span className="text-slate-200">
                  #{selectedIntegration.workspace_id}
                </span>
              </div>
              <div className="flex items-center justify-between">
                <span className="text-slate-500 text-[11px]">Auth Mode</span>
                <span className="text-slate-200">
                  {selectedIntegration.auth_mode}
                </span>
              </div>
              <div className="flex items-center justify-between">
                <span className="text-slate-500 text-[11px]">
                  Active Spec Revision
                </span>
                <span className="text-emerald-300">
                  {selectedIntegration.active_spec_revision_id
                    ? `#${selectedIntegration.active_spec_revision_id}`
                    : "none"}
                </span>
              </div>
            </div>
          )}
        </div>

        {/* Right 2 cols: Import Spec Form */}
        <form
          onSubmit={handleImportSpec}
          className="lg:col-span-2 rounded-xl border border-slate-800 bg-slate-900/60 p-4 space-y-4"
        >
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h2 className="text-sm font-semibold text-slate-100">
              Import Specification Revision
            </h2>
            <div className="inline-flex rounded-lg border border-slate-700 bg-slate-950 p-0.5 text-[11px] font-mono">
              {(["json", "yaml", "swagger_html", "url"] as SpecSourceType[]).map(
                (st) => (
                  <button
                    key={st}
                    type="button"
                    onClick={() => setSourceType(st)}
                    className={`rounded-md px-2.5 py-1 transition-colors ${
                      sourceType === st
                        ? "bg-cyan-500 text-slate-950 font-semibold"
                        : "text-slate-400 hover:text-slate-200"
                    }`}
                  >
                    {st}
                  </button>
                )
              )}
            </div>
          </div>

          {sourceType === "url" ? (
            <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
              <div className="space-y-1">
                <label className="block text-[11px] text-slate-300">
                  Remote Spec / Swagger UI URL *
                </label>
                <input
                  type="url"
                  required
                  value={sourceUrl}
                  onChange={(e) => setSourceUrl(e.target.value)}
                  placeholder="https://api.example.com/openapi.json"
                  className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-xs font-mono text-slate-100 focus:border-cyan-500 focus:outline-none"
                />
              </div>
              <div className="space-y-1">
                <label className="block text-[11px] text-slate-300">
                  Source Base URL (optional)
                </label>
                <input
                  type="url"
                  value={sourceBaseUrl}
                  onChange={(e) => setSourceBaseUrl(e.target.value)}
                  placeholder="https://api.example.com"
                  className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-xs font-mono text-slate-100 focus:border-cyan-500 focus:outline-none"
                />
              </div>
            </div>
          ) : (
            <div className="space-y-3">
              <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                <div className="space-y-1">
                  <label className="block text-[11px] text-slate-300">
                    Upload Spec File (optional)
                  </label>
                  <input
                    type="file"
                    accept=".json,.yaml,.yml,.html,.htm,.txt"
                    onChange={(e) => setSpecFile(e.target.files?.[0] || null)}
                    className="w-full rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs text-slate-300 file:mr-3 file:rounded file:border-0 file:bg-slate-800 file:px-2.5 file:py-1 file:text-xs file:text-cyan-300 hover:file:bg-slate-700"
                  />
                </div>
                <div className="space-y-1">
                  <label className="block text-[11px] text-slate-300">
                    Source Base URL (optional, for relative Swagger HTML links)
                  </label>
                  <input
                    type="url"
                    value={sourceBaseUrl}
                    onChange={(e) => setSourceBaseUrl(e.target.value)}
                    placeholder="https://api.example.com/docs"
                    className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-xs font-mono text-slate-100 focus:border-cyan-500 focus:outline-none"
                  />
                </div>
              </div>

              <div className="space-y-1">
                <label className="block text-[11px] text-slate-300">
                  Or Paste Raw{" "}
                  <span className="font-mono uppercase">{sourceType}</span>{" "}
                  Content
                </label>
                <textarea
                  rows={5}
                  value={specContent}
                  onChange={(e) => setSpecContent(e.target.value)}
                  placeholder={
                    sourceType === "json"
                      ? '{"openapi": "3.1.0", "info": {"title": "API", "version": "1.0.0"}, "paths": {...}}'
                      : sourceType === "yaml"
                        ? "openapi: 3.1.0\ninfo:\n  title: API\n  version: 1.0.0\npaths: {}"
                        : "<html>... SwaggerUIBundle({ url: '/openapi.json' }) ...</html>"
                  }
                  className="w-full rounded-lg border border-slate-700 bg-slate-950 p-3 text-xs font-mono text-slate-100 focus:border-cyan-500 focus:outline-none"
                />
              </div>
            </div>
          )}

          <div className="flex flex-wrap items-center justify-between gap-3 pt-1">
            <div className="flex flex-wrap items-center gap-4 text-xs text-slate-300">
              <label className="inline-flex items-center gap-2 cursor-pointer">
                <input
                  type="checkbox"
                  checked={activate}
                  onChange={(e) => setActivate(e.target.checked)}
                  className="h-3.5 w-3.5 rounded border-slate-600 bg-slate-950 text-cyan-500"
                />
                <span>Activate revision immediately</span>
              </label>
              <label className="inline-flex items-center gap-2 cursor-pointer">
                <input
                  type="checkbox"
                  checked={convertSwagger2}
                  onChange={(e) => setConvertSwagger2(e.target.checked)}
                  className="h-3.5 w-3.5 rounded border-slate-600 bg-slate-950 text-cyan-500"
                />
                <span className="font-mono text-[11px]">
                  convert_swagger2
                </span>
              </label>
            </div>

            <button
              type="submit"
              disabled={!selectedIntegrationId || importing}
              className="inline-flex items-center gap-2 rounded-lg bg-cyan-500 px-4 py-2 text-xs font-semibold text-slate-950 hover:bg-cyan-400 disabled:opacity-50 transition-colors"
            >
              {importing ? (
                <Loader2 className="h-3.5 w-3.5 animate-spin" />
              ) : (
                <Upload className="h-3.5 w-3.5" />
              )}
              <span>Import &amp; Preview Diff</span>
            </button>
          </div>
        </form>
      </div>

      {/* Returned Spec Revision Summary & Diff Preview */}
      {importResult && (
        <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-5 space-y-4">
          <div className="flex flex-wrap items-center justify-between gap-3 border-b border-slate-800 pb-3">
            <div className="flex items-center gap-2.5">
              <GitCompare className="h-4 w-4 text-cyan-400" />
              <h2 className="text-sm font-semibold text-slate-100">
                Spec Revision #{importResult.spec_revision.id} — Diff Preview
              </h2>
              <span
                className={`rounded-md border px-2 py-0.5 text-[10px] font-mono uppercase ${
                  importResult.created
                    ? "border-emerald-500/35 bg-emerald-500/15 text-emerald-300"
                    : "border-sky-500/35 bg-sky-500/15 text-sky-300"
                }`}
              >
                {importResult.created ? "new revision" : "deduplicated sha256"}
              </span>
            </div>

            <div className="flex flex-wrap items-center gap-3 text-[11px] font-mono text-slate-400">
              <span>
                OpenAPI:{" "}
                <strong className="text-slate-200">
                  {importResult.spec_revision.openapi_version}
                </strong>
              </span>
              <span>
                SHA-256:{" "}
                <strong className="text-slate-200">
                  {importResult.spec_revision.sha256_digest.slice(0, 14)}…
                </strong>
              </span>
            </div>
          </div>

          {importMessage && (
            <div className="flex items-center gap-2 text-xs text-emerald-300">
              <CheckCircle2 className="h-4 w-4" />
              <span>{importMessage}</span>
            </div>
          )}

          {importResult.diff.breaking_keys.length > 0 && (
            <div className="rounded-lg border border-rose-500/40 bg-rose-500/10 p-3 text-xs">
              <div className="font-semibold text-rose-300 mb-1">
                Breaking Operations ({importResult.diff.breaking_keys.length})
              </div>
              <div className="flex flex-wrap gap-1.5">
                {importResult.diff.breaking_keys.map((bk) => (
                  <span
                    key={bk}
                    className="rounded bg-rose-950/80 border border-rose-500/40 px-2 py-0.5 font-mono text-[11px] text-rose-200"
                  >
                    {bk}
                  </span>
                ))}
              </div>
            </div>
          )}

          <div className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-4 gap-3">
            <DiffListSection
              title="Added"
              items={importResult.diff.added}
              tone="emerald"
            />
            <DiffListSection
              title="Changed"
              items={importResult.diff.changed}
              tone="amber"
            />
            <DiffListSection
              title="Removed"
              items={importResult.diff.removed}
              tone="rose"
            />
            <DiffListSection
              title="Unsupported"
              items={importResult.diff.unsupported}
              tone="slate"
            />
          </div>
        </div>
      )}

      {/* Operations Explorer */}
      <div className="rounded-xl border border-slate-800 bg-slate-900/60 overflow-hidden">
        <div className="flex flex-wrap items-center justify-between gap-3 border-b border-slate-800 px-4 py-3 bg-slate-900/80">
          <div className="flex items-center gap-2.5">
            <h2 className="text-sm font-semibold text-slate-100">
              Active Spec Operations
            </h2>
            <span className="rounded-full bg-slate-800 px-2 py-0.5 text-[11px] font-mono text-slate-300">
              {operations.length} total
            </span>
          </div>

          <div className="relative">
            <Search className="h-3.5 w-3.5 text-slate-500 absolute left-2.5 top-1/2 -translate-y-1/2" />
            <input
              type="text"
              value={opSearch}
              onChange={(e) => setOpSearch(e.target.value)}
              placeholder="Search operations…"
              className="rounded-lg border border-slate-700 bg-slate-950 pl-8 pr-3 py-1.5 text-xs text-slate-100 placeholder:text-slate-500 focus:border-cyan-500 focus:outline-none w-60"
            />
          </div>
        </div>

        <div className="overflow-x-auto">
          <table className="w-full text-left border-collapse text-xs">
            <thead>
              <tr className="border-b border-slate-800 bg-slate-950/70 text-[11px] font-mono uppercase text-slate-400">
                <th className="px-4 py-2.5">Method &amp; Key</th>
                <th className="px-4 py-2.5">Public Tool Name</th>
                <th className="px-4 py-2.5">Summary</th>
                <th className="px-4 py-2.5">Support</th>
                <th className="px-4 py-2.5 text-right">Inspector</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-800/70">
              {loadingOps ? (
                <tr>
                  <td colSpan={5} className="px-4 py-8 text-center text-slate-400">
                    Loading operations…
                  </td>
                </tr>
              ) : filteredOperations.length === 0 ? (
                <tr>
                  <td colSpan={5} className="px-4 py-8 text-center text-slate-500">
                    No active operations for this integration yet.
                  </td>
                </tr>
              ) : (
                filteredOperations.map((op) => (
                  <tr
                    key={op.id}
                    className="hover:bg-slate-900/70 transition-colors"
                  >
                    <td className="px-4 py-3">
                      <div className="flex items-center gap-2">
                        <StatusBadge
                          value={op.private_http_mapping?.method || "GET"}
                        />
                        <span className="font-mono text-slate-100">
                          {op.operation_key}
                        </span>
                      </div>
                    </td>
                    <td className="px-4 py-3 font-mono text-cyan-300">
                      {op.public_name}
                    </td>
                    <td className="px-4 py-3 text-slate-400 max-w-xs truncate">
                      {op.summary || op.description || "—"}
                    </td>
                    <td className="px-4 py-3">
                      <StatusBadge
                        value={op.support_status}
                        title={op.support_reason || undefined}
                      />
                    </td>
                    <td className="px-4 py-3 text-right">
                      <button
                        type="button"
                        onClick={() => setInspectedOp(op)}
                        className="inline-flex items-center gap-1.5 rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-[11px] font-medium text-slate-200 hover:border-cyan-500/50 hover:text-cyan-300 transition-colors"
                      >
                        <Code2 className="h-3.5 w-3.5" />
                        <span>Side-by-Side</span>
                      </button>
                    </td>
                  </tr>
                ))
              )}
            </tbody>
          </table>
        </div>
      </div>

      {/* Side-by-Side Modal: Model-facing Argument Schema vs Private Outbound HTTP Mapping */}
      {inspectedOp && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/80 backdrop-blur-sm p-4"
          onClick={() => setInspectedOp(null)}
        >
          <div
            className="w-full max-w-5xl max-h-[88vh] flex flex-col rounded-2xl border border-slate-700 bg-slate-900 shadow-2xl overflow-hidden"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="flex items-center justify-between gap-4 border-b border-slate-800 px-5 py-3.5 bg-slate-950/70">
              <div className="min-w-0">
                <div className="flex items-center gap-2">
                  <StatusBadge
                    value={inspectedOp.private_http_mapping?.method || "GET"}
                  />
                  <h3 className="text-sm font-mono font-semibold text-slate-100 truncate">
                    {inspectedOp.operation_key}
                  </h3>
                  <StatusBadge value={inspectedOp.support_status} />
                </div>
                <p className="text-xs text-slate-400 mt-1">
                  Public tool name:{" "}
                  <code className="text-cyan-300">{inspectedOp.public_name}</code>
                  {inspectedOp.summary ? ` · ${inspectedOp.summary}` : ""}
                </p>
              </div>
              <button
                type="button"
                onClick={() => setInspectedOp(null)}
                className="rounded-lg p-1.5 text-slate-400 hover:bg-slate-800 hover:text-white"
              >
                <X className="h-5 w-5" />
              </button>
            </div>

            {inspectedOp.support_reason && (
              <div className="border-b border-rose-500/30 bg-rose-500/10 px-5 py-2 text-xs text-rose-200">
                <strong>Unsupported reason:</strong> {inspectedOp.support_reason}
              </div>
            )}

            <div className="flex-1 overflow-y-auto grid grid-cols-1 lg:grid-cols-2 divide-y lg:divide-y-0 lg:divide-x divide-slate-800">
              {/* Left Pane: Model-facing Argument Schema */}
              <div className="p-4 flex flex-col space-y-2">
                <div className="flex items-center justify-between">
                  <span className="text-xs font-semibold text-cyan-300">
                    Model-Facing Argument Schema (JSON)
                  </span>
                  <span className="text-[10px] font-mono text-slate-500">
                    exposed to LLM
                  </span>
                </div>
                <pre className="flex-1 rounded-xl border border-slate-800 bg-slate-950 p-3.5 text-[11px] font-mono text-slate-200 overflow-auto leading-relaxed">
                  {JSON.stringify(inspectedOp.argument_schema, null, 2)}
                </pre>
              </div>

              {/* Right Pane: Private Outbound HTTP Mapping */}
              <div className="p-4 flex flex-col space-y-2">
                <div className="flex items-center justify-between">
                  <span className="text-xs font-semibold text-amber-300">
                    Private Outbound HTTP Method &amp; Path Mapping
                  </span>
                  <span className="text-[10px] font-mono text-slate-500">
                    server-only execution
                  </span>
                </div>
                <div className="rounded-lg border border-slate-800 bg-slate-950/90 px-3 py-2 text-xs font-mono flex items-center gap-2">
                  <StatusBadge
                    value={inspectedOp.private_http_mapping?.method || "GET"}
                  />
                  <span className="text-amber-200 break-all">
                    {selectedIntegration?.upstream_origin || ""}
                    {inspectedOp.private_http_mapping?.path_template || ""}
                  </span>
                </div>
                <pre className="flex-1 rounded-xl border border-slate-800 bg-slate-950 p-3.5 text-[11px] font-mono text-slate-200 overflow-auto leading-relaxed">
                  {JSON.stringify(inspectedOp.private_http_mapping, null, 2)}
                </pre>
              </div>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
