"use client";

import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import Link from "next/link";
import {
  AlertCircle,
  Bot,
  Eye,
  EyeOff,
  KeyRound,
  Loader2,
  LogIn,
  MessageSquarePlus,
  Play,
  Radio,
  RefreshCw,
  Send,
  Sparkles,
  User,
  Wrench,
  X,
} from "lucide-react";
import {
  ApiError,
  checkWorkflowRunStatus,
  createConversation,
  getAssistantWorkflows,
  getConversation,
  listAssistants,
  listConversations,
  sendConversationTurnJson,
  streamConversationTurn,
  type TurnSubmissionPayload,
} from "@/lib/api";
import { useAuth } from "@/lib/auth";
import type {
  Assistant,
  Conversation,
  ConversationStateResponse,
  InspectorEventEntry,
  StructuredEvent,
} from "@/lib/types";
import { EventInspector } from "@/components/EventInspector";
import { StatusBadge } from "@/components/StatusBadge";
import { WorkflowInteractiveCard } from "@/components/WorkflowCards";

function makeClientTurnId(): string {
  if (typeof crypto !== "undefined" && typeof crypto.randomUUID === "function") {
    return crypto.randomUUID();
  }
  return `turn-${Date.now()}-${Math.random().toString(36).slice(2, 10)}`;
}

function nowTimeLabel(): string {
  return new Date().toLocaleTimeString([], {
    hour12: false,
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
  });
}

function formatUserTurnSummary(userInput: Record<string, unknown>): {
  badge?: string;
  text: string;
} {
  const message = typeof userInput.message === "string" ? userInput.message.trim() : "";
  const workflowKey =
    typeof userInput.workflow_key === "string" ? userInput.workflow_key.trim() : "";
  const confAction =
    typeof userInput.confirmation_action === "string"
      ? userInput.confirmation_action.trim()
      : "";
  const selection =
    userInput.selection && typeof userInput.selection === "object"
      ? (userInput.selection as Record<string, unknown>)
      : null;

  if (confAction) {
    return {
      badge: `confirmation: ${confAction}`,
      text: message || `Submitted confirmation decision: ${confAction}`,
    };
  }
  if (selection && Object.keys(selection).length > 0) {
    return {
      badge: "workflow selection",
      text: JSON.stringify(selection),
    };
  }
  if (workflowKey && !message) {
    return {
      badge: `workflow: ${workflowKey}`,
      text: `Started workflow ${workflowKey}`,
    };
  }
  return {
    badge: workflowKey ? `workflow: ${workflowKey}` : undefined,
    text: message || "(empty input)",
  };
}

export default function ChatWorkbenchPage() {
  const { session, hydrated } = useAuth();

  // Left sidebar data
  const [assistants, setAssistants] = useState<Assistant[]>([]);
  const [selectedAssistantId, setSelectedAssistantId] = useState<number | null>(
    null
  );
  const [conversations, setConversations] = useState<Conversation[]>([]);
  const [selectedConversationId, setSelectedConversationId] = useState<
    number | null
  >(null);
  const [selectedWorkflowKey, setSelectedWorkflowKey] = useState<string>("");

  // Memory-only upstream bearer token (NEVER persisted to storage)
  const [upstreamToken, setUpstreamToken] = useState("");
  const [showToken, setShowToken] = useState(false);

  // Memory-only LLM provider overrides (NEVER persisted to storage)
  const [providerModel, setProviderModel] = useState("");
  const [providerApiKey, setProviderApiKey] = useState("");
  const [showProviderKey, setShowProviderKey] = useState(false);
  const [providerBaseUrl, setProviderBaseUrl] = useState("");

  // Transport mode
  const [useStreaming, setUseStreaming] = useState(true);

  // Active conversation state
  const [convState, setConvState] = useState<ConversationStateResponse | null>(
    null
  );
  const [loadingBootstrap, setLoadingBootstrap] = useState(false);
  const [loadingConv, setLoadingConv] = useState(false);
  const [creatingConv, setCreatingConv] = useState(false);

  // Turn execution & streaming state
  const [draftMessage, setDraftMessage] = useState("");
  const [busyTurn, setBusyTurn] = useState(false);
  const [streamingText, setStreamingText] = useState("");
  const [streamingToolCalls, setStreamingToolCalls] = useState<string[]>([]);
  const [statusCheckInfo, setStatusCheckInfo] = useState<{
    throttled?: boolean;
    retryAfterSeconds?: number | null;
    message?: string;
  } | null>(null);

  // Errors & inspector
  const [errorBanner, setErrorBanner] = useState<string | null>(null);
  const [inspectorOpen, setInspectorOpen] = useState(true);
  const [inspectorEvents, setInspectorEvents] = useState<InspectorEventEntry[]>(
    []
  );

  const chatEndRef = useRef<HTMLDivElement | null>(null);

  const pushInspectorEvent = useCallback(
    (
      eventType: string,
      payload: Record<string, unknown>,
      source: InspectorEventEntry["source"],
      clientTurnId?: string
    ) => {
      setInspectorEvents((prev) => [
        {
          id: `${Date.now()}-${Math.random().toString(36).slice(2, 8)}`,
          timestamp: nowTimeLabel(),
          eventType,
          clientTurnId,
          source,
          payload,
        },
        ...prev.slice(0, 149),
      ]);
    },
    []
  );

  const selectedAssistant = useMemo(
    () => assistants.find((a) => a.id === selectedAssistantId) || null,
    [assistants, selectedAssistantId]
  );

  const availableWorkflows = useMemo(
    () => getAssistantWorkflows(selectedAssistant),
    [selectedAssistant]
  );

  const loadConversationDetail = useCallback(
    async (convId: number, recordReloadEvent = false) => {
      setLoadingConv(true);
      setErrorBanner(null);
      try {
        const state = await getConversation(convId);
        setConvState(state);
        setStatusCheckInfo(null);
        if (recordReloadEvent) {
          pushInspectorEvent(
            "conversation.reloaded",
            {
              conversation_id: convId,
              turn_count: state.turns.length,
              active_workflow_status: state.active_workflow_run?.status || null,
            },
            "reload"
          );
        }
      } catch (err) {
        setErrorBanner(
          err instanceof ApiError
            ? err.message
            : "Failed to load conversation state."
        );
      } finally {
        setLoadingConv(false);
      }
    },
    [pushInspectorEvent]
  );

  const bootstrapData = useCallback(async () => {
    if (!session) return;
    setLoadingBootstrap(true);
    setErrorBanner(null);
    try {
      const [assistantList, convList] = await Promise.all([
        listAssistants(),
        listConversations(),
      ]);
      setAssistants(assistantList);
      setConversations(convList);

      if (assistantList.length > 0) {
        setSelectedAssistantId((prev) =>
          prev && assistantList.some((a) => a.id === prev)
            ? prev
            : assistantList[0].id
        );
      }
      if (convList.length > 0) {
        setSelectedConversationId((prev) => {
          const nextId =
            prev && convList.some((c) => c.id === prev) ? prev : convList[0].id;
          return nextId;
        });
      }
    } catch (err) {
      setErrorBanner(
        err instanceof ApiError
          ? err.message
          : "Failed to load assistants and conversations."
      );
    } finally {
      setLoadingBootstrap(false);
    }
  }, [session]);

  useEffect(() => {
    if (hydrated && session) {
      void bootstrapData();
    }
  }, [hydrated, session, bootstrapData]);

  useEffect(() => {
    if (selectedConversationId && session) {
      void loadConversationDetail(selectedConversationId);
    } else {
      setConvState(null);
    }
  }, [selectedConversationId, session, loadConversationDetail]);

  useEffect(() => {
    chatEndRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [convState?.turns.length, streamingText, convState?.active_workflow_run?.status]);

  const refreshConversationList = useCallback(async () => {
    try {
      const convList = await listConversations();
      setConversations(convList);
    } catch {
      // ignore non-critical sidebar refresh errors
    }
  }, []);

  const handleNewConversation = async () => {
    if (!selectedAssistant) {
      setErrorBanner("Select an assistant first to create a conversation.");
      return;
    }
    setCreatingConv(true);
    setErrorBanner(null);
    try {
      const title = `${selectedAssistant.name} · ${new Date().toLocaleTimeString([], {
        hour: "2-digit",
        minute: "2-digit",
      })}`;
      const created = await createConversation({
        workspace_id: selectedAssistant.workspace_id,
        assistant_id: selectedAssistant.id,
        title,
      });
      setConversations((prev) => [created, ...prev]);
      setSelectedConversationId(created.id);
    } catch (err) {
      setErrorBanner(
        err instanceof ApiError
          ? err.message
          : "Could not create conversation. Ensure the assistant has a published revision."
      );
    } finally {
      setCreatingConv(false);
    }
  };

  const executeTurn = useCallback(
    async (payloadWithoutId: Omit<TurnSubmissionPayload, "client_turn_id">) => {
      if (!selectedConversationId) {
        setErrorBanner("Create or select a conversation before sending a turn.");
        return;
      }

      const clientTurnId = makeClientTurnId();
      const payload: TurnSubmissionPayload = {
        client_turn_id: clientTurnId,
        ...payloadWithoutId,
      };

      setBusyTurn(true);
      setErrorBanner(null);
      setStreamingText("");
      setStreamingToolCalls([]);
      setStatusCheckInfo(null);

      try {
        if (useStreaming) {
          await streamConversationTurn(selectedConversationId, payload, {
            upstreamToken: upstreamToken || null,
            providerApiKey: providerApiKey || null,
            providerBaseUrl: providerBaseUrl || null,
            model: providerModel.trim() || null,
            onEvent: (eventType: string, data: StructuredEvent) => {
              pushInspectorEvent(eventType, data, "sse", clientTurnId);
              if (
                eventType === "message.delta" &&
                typeof data.content === "string"
              ) {
                setStreamingText((prev) => prev + data.content);
              } else if (
                eventType === "tool.called" &&
                typeof data.tool_name === "string"
              ) {
                setStreamingToolCalls((prev) => [...prev, data.tool_name as string]);
              }
            },
          });
        } else {
          const res = await sendConversationTurnJson(
            selectedConversationId,
            payload,
            {
              upstreamToken: upstreamToken || null,
              providerApiKey: providerApiKey || null,
              providerBaseUrl: providerBaseUrl || null,
              model: providerModel.trim() || null,
            }
          );
          const events = res.data.turn.structured_events || [];
          for (const ev of events) {
            pushInspectorEvent(
              String(ev.type || "message"),
              ev,
              "json",
              clientTurnId
            );
          }
        }

        await loadConversationDetail(selectedConversationId);
        await refreshConversationList();
      } catch (err) {
        const msg =
          err instanceof ApiError ? err.message : "Failed to execute turn.";
        setErrorBanner(msg);
        pushInspectorEvent(
          "error",
          {
            message: msg,
            code: err instanceof ApiError ? err.code : "CLIENT_ERROR",
          },
          useStreaming ? "sse" : "json",
          clientTurnId
        );
      } finally {
        setBusyTurn(false);
        setStreamingText("");
        setStreamingToolCalls([]);
      }
    },
    [
      selectedConversationId,
      useStreaming,
      upstreamToken,
      providerApiKey,
      providerBaseUrl,
      providerModel,
      pushInspectorEvent,
      loadConversationDetail,
      refreshConversationList,
    ]
  );

  const handleSendMessage = async (e: React.FormEvent) => {
    e.preventDefault();
    const trimmed = draftMessage.trim();
    if (!trimmed && !selectedWorkflowKey) return;
    setDraftMessage("");

    const hasActiveRun = Boolean(convState?.active_workflow_run);
    await executeTurn({
      message: trimmed || undefined,
      workflow_key: !hasActiveRun && selectedWorkflowKey ? selectedWorkflowKey : undefined,
    });
  };

  const handleLaunchWorkflow = async () => {
    if (!selectedWorkflowKey) return;
    if (!selectedConversationId) {
      if (!selectedAssistant) {
        setErrorBanner("Select an assistant first.");
        return;
      }
      // Auto-create conversation for smooth testing
      setCreatingConv(true);
      try {
        const created = await createConversation({
          workspace_id: selectedAssistant.workspace_id,
          assistant_id: selectedAssistant.id,
          title: `Workflow: ${selectedWorkflowKey}`,
        });
        setConversations((prev) => [created, ...prev]);
        setSelectedConversationId(created.id);
        setCreatingConv(false);

        // Execute workflow start directly against the new conversation ID
        const clientTurnId = makeClientTurnId();
        setBusyTurn(true);
        setErrorBanner(null);
        const payload: TurnSubmissionPayload = {
          client_turn_id: clientTurnId,
          workflow_key: selectedWorkflowKey,
        };
        if (useStreaming) {
          await streamConversationTurn(created.id, payload, {
            upstreamToken: upstreamToken || null,
            providerApiKey: providerApiKey || null,
            providerBaseUrl: providerBaseUrl || null,
            model: providerModel.trim() || null,
            onEvent: (eventType, data) => {
              pushInspectorEvent(eventType, data, "sse", clientTurnId);
              if (
                eventType === "message.delta" &&
                typeof data.content === "string"
              ) {
                setStreamingText((prev) => prev + data.content);
              }
            },
          });
        } else {
          const res = await sendConversationTurnJson(created.id, payload, {
            upstreamToken: upstreamToken || null,
            providerApiKey: providerApiKey || null,
            providerBaseUrl: providerBaseUrl || null,
            model: providerModel.trim() || null,
          });
          for (const ev of res.data.turn.structured_events || []) {
            pushInspectorEvent(
              String(ev.type || "message"),
              ev,
              "json",
              clientTurnId
            );
          }
        }
        await loadConversationDetail(created.id);
        await refreshConversationList();
      } catch (err) {
        setErrorBanner(
          err instanceof ApiError ? err.message : "Failed to start workflow."
        );
      } finally {
        setCreatingConv(false);
        setBusyTurn(false);
        setStreamingText("");
      }
      return;
    }

    await executeTurn({
      workflow_key: selectedWorkflowKey,
    });
  };

  const handleSubmitSelection = async (selection: Record<string, unknown>) => {
    await executeTurn({ selection });
  };

  const handleSubmitConfirmation = async (action: "confirm" | "cancel") => {
    await executeTurn({ confirmation_action: action });
  };

  const handleRetryReauth = async () => {
    await executeTurn({ message: "retry" });
  };

  const handleCheckStatus = useCallback(
    async (force: boolean) => {
      const run = convState?.active_workflow_run;
      if (!run || !selectedConversationId) return;

      setBusyTurn(true);
      setErrorBanner(null);
      try {
        const res = await checkWorkflowRunStatus(
          run.id,
          { force },
          upstreamToken || null
        );
        const data = res.data;
        setStatusCheckInfo({
          throttled: data.throttled,
          retryAfterSeconds: data.retry_after_seconds,
          message: res.message,
        });
        for (const ev of data.events || []) {
          pushInspectorEvent(String(ev.type || "status_check"), ev, "status_check");
        }
        if ((data.events || []).length === 0) {
          pushInspectorEvent(
            data.throttled ? "status_check.throttled" : "status_check.polled",
            {
              run_id: run.id,
              status: data.workflow_run.status,
              checked: data.checked,
              throttled: data.throttled,
              retry_after_seconds: data.retry_after_seconds,
            },
            "status_check"
          );
        }
        await loadConversationDetail(selectedConversationId);
        await refreshConversationList();
      } catch (err) {
        setErrorBanner(
          err instanceof ApiError ? err.message : "Status check failed."
        );
      } finally {
        setBusyTurn(false);
      }
    },
    [
      convState?.active_workflow_run,
      selectedConversationId,
      upstreamToken,
      pushInspectorEvent,
      loadConversationDetail,
      refreshConversationList,
    ]
  );

  // Unauthenticated state
  if (hydrated && !session) {
    return (
      <div className="flex-1 flex items-center justify-center p-6">
        <div className="max-w-md w-full rounded-2xl border border-slate-800 bg-slate-900/70 p-8 text-center space-y-4">
          <div className="mx-auto flex h-12 w-12 items-center justify-center rounded-xl bg-cyan-500/15 border border-cyan-500/30 text-cyan-400">
            <Bot className="h-6 w-6" />
          </div>
          <h1 className="text-lg font-semibold text-slate-100">
            Sign in to test Chat &amp; Workflows
          </h1>
          <p className="text-xs text-slate-400 leading-relaxed">
            Authenticate with your Chatbotify JWT credentials to select
            assistants, run direct OpenAPI tool calls, and test multi-step
            deterministic workflows.
          </p>
          <div className="flex items-center justify-center gap-3 pt-2">
            <Link
              href="/login"
              className="inline-flex items-center gap-2 rounded-lg bg-cyan-500 px-4 py-2 text-xs font-semibold text-slate-950 hover:bg-cyan-400 transition-colors"
            >
              <LogIn className="h-3.5 w-3.5" />
              <span>Sign In</span>
            </Link>
            <Link
              href="/health"
              className="rounded-lg border border-slate-700 bg-slate-950 px-4 py-2 text-xs font-medium text-slate-300 hover:bg-slate-800 transition-colors"
            >
              Check Backend Health
            </Link>
          </div>
        </div>
      </div>
    );
  }

  const displayedWorkflowRun =
    convState?.active_workflow_run || convState?.latest_workflow_run || null;

  return (
    <div className="flex-1 flex flex-col xl:flex-row min-h-[calc(100vh-3.5rem)] max-w-[1600px] w-full mx-auto">
      {/* LEFT SIDEBAR */}
      <aside className="w-full xl:w-80 shrink-0 border-b xl:border-b-0 xl:border-r border-slate-800 bg-slate-950/60 p-4 flex flex-col gap-4 overflow-y-auto">
        {/* Assistant Selector */}
        <section className="space-y-2">
          <div className="flex items-center justify-between">
            <label className="text-[11px] font-mono uppercase tracking-wider text-slate-400">
              Assistant
            </label>
            <button
              type="button"
              onClick={() => void bootstrapData()}
              disabled={loadingBootstrap}
              className="text-[11px] text-slate-400 hover:text-cyan-300 inline-flex items-center gap-1"
              title="Refresh assistants & conversations"
            >
              <RefreshCw
                className={`h-3 w-3 ${loadingBootstrap ? "animate-spin" : ""}`}
              />
              <span>Refresh</span>
            </button>
          </div>

          <select
            value={selectedAssistantId ?? ""}
            onChange={(e) => {
              const id = Number(e.target.value);
              setSelectedAssistantId(id || null);
              setSelectedWorkflowKey("");
            }}
            className="w-full rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-xs text-slate-100 focus:border-cyan-500 focus:outline-none"
          >
            {assistants.length === 0 ? (
              <option value="">No assistants found</option>
            ) : (
              assistants.map((asst) => (
                <option key={asst.id} value={asst.id}>
                  {asst.name} (ws #{asst.workspace_id})
                </option>
              ))
            )}
          </select>

          {selectedAssistant && (
            <div className="rounded-lg border border-slate-800 bg-slate-900/60 p-2.5 text-[11px] space-y-1.5">
              <div className="flex items-center justify-between gap-2">
                <span className="text-slate-400">Active Revision</span>
                {selectedAssistant.active_revision_version ||
                selectedAssistant.active_revision?.version_number ? (
                  <span className="rounded bg-emerald-500/15 border border-emerald-500/30 px-1.5 py-0.5 font-mono text-[10px] text-emerald-300">
                    v
                    {selectedAssistant.active_revision_version ??
                      selectedAssistant.active_revision?.version_number}
                  </span>
                ) : (
                  <span className="rounded bg-amber-500/15 border border-amber-500/30 px-1.5 py-0.5 font-mono text-[10px] text-amber-300">
                    unpublished
                  </span>
                )}
              </div>
              <div className="flex items-center justify-between gap-2">
                <span className="text-slate-400">Enabled Grants</span>
                <span className="font-mono text-slate-200">
                  {selectedAssistant.grants_count ??
                    selectedAssistant.operation_grants?.length ??
                    "—"}
                </span>
              </div>
              <div className="pt-1 border-t border-slate-800/80">
                <span className="text-slate-400 block mb-1">
                  Published Workflows ({availableWorkflows.length})
                </span>
                {availableWorkflows.length === 0 ? (
                  <span className="text-slate-500">None published</span>
                ) : (
                  <div className="flex flex-wrap gap-1">
                    {availableWorkflows.map((wf) => (
                      <span
                        key={wf.workflow_key}
                        className="rounded bg-indigo-500/15 border border-indigo-500/30 px-1.5 py-0.5 font-mono text-[10px] text-indigo-300"
                      >
                        {wf.workflow_key}
                        {wf.version_number ? ` v${wf.version_number}` : ""}
                      </span>
                    ))}
                  </div>
                )}
              </div>
            </div>
          )}
        </section>

        {/* Workflow Quick-Start Selector */}
        <section className="space-y-2">
          <label className="text-[11px] font-mono uppercase tracking-wider text-slate-400 block">
            Mode / Workflow Quick-Start
          </label>
          <div className="flex gap-1.5">
            <select
              value={selectedWorkflowKey}
              onChange={(e) => setSelectedWorkflowKey(e.target.value)}
              className="flex-1 min-w-0 rounded-lg border border-slate-700 bg-slate-900 px-2.5 py-2 text-xs text-slate-100 focus:border-cyan-500 focus:outline-none"
            >
              <option value="">Direct Chat (LLM + Direct Grants)</option>
              {availableWorkflows.map((wf) => (
                <option key={wf.workflow_key} value={wf.workflow_key}>
                  Workflow: {wf.workflow_key}
                </option>
              ))}
            </select>
            {selectedWorkflowKey && (
              <button
                type="button"
                disabled={busyTurn || creatingConv}
                onClick={() => void handleLaunchWorkflow()}
                title="Start selected workflow now"
                className="inline-flex items-center gap-1 rounded-lg bg-indigo-500 px-2.5 py-2 text-xs font-semibold text-white hover:bg-indigo-400 disabled:opacity-50 shrink-0 transition-colors"
              >
                <Play className="h-3.5 w-3.5" />
                <span>Run</span>
              </button>
            )}
          </div>
        </section>

        {/* In-Memory Upstream Token & Transport Mode */}
        <section className="rounded-xl border border-slate-800 bg-slate-900/50 p-3 space-y-3">
          <div className="space-y-1.5">
            <div className="flex items-center justify-between gap-1">
              <label
                htmlFor="upstream-token"
                className="inline-flex items-center gap-1.5 text-[11px] font-semibold text-slate-200"
              >
                <KeyRound className="h-3.5 w-3.5 text-amber-400" />
                <span>Upstream Bearer Token</span>
              </label>
              {upstreamToken && (
                <button
                  type="button"
                  onClick={() => setUpstreamToken("")}
                  className="text-[10px] text-slate-400 hover:text-rose-300 inline-flex items-center gap-0.5"
                >
                  <X className="h-3 w-3" />
                  Clear
                </button>
              )}
            </div>
            <div className="relative">
              <input
                id="upstream-token"
                type={showToken ? "text" : "password"}
                autoComplete="off"
                value={upstreamToken}
                onChange={(e) => setUpstreamToken(e.target.value)}
                placeholder="Optional upstream API token…"
                className="w-full rounded-lg border border-slate-700 bg-slate-950 pl-2.5 pr-8 py-1.5 text-xs font-mono text-slate-100 placeholder:text-slate-600 focus:border-amber-400 focus:outline-none"
              />
              <button
                type="button"
                onClick={() => setShowToken((v) => !v)}
                className="absolute right-2 top-1/2 -translate-y-1/2 text-slate-500 hover:text-slate-300"
                title={showToken ? "Hide token" : "Show token"}
              >
                {showToken ? (
                  <EyeOff className="h-3.5 w-3.5" />
                ) : (
                  <Eye className="h-3.5 w-3.5" />
                )}
              </button>
            </div>
            <p className="text-[10px] text-slate-500 leading-snug">
              Memory-only, sent as{" "}
              <code className="text-slate-300">X-Upstream-Authorization</code>,
              never stored.
            </p>
          </div>

          <div className="flex items-center justify-between border-t border-slate-800 pt-2.5">
            <div className="flex items-center gap-1.5 text-xs text-slate-300">
              <Radio className="h-3.5 w-3.5 text-cyan-400" />
              <span>Transport</span>
            </div>
            <div className="inline-flex rounded-lg border border-slate-700 bg-slate-950 p-0.5 text-[11px] font-mono">
              <button
                type="button"
                onClick={() => setUseStreaming(true)}
                className={`rounded-md px-2 py-0.5 transition-colors ${
                  useStreaming
                    ? "bg-cyan-500 text-slate-950 font-semibold"
                    : "text-slate-400 hover:text-slate-200"
                }`}
              >
                SSE
              </button>
              <button
                type="button"
                onClick={() => setUseStreaming(false)}
                className={`rounded-md px-2 py-0.5 transition-colors ${
                  !useStreaming
                    ? "bg-cyan-500 text-slate-950 font-semibold"
                    : "text-slate-400 hover:text-slate-200"
                }`}
              >
                JSON
              </button>
            </div>
          </div>
        </section>

        {/* LLM Provider & Model (Memory-Only) */}
        <section className="rounded-xl border border-slate-800 bg-slate-900/50 p-3 space-y-2.5">
          <div className="flex items-center justify-between gap-1">
            <span className="inline-flex items-center gap-1.5 text-[11px] font-semibold text-slate-200">
              <Sparkles className="h-3.5 w-3.5 text-cyan-400" />
              <span>LLM Provider &amp; Model (Memory-Only)</span>
            </span>
            {(providerModel || providerApiKey || providerBaseUrl) && (
              <button
                type="button"
                onClick={() => {
                  setProviderModel("");
                  setProviderApiKey("");
                  setProviderBaseUrl("");
                }}
                className="text-[10px] text-slate-400 hover:text-rose-300 inline-flex items-center gap-0.5"
              >
                <X className="h-3 w-3" />
                Reset
              </button>
            )}
          </div>

          <div className="space-y-1">
            <label
              htmlFor="provider-model-preset"
              className="block text-[10px] font-mono uppercase tracking-wider text-slate-400"
            >
              Model
            </label>
            <select
              id="provider-model-preset"
              value={
                providerModel === "" ||
                providerModel === "openai/gpt-5" ||
                providerModel === "openai/gpt-4o" ||
                providerModel === "openai/gpt-4o-mini"
                  ? providerModel
                  : "__custom__"
              }
              onChange={(e) => {
                const val = e.target.value;
                if (val === "__custom__") return;
                setProviderModel(val);
              }}
              className="w-full rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs font-mono text-slate-100 focus:border-cyan-500 focus:outline-none"
            >
              <option value="">Assistant default</option>
              <option value="openai/gpt-5">openai/gpt-5</option>
              <option value="openai/gpt-4o">openai/gpt-4o</option>
              <option value="openai/gpt-4o-mini">openai/gpt-4o-mini</option>
              <option value="__custom__">Custom model…</option>
            </select>
            <input
              type="text"
              value={providerModel}
              onChange={(e) => setProviderModel(e.target.value)}
              placeholder="Custom model (e.g. anthropic/claude-3.5-sonnet)"
              className="w-full rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs font-mono text-slate-100 placeholder:text-slate-600 focus:border-cyan-500 focus:outline-none"
            />
          </div>

          <div className="space-y-1">
            <div className="flex items-center justify-between gap-1">
              <label
                htmlFor="provider-api-key"
                className="text-[10px] font-mono uppercase tracking-wider text-slate-400"
              >
                OpenRouter / OpenAI API Key
              </label>
              {providerApiKey && (
                <button
                  type="button"
                  onClick={() => setProviderApiKey("")}
                  className="text-[10px] text-slate-400 hover:text-rose-300 inline-flex items-center gap-0.5"
                >
                  <X className="h-3 w-3" />
                  Clear
                </button>
              )}
            </div>
            <div className="relative">
              <input
                id="provider-api-key"
                type={showProviderKey ? "text" : "password"}
                autoComplete="off"
                value={providerApiKey}
                onChange={(e) => setProviderApiKey(e.target.value)}
                placeholder="Uses backend .env key if blank"
                className="w-full rounded-lg border border-slate-700 bg-slate-950 pl-2.5 pr-8 py-1.5 text-xs font-mono text-slate-100 placeholder:text-slate-600 focus:border-cyan-500 focus:outline-none"
              />
              <button
                type="button"
                onClick={() => setShowProviderKey((v) => !v)}
                className="absolute right-2 top-1/2 -translate-y-1/2 text-slate-500 hover:text-slate-300"
                title={showProviderKey ? "Hide API key" : "Show API key"}
              >
                {showProviderKey ? (
                  <EyeOff className="h-3.5 w-3.5" />
                ) : (
                  <Eye className="h-3.5 w-3.5" />
                )}
              </button>
            </div>
          </div>

          <div className="space-y-1">
            <label
              htmlFor="provider-base-url"
              className="block text-[10px] font-mono uppercase tracking-wider text-slate-400"
            >
              Provider Base URL
            </label>
            <select
              id="provider-base-url"
              value={providerBaseUrl}
              onChange={(e) => setProviderBaseUrl(e.target.value)}
              className="w-full rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs font-mono text-slate-100 focus:border-cyan-500 focus:outline-none"
            >
              <option value="">Backend default</option>
              <option value="https://openrouter.ai/api/v1">
                https://openrouter.ai/api/v1
              </option>
              <option value="https://api.openai.com/v1">
                https://api.openai.com/v1
              </option>
            </select>
            <p className="text-[10px] text-slate-500 leading-snug">
              Sent per request via{" "}
              <code className="text-slate-300">X-Provider-*</code> headers, never
              saved to browser storage.
            </p>
          </div>
        </section>

        {/* Conversations List */}
        <section className="flex-1 flex flex-col min-h-[180px] space-y-2">
          <div className="flex items-center justify-between gap-2">
            <span className="text-[11px] font-mono uppercase tracking-wider text-slate-400">
              Conversations ({conversations.length})
            </span>
            <button
              type="button"
              disabled={creatingConv || !selectedAssistant}
              onClick={() => void handleNewConversation()}
              className="inline-flex items-center gap-1 rounded-md bg-cyan-500/15 border border-cyan-500/35 px-2.5 py-1 text-[11px] font-semibold text-cyan-300 hover:bg-cyan-500/25 disabled:opacity-40 transition-colors"
            >
              {creatingConv ? (
                <Loader2 className="h-3 w-3 animate-spin" />
              ) : (
                <MessageSquarePlus className="h-3 w-3" />
              )}
              <span>New</span>
            </button>
          </div>

          <div className="flex-1 overflow-y-auto space-y-1.5 pr-0.5 max-h-[300px] xl:max-h-none">
            {conversations.length === 0 ? (
              <div className="rounded-lg border border-dashed border-slate-800 p-4 text-center text-xs text-slate-500">
                No conversations yet. Click <strong>New</strong> to start.
              </div>
            ) : (
              conversations.map((conv) => {
                const active = conv.id === selectedConversationId;
                return (
                  <button
                    key={conv.id}
                    type="button"
                    onClick={() => setSelectedConversationId(conv.id)}
                    className={`w-full text-left rounded-lg border px-3 py-2 transition-colors ${
                      active
                        ? "border-cyan-500/50 bg-cyan-500/10 text-slate-100"
                        : "border-slate-800/80 bg-slate-900/40 text-slate-300 hover:border-slate-700 hover:bg-slate-900"
                    }`}
                  >
                    <div className="flex items-center justify-between gap-2">
                      <span className="text-xs font-medium truncate">
                        {conv.title || `Conversation #${conv.id}`}
                      </span>
                      <span className="text-[10px] font-mono text-slate-500 shrink-0">
                        #{conv.id}
                      </span>
                    </div>
                    <div className="mt-1 flex items-center justify-between gap-2">
                      <span className="text-[10px] text-slate-500 truncate">
                        {conv.assistant_name || `Assistant #${conv.assistant_id}`}
                      </span>
                      {conv.active_run_status && (
                        <StatusBadge
                          value={conv.active_run_status}
                          className="!text-[9px] !px-1.5 !py-0"
                        />
                      )}
                    </div>
                  </button>
                );
              })
            )}
          </div>
        </section>
      </aside>

      {/* MAIN CHAT STAGE */}
      <section className="flex-1 flex flex-col min-w-0 bg-slate-950">
        {/* Stage Header */}
        <div className="flex flex-wrap items-center justify-between gap-3 border-b border-slate-800 px-4 sm:px-6 py-3 bg-slate-900/40">
          <div className="min-w-0">
            <div className="flex items-center gap-2">
              <h1 className="text-sm font-semibold text-slate-100 truncate">
                {convState?.conversation.title ||
                  (selectedConversationId
                    ? `Conversation #${selectedConversationId}`
                    : "Select or create a conversation")}
              </h1>
              {convState?.active_workflow_run && (
                <StatusBadge value={convState.active_workflow_run.status} />
              )}
            </div>
            {convState && (
              <p className="text-[11px] font-mono text-slate-500">
                conv #{convState.conversation.id} · assistant #
                {convState.conversation.assistant_id} · rev #
                {convState.conversation.assistant_revision_id} ·{" "}
                {convState.turns.length} turn(s)
              </p>
            )}
          </div>

          <div className="flex items-center gap-2">
            {selectedConversationId && (
              <button
                type="button"
                disabled={loadingConv}
                onClick={() =>
                  void loadConversationDetail(selectedConversationId, true)
                }
                className="inline-flex items-center gap-1.5 rounded-lg border border-slate-700 bg-slate-900 px-3 py-1.5 text-xs font-medium text-slate-200 hover:bg-slate-800 disabled:opacity-50 transition-colors"
              >
                <RefreshCw
                  className={`h-3.5 w-3.5 ${loadingConv ? "animate-spin" : ""}`}
                />
                <span>Reload Conversation</span>
              </button>
            )}
          </div>
        </div>

        {/* Error Banner */}
        {errorBanner && (
          <div className="mx-4 sm:mx-6 mt-3 flex items-start justify-between gap-2 rounded-lg border border-rose-500/40 bg-rose-500/10 px-3.5 py-2.5 text-xs text-rose-200">
            <div className="flex items-start gap-2">
              <AlertCircle className="h-4 w-4 shrink-0 text-rose-400 mt-0.5" />
              <span>{errorBanner}</span>
            </div>
            <button
              type="button"
              onClick={() => setErrorBanner(null)}
              className="text-rose-300 hover:text-white"
            >
              <X className="h-4 w-4" />
            </button>
          </div>
        )}

        {/* Messages & Interactive Cards Scroll Area */}
        <div className="flex-1 overflow-y-auto px-4 sm:px-6 py-5 space-y-5">
          {!selectedConversationId ? (
            <div className="h-full flex flex-col items-center justify-center text-center py-16 space-y-3">
              <div className="flex h-12 w-12 items-center justify-center rounded-2xl border border-slate-800 bg-slate-900 text-cyan-400">
                <Sparkles className="h-6 w-6" />
              </div>
              <h2 className="text-base font-semibold text-slate-200">
                Ready for OpenAPI Chat &amp; Workflows
              </h2>
              <p className="max-w-md text-xs text-slate-400 leading-relaxed">
                Pick an assistant in the sidebar and click{" "}
                <strong>New</strong> to start a conversation, or choose a
                published workflow like{" "}
                <code className="text-indigo-300">
                  demo_create_report_v1
                </code>{" "}
                and click <strong>Run</strong>.
              </p>
            </div>
          ) : loadingConv && !convState ? (
            <div className="flex items-center justify-center py-16 text-xs text-slate-400 gap-2">
              <Loader2 className="h-4 w-4 animate-spin text-cyan-400" />
              <span>Loading persisted conversation state…</span>
            </div>
          ) : (
            <>
              {convState && convState.turns.length === 0 && !busyTurn && (
                <div className="rounded-xl border border-dashed border-slate-800 bg-slate-900/30 p-6 text-center text-xs text-slate-400">
                  Conversation #{convState.conversation.id} is ready. Send a
                  direct chat message below or start a workflow from the sidebar.
                </div>
              )}

              {convState?.turns.map((turn) => {
                const userSummary = formatUserTurnSummary(turn.user_input || {});
                const toolCalls = (turn.structured_events || []).filter(
                  (ev) => ev.type === "tool.called" || ev.type === "tool.result"
                );
                return (
                  <div key={turn.id} className="space-y-3">
                    {/* User Turn Bubble */}
                    <div className="flex justify-end">
                      <div className="max-w-[85%] rounded-2xl rounded-tr-sm border border-cyan-500/30 bg-cyan-500/10 px-4 py-2.5 text-xs text-slate-100">
                        <div className="flex items-center justify-between gap-3 mb-1">
                          <span className="inline-flex items-center gap-1 text-[10px] font-mono text-cyan-300">
                            <User className="h-3 w-3" />
                            Turn #{turn.sequence_number}
                          </span>
                          {userSummary.badge && (
                            <span className="rounded bg-slate-900/90 border border-slate-700 px-1.5 py-0.5 text-[10px] font-mono text-slate-300">
                              {userSummary.badge}
                            </span>
                          )}
                        </div>
                        <p className="whitespace-pre-wrap break-words leading-relaxed">
                          {userSummary.text}
                        </p>
                      </div>
                    </div>

                    {/* Assistant Turn Bubble */}
                    <div className="flex justify-start">
                      <div className="max-w-[90%] rounded-2xl rounded-tl-sm border border-slate-800 bg-slate-900/80 px-4 py-3 text-xs text-slate-200 space-y-2">
                        <div className="flex flex-wrap items-center justify-between gap-2">
                          <span className="inline-flex items-center gap-1.5 text-[10px] font-mono text-slate-400">
                            <Bot className="h-3.5 w-3.5 text-cyan-400" />
                            Assistant
                          </span>
                          <div className="flex items-center gap-2">
                            {turn.execution_status !== "completed" && (
                              <StatusBadge value={turn.execution_status} />
                            )}
                            <span className="text-[10px] font-mono text-slate-500">
                              {turn.client_turn_id.slice(0, 12)}…
                            </span>
                          </div>
                        </div>

                        {toolCalls.length > 0 && (
                          <div className="flex flex-wrap gap-1.5">
                            {toolCalls
                              .filter((ev) => ev.type === "tool.called")
                              .map((ev, idx) => (
                                <span
                                  key={idx}
                                  className="inline-flex items-center gap-1 rounded border border-amber-500/30 bg-amber-500/10 px-2 py-0.5 text-[10px] font-mono text-amber-200"
                                >
                                  <Wrench className="h-3 w-3" />
                                  {String(ev.tool_name || "tool")}
                                </span>
                              ))}
                          </div>
                        )}

                        <p className="whitespace-pre-wrap break-words text-sm text-slate-100 leading-relaxed">
                          {turn.assistant_text || "(no assistant message)"}
                        </p>
                      </div>
                    </div>
                  </div>
                );
              })}

              {/* Live Streaming Bubble */}
              {busyTurn && (
                <div className="flex justify-start">
                  <div className="max-w-[90%] rounded-2xl rounded-tl-sm border border-cyan-500/40 bg-slate-900/90 px-4 py-3 text-xs text-slate-200 space-y-2">
                    <div className="flex items-center gap-2 text-[10px] font-mono text-cyan-300">
                      <Loader2 className="h-3.5 w-3.5 animate-spin" />
                      <span>
                        {useStreaming
                          ? "Streaming SSE turn…"
                          : "Executing JSON turn…"}
                      </span>
                    </div>
                    {streamingToolCalls.length > 0 && (
                      <div className="flex flex-wrap gap-1.5">
                        {streamingToolCalls.map((t, i) => (
                          <span
                            key={i}
                            className="inline-flex items-center gap-1 rounded border border-amber-500/30 bg-amber-500/10 px-2 py-0.5 text-[10px] font-mono text-amber-200"
                          >
                            <Wrench className="h-3 w-3" />
                            {t}
                          </span>
                        ))}
                      </div>
                    )}
                    {streamingText && (
                      <p className="whitespace-pre-wrap break-words text-sm text-slate-100 leading-relaxed">
                        {streamingText}
                      </p>
                    )}
                  </div>
                </div>
              )}

              {/* Interactive Workflow UI Card */}
              {displayedWorkflowRun && (
                <div className="pt-1">
                  <WorkflowInteractiveCard
                    run={displayedWorkflowRun}
                    pendingPrompt={convState?.pending_prompt ?? null}
                    pendingConfirmation={convState?.pending_confirmation ?? null}
                    busy={busyTurn}
                    upstreamToken={upstreamToken}
                    onChangeUpstreamToken={setUpstreamToken}
                    onSubmitSelection={handleSubmitSelection}
                    onSubmitConfirmation={handleSubmitConfirmation}
                    onCheckStatus={handleCheckStatus}
                    onRetryReauth={handleRetryReauth}
                    statusCheckInfo={statusCheckInfo}
                  />
                </div>
              )}

              <div ref={chatEndRef} />
            </>
          )}
        </div>

        {/* Message Composer */}
        <form
          onSubmit={handleSendMessage}
          className="border-t border-slate-800 bg-slate-900/50 p-3 sm:p-4"
        >
          <div className="flex items-center gap-2">
            <input
              type="text"
              value={draftMessage}
              disabled={!selectedConversationId || busyTurn}
              onChange={(e) => setDraftMessage(e.target.value)}
              placeholder={
                !selectedConversationId
                  ? "Select or create a conversation first…"
                  : convState?.active_workflow_run
                    ? "Reply to active workflow or use the interactive card above…"
                    : selectedWorkflowKey
                      ? `Optional message to launch ${selectedWorkflowKey}…`
                      : "Ask the assistant or trigger an OpenAPI tool call…"
              }
              className="flex-1 rounded-xl border border-slate-700 bg-slate-950 px-4 py-2.5 text-sm text-slate-100 placeholder:text-slate-500 focus:border-cyan-500 focus:outline-none disabled:opacity-50"
            />
            <button
              type="submit"
              disabled={
                !selectedConversationId ||
                busyTurn ||
                (!draftMessage.trim() && !selectedWorkflowKey)
              }
              className="inline-flex items-center gap-1.5 rounded-xl bg-cyan-500 px-4 py-2.5 text-xs font-semibold text-slate-950 hover:bg-cyan-400 disabled:opacity-40 transition-colors"
            >
              {busyTurn ? (
                <Loader2 className="h-4 w-4 animate-spin" />
              ) : (
                <Send className="h-4 w-4" />
              )}
              <span>Send</span>
            </button>
          </div>
        </form>
      </section>

      {/* RIGHT: SSE / EVENT INSPECTOR */}
      <EventInspector
        events={inspectorEvents}
        onClear={() => setInspectorEvents([])}
        open={inspectorOpen}
        onToggleOpen={() => setInspectorOpen((o) => !o)}
      />
    </div>
  );
}
