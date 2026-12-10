import { getStoredSession, setStoredSession } from "./auth";
import type {
  ApiEnvelope,
  ApiIntegration,
  Assistant,
  AssistantRevision,
  Conversation,
  ConversationStateResponse,
  ImportedOperation,
  IntegrationAuthMode,
  LoginResponseData,
  OperationGrantInput,
  SpecImportResponseData,
  SpecSourceType,
  StructuredEvent,
  TurnJsonResponseData,
  WorkflowRevisionDetail,
  WorkflowRun,
  WorkflowStatusCheckResponseData,
  WorkflowSummary,
  WorkflowValidationResult,
} from "./types";

export const BACKEND_URL = (
  process.env.NEXT_PUBLIC_BACKEND_URL || "http://localhost:8000"
).replace(/\/+$/, "");

export class ApiError extends Error {
  status: number;
  code?: string;
  details?: unknown;

  constructor(
    message: string,
    status: number,
    code?: string,
    details?: unknown
  ) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.code = code;
    this.details = details;
  }
}

function formatErrorFromPayload(payload: unknown, fallback: string): {
  message: string;
  code?: string;
  details?: unknown;
} {
  if (!payload || typeof payload !== "object") {
    return { message: fallback };
  }
  const obj = payload as Record<string, unknown>;
  const errField = obj.error;
  let code: string | undefined;
  let details: unknown = errField;

  if (errField && typeof errField === "object" && !Array.isArray(errField)) {
    const errObj = errField as Record<string, unknown>;
    if (typeof errObj.code === "string") {
      code = errObj.code;
    }
    if (errObj.details !== undefined) {
      details = errObj.details;
    } else if (errObj.detail !== undefined) {
      details = errObj.detail;
    }
  }

  if (typeof obj.message === "string" && obj.message.trim()) {
    const extraParts: string[] = [];
    if (errField && typeof errField === "object" && !Array.isArray(errField)) {
      for (const [k, v] of Object.entries(errField as Record<string, unknown>)) {
        if (k === "code" || k === "detail" || k === "details") continue;
        if (Array.isArray(v)) {
          extraParts.push(`${k}: ${v.join(", ")}`);
        } else if (typeof v === "string") {
          extraParts.push(`${k}: ${v}`);
        }
      }
    }
    const msg =
      extraParts.length > 0
        ? `${obj.message} (${extraParts.join("; ")})`
        : obj.message;
    return { message: msg, code, details };
  }

  if (typeof obj.detail === "string" && obj.detail.trim()) {
    return { message: obj.detail, code, details: obj };
  }

  // Standard DRF serializer validation dict: { field: ["error"] }
  const fieldErrors: string[] = [];
  for (const [k, v] of Object.entries(obj)) {
    if (Array.isArray(v)) {
      fieldErrors.push(`${k}: ${v.map(String).join(", ")}`);
    } else if (typeof v === "string") {
      fieldErrors.push(`${k}: ${v}`);
    }
  }
  if (fieldErrors.length > 0) {
    return { message: fieldErrors.join("; "), code, details: obj };
  }

  return { message: fallback, code, details: obj };
}

function buildUpstreamAuthHeader(upstreamToken?: string | null): string | null {
  const cleaned = (upstreamToken || "").trim();
  if (!cleaned) return null;
  if (cleaned.toLowerCase().startsWith("bearer ")) {
    return cleaned;
  }
  return `Bearer ${cleaned}`;
}

export function extractList<T>(data: unknown): T[] {
  if (Array.isArray(data)) {
    return data as T[];
  }
  if (data && typeof data === "object") {
    const record = data as Record<string, unknown>;
    if (Array.isArray(record.results)) {
      return record.results as T[];
    }
    if (Array.isArray(record.items)) {
      return record.items as T[];
    }
    for (const val of Object.values(record)) {
      if (Array.isArray(val)) {
        return val as T[];
      }
    }
  }
  return [];
}

export function getAssistantWorkflows(assistant: Assistant | null): WorkflowSummary[] {
  if (!assistant) return [];
  const raw =
    assistant.workflows ||
    assistant.published_workflows ||
    assistant.workflow_revisions ||
    [];
  return Array.isArray(raw) ? raw : [];
}

let refreshPromise: Promise<string | null> | null = null;

async function refreshAccessToken(): Promise<string | null> {
  const session = getStoredSession();
  if (!session?.refresh) return null;

  if (refreshPromise) return refreshPromise;

  refreshPromise = (async () => {
    try {
      const res = await fetch(`${BACKEND_URL}/auth/token/refresh/`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ refresh: session.refresh }),
      });
      if (!res.ok) {
        return null;
      }
      const json = (await res.json()) as ApiEnvelope<{
        token?: { access?: string; refresh?: string };
      }>;
      const newAccess = json?.data?.token?.access;
      const newRefresh = json?.data?.token?.refresh || session.refresh;
      if (!newAccess) return null;
      setStoredSession({
        ...session,
        access: newAccess,
        refresh: newRefresh,
      });
      return newAccess;
    } catch {
      return null;
    } finally {
      refreshPromise = null;
    }
  })();

  return refreshPromise;
}

interface RequestOptions {
  method?: string;
  body?: unknown;
  formData?: FormData;
  auth?: boolean;
  upstreamToken?: string | null;
  headers?: Record<string, string>;
}

async function apiRequest<T>(
  path: string,
  options: RequestOptions = {}
): Promise<ApiEnvelope<T>> {
  const {
    method = "GET",
    body,
    formData,
    auth = true,
    upstreamToken,
    headers = {},
  } = options;

  const makeFetch = async (accessToken?: string) => {
    const reqHeaders: Record<string, string> = {
      Accept: "application/json",
      ...headers,
    };

    if (!formData && body !== undefined) {
      reqHeaders["Content-Type"] = "application/json";
    }
    if (auth && accessToken) {
      reqHeaders["Authorization"] = `Bearer ${accessToken}`;
    }
    const upstreamHeader = buildUpstreamAuthHeader(upstreamToken);
    if (upstreamHeader) {
      reqHeaders["X-Upstream-Authorization"] = upstreamHeader;
    }

    return fetch(`${BACKEND_URL}${path}`, {
      method,
      headers: reqHeaders,
      body: formData
        ? formData
        : body !== undefined
          ? JSON.stringify(body)
          : undefined,
    });
  };

  const session = auth ? getStoredSession() : null;
  let response = await makeFetch(session?.access);

  if (response.status === 401 && auth && session?.refresh) {
    const refreshed = await refreshAccessToken();
    if (refreshed) {
      response = await makeFetch(refreshed);
    }
  }

  let parsed: unknown = null;
  const contentType = response.headers.get("content-type") || "";
  if (contentType.includes("application/json")) {
    parsed = await response.json();
  } else {
    const text = await response.text();
    try {
      parsed = JSON.parse(text);
    } catch {
      parsed = { message: text || response.statusText };
    }
  }

  if (!response.ok) {
    const info = formatErrorFromPayload(
      parsed,
      `Request failed with HTTP ${response.status}`
    );
    throw new ApiError(info.message, response.status, info.code, info.details);
  }

  return parsed as ApiEnvelope<T>;
}

// ---------- Health ----------

export interface HealthCheckResult {
  ok: boolean;
  httpStatus: number;
  latencyMs: number;
  backendUrl: string;
  payload: Record<string, unknown> | null;
  error?: string;
}

export async function checkHealth(): Promise<HealthCheckResult> {
  const start = performance.now();
  try {
    const res = await fetch(`${BACKEND_URL}/healthcheck/`, {
      method: "GET",
      cache: "no-store",
      headers: { Accept: "application/json" },
    });
    const latencyMs = Math.round(performance.now() - start);
    const payload = (await res.json().catch(() => null)) as Record<
      string,
      unknown
    > | null;
    return {
      ok: res.ok && payload?.status === "OK",
      httpStatus: res.status,
      latencyMs,
      backendUrl: BACKEND_URL,
      payload,
    };
  } catch (err) {
    const latencyMs = Math.round(performance.now() - start);
    return {
      ok: false,
      httpStatus: 0,
      latencyMs,
      backendUrl: BACKEND_URL,
      payload: null,
      error: err instanceof Error ? err.message : "Network error",
    };
  }
}

// ---------- Auth ----------

export async function login(
  email: string,
  password: string
): Promise<LoginResponseData> {
  const env = await apiRequest<LoginResponseData>("/auth/token/", {
    method: "POST",
    body: { email, password },
    auth: false,
  });
  return env.data;
}

export async function signup(
  email: string,
  password: string,
  confirmPassword: string
): Promise<LoginResponseData> {
  const env = await apiRequest<LoginResponseData>("/auth/signup/", {
    method: "POST",
    body: { email, password, confirm_password: confirmPassword },
    auth: false,
  });
  return env.data;
}

// ---------- Integrations & Specs ----------

export async function listIntegrations(
  workspaceId?: number
): Promise<ApiIntegration[]> {
  const qs = workspaceId ? `?workspace_id=${workspaceId}&limit=100` : "?limit=100";
  const env = await apiRequest<unknown>(`/api/v1/integrations/${qs}`);
  return extractList<ApiIntegration>(env.data);
}

export async function createIntegration(payload: {
  workspace_id: number;
  display_name: string;
  upstream_origin: string;
  auth_mode: IntegrationAuthMode;
}): Promise<ApiIntegration> {
  const env = await apiRequest<ApiIntegration>("/api/v1/integrations/", {
    method: "POST",
    body: payload,
  });
  return env.data;
}

export async function importSpec(
  integrationId: number,
  payload: {
    source_type: SpecSourceType;
    content?: string;
    spec_file?: File | null;
    source_url?: string;
    source_base_url?: string;
    activate: boolean;
    convert_swagger2?: boolean;
  }
): Promise<ApiEnvelope<SpecImportResponseData>> {
  if (payload.spec_file) {
    const fd = new FormData();
    fd.append("source_type", payload.source_type);
    fd.append("spec_file", payload.spec_file);
    if (payload.source_base_url) {
      fd.append("source_base_url", payload.source_base_url);
    }
    fd.append("activate", String(payload.activate));
    if (typeof payload.convert_swagger2 === "boolean") {
      fd.append("convert_swagger2", String(payload.convert_swagger2));
    }
    return apiRequest<SpecImportResponseData>(
      `/api/v1/integrations/${integrationId}/import-spec/`,
      { method: "POST", formData: fd }
    );
  }

  const body: Record<string, unknown> = {
    source_type: payload.source_type,
    activate: payload.activate,
  };
  if (payload.content) body.content = payload.content;
  if (payload.source_url) body.source_url = payload.source_url;
  if (payload.source_base_url) body.source_base_url = payload.source_base_url;
  if (typeof payload.convert_swagger2 === "boolean") {
    body.convert_swagger2 = payload.convert_swagger2;
  }

  return apiRequest<SpecImportResponseData>(
    `/api/v1/integrations/${integrationId}/import-spec/`,
    { method: "POST", body }
  );
}

export async function listIntegrationOperations(
  integrationId: number,
  limit = 200
): Promise<ImportedOperation[]> {
  const env = await apiRequest<unknown>(
    `/api/v1/integrations/${integrationId}/operations/?limit=${limit}`
  );
  return extractList<ImportedOperation>(env.data);
}

// ---------- Assistants ----------

export async function listAssistants(
  workspaceId?: number
): Promise<Assistant[]> {
  const qs = workspaceId ? `?workspace_id=${workspaceId}&limit=100` : "?limit=100";
  const env = await apiRequest<unknown>(`/api/v1/integrations/assistants/${qs}`);
  return extractList<Assistant>(env.data);
}

export async function createAssistant(payload: {
  workspace_id: number;
  name: string;
  description?: string;
}): Promise<Assistant> {
  const env = await apiRequest<Assistant>("/api/v1/integrations/assistants/", {
    method: "POST",
    body: payload,
  });
  return env.data;
}

export async function getAssistant(assistantId: number): Promise<Assistant> {
  const env = await apiRequest<Assistant>(
    `/api/v1/integrations/assistants/${assistantId}/`
  );
  return env.data;
}

export async function publishAssistantRevision(
  assistantId: number,
  payload: {
    system_prompt: string;
    model_settings: Record<string, unknown>;
    grants: OperationGrantInput[];
    workflow_operation_keys?: string[] | null;
    allow_breaking?: boolean;
  }
): Promise<ApiEnvelope<AssistantRevision>> {
  return apiRequest<AssistantRevision>(
    `/api/v1/integrations/assistants/${assistantId}/publish/`,
    {
      method: "POST",
      body: payload,
    }
  );
}

// ---------- Assistant Workflows ----------

export async function listAssistantWorkflows(
  assistantId: number
): Promise<WorkflowRevisionDetail[]> {
  const env = await apiRequest<unknown>(
    `/api/v1/assistants/${assistantId}/workflows/?limit=100`
  );
  return extractList<WorkflowRevisionDetail>(env.data);
}

export async function validateAssistantWorkflow(
  assistantId: number,
  definition: Record<string, unknown>
): Promise<WorkflowValidationResult> {
  const env = await apiRequest<WorkflowValidationResult>(
    `/api/v1/assistants/${assistantId}/workflows/validate/`,
    {
      method: "POST",
      body: { definition },
    }
  );
  return env.data;
}

export async function publishAssistantWorkflow(
  assistantId: number,
  definition: Record<string, unknown>
): Promise<ApiEnvelope<WorkflowRevisionDetail>> {
  return apiRequest<WorkflowRevisionDetail>(
    `/api/v1/assistants/${assistantId}/workflows/`,
    {
      method: "POST",
      body: { definition },
    }
  );
}

// ---------- Conversations & Workflow Runs ----------

export async function listConversations(
  workspaceId?: number
): Promise<Conversation[]> {
  const qs = workspaceId ? `?workspace_id=${workspaceId}&limit=100` : "?limit=100";
  const env = await apiRequest<unknown>(`/api/v1/conversations/${qs}`);
  return extractList<Conversation>(env.data);
}

export async function createConversation(payload: {
  workspace_id: number;
  assistant_id: number;
  title?: string;
}): Promise<Conversation> {
  const env = await apiRequest<Conversation>("/api/v1/conversations/", {
    method: "POST",
    body: payload,
  });
  return env.data;
}

export async function getConversation(
  conversationId: number
): Promise<ConversationStateResponse> {
  const env = await apiRequest<ConversationStateResponse>(
    `/api/v1/conversations/${conversationId}/`
  );
  return env.data;
}

export interface TurnSubmissionPayload {
  client_turn_id: string;
  message?: string;
  workflow_key?: string | null;
  selection?: Record<string, unknown> | null;
  confirmation_action?: "confirm" | "cancel" | null;
  model?: string | null;
}

export interface ProviderOverrideOptions {
  providerApiKey?: string | null;
  providerBaseUrl?: string | null;
  model?: string | null;
}

export interface SendConversationTurnOptions extends ProviderOverrideOptions {
  upstreamToken?: string | null;
}

function buildProviderOverrideHeaders(
  options?: ProviderOverrideOptions
): Record<string, string> {
  const headers: Record<string, string> = {};
  const apiKey = (options?.providerApiKey || "").trim();
  if (apiKey) {
    headers["X-Provider-Api-Key"] = apiKey;
  }
  const baseUrl = (options?.providerBaseUrl || "").trim();
  if (baseUrl) {
    headers["X-Provider-Base-Url"] = baseUrl;
  }
  return headers;
}

function buildTurnPayloadWithModel(
  payload: TurnSubmissionPayload,
  modelOverride?: string | null
): TurnSubmissionPayload {
  const effectiveModel = (modelOverride ?? payload.model ?? "").trim();
  const { model: _ignored, ...rest } = payload;
  void _ignored;
  if (!effectiveModel) {
    return rest;
  }
  return {
    ...rest,
    model: effectiveModel,
  };
}

export async function sendConversationTurnJson(
  conversationId: number,
  payload: TurnSubmissionPayload,
  upstreamTokenOrOptions?: string | null | SendConversationTurnOptions
): Promise<ApiEnvelope<TurnJsonResponseData>> {
  const opts: SendConversationTurnOptions =
    typeof upstreamTokenOrOptions === "string" || upstreamTokenOrOptions == null
      ? { upstreamToken: upstreamTokenOrOptions }
      : upstreamTokenOrOptions;
  return apiRequest<TurnJsonResponseData>(
    `/api/v1/conversations/${conversationId}/turns/`,
    {
      method: "POST",
      body: buildTurnPayloadWithModel(payload, opts.model),
      upstreamToken: opts.upstreamToken,
      headers: buildProviderOverrideHeaders(opts),
    }
  );
}

export const sendConversationTurn = sendConversationTurnJson;

export async function streamConversationTurn(
  conversationId: number,
  payload: TurnSubmissionPayload,
  options: {
    upstreamToken?: string | null;
    providerApiKey?: string | null;
    providerBaseUrl?: string | null;
    model?: string | null;
    onEvent: (eventType: string, data: StructuredEvent) => void;
    signal?: AbortSignal;
  }
): Promise<void> {
  const effectivePayload = buildTurnPayloadWithModel(payload, options.model);
  const providerHeaders = buildProviderOverrideHeaders(options);

  const makeStreamFetch = async (accessToken?: string) => {
    const headers: Record<string, string> = {
      "Content-Type": "application/json",
      Accept: "text/event-stream",
      ...providerHeaders,
    };
    if (accessToken) {
      headers["Authorization"] = `Bearer ${accessToken}`;
    }
    const upstreamHeader = buildUpstreamAuthHeader(options.upstreamToken);
    if (upstreamHeader) {
      headers["X-Upstream-Authorization"] = upstreamHeader;
    }

    return fetch(
      `${BACKEND_URL}/api/v1/conversations/${conversationId}/turns/?stream=true`,
      {
        method: "POST",
        headers,
        body: JSON.stringify(effectivePayload),
        signal: options.signal,
      }
    );
  };

  const session = getStoredSession();
  let response = await makeStreamFetch(session?.access);

  if (response.status === 401 && session?.refresh) {
    const refreshed = await refreshAccessToken();
    if (refreshed) {
      response = await makeStreamFetch(refreshed);
    }
  }

  if (!response.ok) {
    let parsed: unknown = null;
    try {
      parsed = await response.json();
    } catch {
      parsed = { message: await response.text().catch(() => response.statusText) };
    }
    const info = formatErrorFromPayload(
      parsed,
      `Stream request failed with HTTP ${response.status}`
    );
    throw new ApiError(info.message, response.status, info.code, info.details);
  }

  const contentType = (response.headers.get("content-type") || "").toLowerCase();
  if (!contentType.includes("text/event-stream") || !response.body) {
    // Graceful fallback if server returned JSON instead of SSE
    const json = (await response.json()) as ApiEnvelope<TurnJsonResponseData>;
    const events = json?.data?.turn?.structured_events || [];
    for (const ev of events) {
      options.onEvent(String(ev.type || "message"), ev);
    }
    return;
  }

  const reader = response.body.getReader();
  const decoder = new TextDecoder("utf-8");
  let buffer = "";

  const dispatchBlock = (rawBlock: string) => {
    const lines = rawBlock.split(/\r?\n/);
    let eventName = "message";
    const dataLines: string[] = [];

    for (const line of lines) {
      if (!line || line.startsWith(":")) continue;
      if (line.startsWith("event:")) {
        eventName = line.slice(6).trim();
      } else if (line.startsWith("data:")) {
        dataLines.push(line.slice(5).trimStart());
      }
    }

    if (dataLines.length === 0) return;
    const rawData = dataLines.join("\n");
    if (rawData === "[DONE]") return;

    try {
      const parsed = JSON.parse(rawData) as StructuredEvent;
      const effectiveType = String(parsed.type || eventName || "message");
      options.onEvent(effectiveType, parsed);
    } catch {
      options.onEvent(eventName, { type: eventName, raw: rawData });
    }
  };

  try {
    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });

      const parts = buffer.split(/\r?\n\r?\n/);
      buffer = parts.pop() || "";
      for (const block of parts) {
        if (block.trim()) {
          dispatchBlock(block);
        }
      }
    }
    if (buffer.trim()) {
      dispatchBlock(buffer);
    }
  } finally {
    reader.releaseLock();
  }
}

export async function getWorkflowRun(runId: number): Promise<WorkflowRun> {
  const env = await apiRequest<WorkflowRun>(`/api/v1/workflow-runs/${runId}/`);
  return env.data;
}

export async function checkWorkflowRunStatus(
  runId: number,
  payload: { force?: boolean } = {},
  upstreamToken?: string | null
): Promise<ApiEnvelope<WorkflowStatusCheckResponseData>> {
  return apiRequest<WorkflowStatusCheckResponseData>(
    `/api/v1/workflow-runs/${runId}/status-check/`,
    {
      method: "POST",
      body: { force: Boolean(payload.force) },
      upstreamToken,
    }
  );
}
