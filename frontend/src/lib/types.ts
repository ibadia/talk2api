export interface ApiEnvelope<T> {
  message: string;
  code: number;
  data: T;
  error: Record<string, unknown> | string | unknown[];
  pagination?: {
    count: number;
  };
}

export interface AuthUser {
  id: number;
  name: string;
  email: string;
  is_staff: boolean;
}

export interface AuthTokens {
  access: string;
  refresh: string;
  email?: string;
}

export interface AuthSession {
  user: AuthUser;
  access: string;
  refresh: string;
}

export interface LoginResponseData {
  user: AuthUser;
  token: AuthTokens;
}

export type IntegrationAuthMode = "user_bearer" | "none";
export type SpecSourceType = "json" | "yaml" | "swagger_html" | "url";
export type OperationSupportStatus = "supported" | "unsupported";
export type OperationExposureMode = "direct" | "workflow_only";
export type OperationActionPolicy = "read" | "write" | "destructive";

export type WorkflowRunStatus =
  | "running"
  | "waiting_input"
  | "waiting_confirmation"
  | "queued"
  | "reauth_required"
  | "unknown_outcome"
  | "completed"
  | "failed"
  | "cancelled";

export interface ApiIntegration {
  id: number;
  workspace_id: number;
  display_name: string;
  upstream_origin: string;
  auth_mode: IntegrationAuthMode;
  active_spec_revision_id: number | null;
  import_metadata: Record<string, unknown>;
  created_at: string;
  updated_at: string;
}

export interface SpecRevision {
  id: number;
  integration_id: number;
  source_type: SpecSourceType;
  sanitized_source_locator: string;
  openapi_version: string;
  sha256_digest: string;
  import_summary: Record<string, unknown>;
  created_at: string;
}

export interface OperationDiffItem {
  operation_key: string;
  change_type: string;
  is_breaking: boolean;
  reasons: string[];
  previous_public_name: string | null;
  new_public_name: string | null;
}

export interface SpecDiff {
  added: OperationDiffItem[];
  changed: OperationDiffItem[];
  removed: OperationDiffItem[];
  unsupported: OperationDiffItem[];
  breaking_keys: string[];
}

export interface SpecImportResponseData {
  created: boolean;
  spec_revision: SpecRevision;
  diff: SpecDiff;
}

export interface ImportedOperation {
  id: number;
  revision_id: number;
  format_version: string;
  operation_key: string;
  operation_id: string;
  public_name: string;
  summary: string;
  description: string;
  argument_schema: Record<string, unknown>;
  private_http_mapping: {
    method?: string;
    path_template?: string;
    path_params?: Array<Record<string, unknown>>;
    query_params?: Array<Record<string, unknown>>;
    body_media_type?: string | null;
    body_required?: boolean;
    [key: string]: unknown;
  };
  support_status: OperationSupportStatus;
  support_reason: string;
  created_at: string;
}

export interface OperationGrant {
  id: number;
  imported_operation_id: number;
  operation_key: string;
  public_name: string;
  exposure_mode: OperationExposureMode;
  action_policy: OperationActionPolicy;
  require_confirmation: boolean;
  is_enabled: boolean;
}

export interface OperationGrantInput {
  imported_operation_id: number;
  exposure_mode: OperationExposureMode;
  action_policy: OperationActionPolicy;
  require_confirmation: boolean;
  is_enabled: boolean;
}

export interface AssistantRevision {
  id: number;
  assistant_id?: number;
  version_number: number;
  system_prompt: string;
  model_settings: {
    model?: string;
    temperature?: number;
    max_tokens?: number;
    [key: string]: unknown;
  };
  is_published?: boolean;
  published_at: string | null;
  grants?: OperationGrant[];
  created_at?: string;
}

export interface WorkflowSummary {
  id?: number;
  workflow_key: string;
  version_number?: number;
  format_version?: string;
  title?: string;
  description?: string;
  definition?: Record<string, unknown>;
  is_published?: boolean;
  published_at?: string | null;
}

export interface WorkflowRevisionDetail {
  id: number;
  workflow_key: string;
  version_number: number;
  format_version: string;
  definition: Record<string, unknown>;
  referenced_operation_keys: string[];
  is_published: boolean;
  published_at: string | null;
}

export interface WorkflowValidationIssue {
  code: string;
  path: string;
  message: string;
}

export interface WorkflowValidationResult {
  valid: boolean;
  workflow_key?: string | null;
  referenced_operation_keys?: string[];
  errors: WorkflowValidationIssue[];
}

export interface Assistant {
  id: number;
  workspace_id: number;
  name: string;
  description: string;
  active_revision_id: number | null;
  active_revision_version?: number | null;
  system_prompt?: string;
  model_settings?: {
    model?: string;
    temperature?: number;
    max_tokens?: number;
    [key: string]: unknown;
  };
  grants_count?: number;
  active_revision?: AssistantRevision | null;
  operation_grants?: OperationGrant[];
  workflows?: WorkflowSummary[];
  published_workflows?: WorkflowSummary[];
  workflow_revisions?: WorkflowSummary[];
  created_at?: string;
  updated_at?: string;
}

export interface Conversation {
  id: number;
  workspace_id: number;
  owner_id?: number;
  assistant_id: number;
  assistant_name?: string;
  assistant_revision_id?: number;
  title: string;
  status: string;
  active_run_status?: WorkflowRunStatus | null;
  created_at?: string;
  updated_at: string;
}

export interface StructuredEvent {
  type: string;
  [key: string]: unknown;
}

export interface ConversationTurn {
  id: number;
  conversation_id: number;
  owner_id: number;
  client_turn_id: string;
  sequence_number: number;
  user_input: {
    message?: string;
    workflow_key?: string;
    selection?: Record<string, unknown> | null;
    confirmation_action?: string;
    [key: string]: unknown;
  };
  assistant_text: string;
  structured_events: StructuredEvent[];
  execution_status: string;
  error_code: string;
  created_at: string;
  finished_at: string | null;
}

export interface PendingPromptOption {
  id: string;
  label: string;
}

export interface PendingPromptFieldProperty {
  type?: string;
  description?: string;
  enum?: string[];
}

export interface PendingPromptField {
  name: string;
  type: string;
  required?: boolean;
  multiple?: boolean;
  description?: string;
  options?: PendingPromptOption[];
  enum?: string[];
  properties?: Record<string, PendingPromptFieldProperty>;
  required_properties?: string[];
}

export interface PendingPrompt {
  step_id?: string;
  prompt?: string;
  fields?: PendingPromptField[];
  validation_errors?: string[];
  target_summary?: string;
  confirmation_id?: number;
  expires_at?: string;
  [key: string]: unknown;
}

export interface PendingConfirmation {
  id: number;
  operation_key: string;
  status: string;
  target_summary: string;
  expires_at: string;
}

export interface WorkflowRun {
  id: number;
  workspace_id: number;
  owner_id: number;
  conversation_id: number;
  workflow_revision_id: number;
  workflow_key: string;
  workflow_version: number;
  current_step: string;
  status: WorkflowRunStatus;
  typed_state: Record<string, unknown>;
  pending_prompt: PendingPrompt | null;
  pending_confirmation_id: number | null;
  pending_confirmation: PendingConfirmation | null;
  upstream_job_id: string;
  result_data: Record<string, unknown> | null;
  error_data: Record<string, unknown> | null;
  version: number;
  last_checked_at: string | null;
  next_check_after: string | null;
  check_attempts: number;
  created_at: string;
  updated_at: string;
}

export interface ConversationStateResponse {
  conversation: Conversation;
  turns: ConversationTurn[];
  active_workflow_run: WorkflowRun | null;
  latest_workflow_run: WorkflowRun | null;
  pending_prompt: PendingPrompt | null;
  pending_confirmation: PendingConfirmation | null;
}

export interface TurnJsonResponseData {
  deduplicated: boolean;
  turn: ConversationTurn;
  workflow_run: WorkflowRun | null;
}

export interface WorkflowStatusCheckResponseData {
  checked: boolean;
  throttled: boolean;
  retry_after_seconds: number | null;
  events: StructuredEvent[];
  workflow_run: WorkflowRun;
}

export interface InspectorEventEntry {
  id: string;
  timestamp: string;
  eventType: string;
  clientTurnId?: string;
  source: "sse" | "json" | "status_check" | "reload";
  payload: Record<string, unknown>;
}
