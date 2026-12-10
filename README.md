# Chatbotify — Self-Hostable OpenAPI Tool & Workflow Chatbot

Chatbotify is a workspace-isolated, self-hostable OpenAPI tool and declarative multi-step workflow chatbot platform. Point it at any OpenAPI 3.0, OpenAPI 3.1, or Swagger 2.0 specification, grant specific operations to an assistant, optionally author deterministic JSON workflows, and chat over ASGI Server-Sent Events (SSE) or an OpenAI-compatible `/v1/chat/completions` endpoint.

## Repository layout

- `backend/` — Django REST Framework + ASGI (`uvicorn`) chatbot API, pure `chatbot_core/` importer/workflow engine, workspace tenancy, SSRF-safe HTTP executor, and portable demo fixtures.
- `frontend/` — Next.js React workbench with Chat & Workflow runner (`/`), System Prompt, Grants & Workflow Studio (`/config`), OpenAPI Spec Importer & Diff Inspector (`/specs`), Auth (`/login`, `/signup`), and Health (`/health`).
- `docs/` — Schema and operational guides, including the [Declarative Workflows Guide](docs/workflows.md).

## Architecture overview

The backend splits framework-free domain logic from Django persistence and HTTP delivery:

- **`backend/chatbot_core/` (zero Django imports, portable):**
  - `chatbot_core/importer/`: OpenAPI 3.0 & 3.1 JSON/YAML/Swagger UI HTML parser (`CSafeLoader` with `SafeLoader` fallback), opt-in Swagger 2.0 to OpenAPI 3.0.3 converter, local JSON Pointer `$ref` resolver with cycle detection, versioned `ToolDescriptor` (`format_version="1.0"`), argument validator, and revision diff engine.
  - `chatbot_core/workflow/`: Declarative JSON workflow schema (`format_version="1.0"`) supporting 5 step kinds (`call_operation`, `collect_input`, `confirm_action`, `check_job_status`, `finish`), RFC 6901 JSON Pointer extraction, publish-time static validator, and pure deterministic transition reducer. See [`docs/workflows.md`](docs/workflows.md).
- **`backend/apps/users/` (workspace tenancy):**
  - `Organization`, `User` (email login), `WorkspaceMembership` (`owner`/`admin`/`member`), `IsWorkspaceMember`, and `IsWorkspaceAdmin` permissions enforcing strict workspace isolation. New signups (`POST /auth/signup/`) automatically receive a personal `OWNER` workspace.
- **`backend/apps/integrations/` (spec catalog, grants & SSRF-safe executor):**
  - `ApiIntegration`, immutable SHA-256 `SpecRevision`, `ImportedOperation`, `Assistant`, atomic `AssistantRevision`, `OperationGrant` (`direct` vs `workflow_only`, policies `read`/`write`/`destructive`), server-enforced `OperationConfirmation` (atomic CAS consumption), `OperationAttempt` audit log, `ssrf_guard`, and `executor_service` with secret redaction and upstream `Idempotency-Key` headers.
- **`backend/apps/conversations/` (runtime, ASGI SSE & workflow runner):**
  - `WorkflowRevision` (with REST list/validate/publish API), `Conversation`, `ConversationTurn` (atomic `UNIQUE(conversation, client_turn_id)` deduplication), `WorkflowRun` (optimistic CAS claims released before every outbound HTTP call), `OpenAIProviderAdapter` (OpenAI & OpenRouter compatible with per-request overrides), ASGI async SSE streaming (`EventStreamRenderer`), and `/api/v1/` + `/v1/chat/completions` endpoints.

## Quickstart (local development)

### 1. Backend setup, migrations & demo seed

Install [`uv`](https://docs.astral.sh/uv/) if you don't already have it, then sync dependencies and initialize the database:

```bash
cd backend
cp .env.example .env
uv sync
uv run python manage.py migrate
uv run python manage.py seed_dev_workspace
```

`seed_dev_workspace` is idempotent and creates:
- Local dev superuser: `admin@chatbotify.local` / `admin123`
- Demo workspace: `Demo Workspace`
- Demo integration (`Acme Analytics Demo API`), published assistant (`Acme Analytics Assistant`), and 6-step workflow (`demo_create_report_v1`).

Start the ASGI server with Uvicorn so incremental SSE streaming works cleanly:

```bash
uv run uvicorn core.asgi:application --host 0.0.0.0 --port 8000 --lifespan off
```

Readiness checks:
- `GET http://localhost:8000/healthcheck/` -> `200 OK` with `{"status": "OK"}`
- `GET http://localhost:8000/docs/` -> Swagger UI (requires a staff/admin session via `/admin/`)
- `GET http://localhost:8000/docs/?format=openapi` -> Machine-readable OpenAPI schema

### 2. Frontend setup (Next.js workbench)

```bash
cd frontend
cp .env.local.example .env.local
npm install
npm run dev
```

Open http://localhost:3000:
- `/login` or `/signup` — JWT authentication (signing up auto-provisions a personal `OWNER` workspace)
- `/` — Chat & multi-step Workflow workbench with live SSE event inspector and memory-only upstream/LLM headers
- `/specs` — Register integrations, import OpenAPI 3.0/3.1 or Swagger 2.0 specs, preview breaking diffs, inspect schemas
- `/config` — Configure system prompts, model settings, operation grants, and validate/publish declarative workflows
- `/health` — Live backend health check

### Environment variables

See [`backend/.env.example`](backend/.env.example) for the complete annotated list:

| Variable | Required | Default | Purpose |
|---|---|---|---|
| `SECRET_KEY` | Yes | — | Django secret key |
| `DEBUG` | No | `False` | Django debug mode |
| `ALLOWED_HOSTS` | No | `*` | Comma-separated allowed Django hosts |
| `CORS_ALLOW_ALL_ORIGINS` | No | `DEBUG` | Allow any CORS origin (defaults to `DEBUG`; set `False` in production and rely on `FRONTEND_URL`) |
| `DATABASE_URL` | Yes | `sqlite:///db.sqlite3` | SQLite (dev) or PostgreSQL (`postgres://...`) |
| `FRONTEND_URL` | Yes | `http://localhost:3000` | Allowed frontend CORS/CSRF origin |
| `BACKEND_URL` | Yes | `http://localhost:8000` | Public backend base URL |
| `OPENAI_API_KEY` | Optional | `""` | OpenAI or OpenRouter API key for direct-tool chat turns (never persisted or logged) |
| `OPENAI_BASE_URL` | Optional | `""` | Custom OpenAI-compatible base URL (e.g., `https://openrouter.ai/api/v1`) |
| `OPENAI_DEFAULT_MODEL` | Optional | `gpt-4o-mini` | Default model if not overridden on `AssistantRevision` or request |
| `CHATBOT_ALLOWED_PROVIDER_BASE_URLS` | Optional | `https://api.openai.com/v1,https://openrouter.ai/api/v1` | Allowlist for per-request `X-Provider-Base-Url` header overrides |
| `CHATBOT_ALLOWED_INTERNAL_ORIGINS` | Optional | `""` | Comma-separated internal origins explicitly allowlisted past SSRF private-IP checks |
| `CHATBOT_SPEC_FETCH_TIMEOUT_SECONDS` | Optional | `5,10` | Connect,read timeout (seconds) for remote OpenAPI spec fetches |
| `CHATBOT_UPSTREAM_TIMEOUT_SECONDS` | Optional | `5,15` | Connect,read timeout (seconds) for upstream API calls |
| `CHATBOT_UPSTREAM_MAX_RESPONSE_BYTES` | Optional | `2097152` | Max upstream response body size (2 MiB) |
| `CHATBOT_CONFIRMATION_TTL_SECONDS` | Optional | `300` | Server-side confirmation token TTL (seconds) |
| `CHATBOT_WORKFLOW_POLL_BASE_SECONDS` | Optional | `2` | Initial exponential backoff for `status-check` polling |
| `CHATBOT_WORKFLOW_POLL_MAX_SECONDS` | Optional | `60` | Maximum backoff interval between polls |
| `CHATBOT_WORKFLOW_MAX_POLL_WINDOW_SECONDS` | Optional | `1800` | Maximum elapsed polling window before failing a queued run |

## Supported OpenAPI 3.0, 3.1 & Swagger 2.0 subset

- **OpenAPI 3.0 & 3.1:** Full parsing of `3.0.x` and `3.1.x` documents in JSON, YAML (`CSafeLoader` with `SafeLoader` fallback), static Swagger UI HTML (`url` or inline `spec`), or SSRF-validated remote URL (max 2 MB, max nesting depth 32, redirects disabled). Includes local JSON Pointer `#/...` `$ref` resolution with cycle detection, path/operation parameter merging, grouped `path`/`query`/`body` schemas (`application/json`), automatic stripping of auth headers from model-facing schemas, and deterministic collision-safe `public_name` generation.
- **Swagger 2.0 auto-conversion:** Swagger 2.0 (`"swagger": "2.0"`) documents are automatically converted to OpenAPI 3.0.3 during `POST /api/v1/integrations/{id}/import-spec/` (`convert_swagger2=true` by default; pass `convert_swagger2=false` to enforce strict OpenAPI 3.x only). In pure `chatbot_core`, Swagger 2.0 conversion is opt-in via `ImportInput(..., convert_swagger2=True)`.
- **Per-operation unsupported reasons:** Operations with external `$ref` targets, recursive/cyclic schemas, non-JSON/multipart request bodies, or unsupported parameter locations are stored with `support_status="unsupported"` and an explicit `support_reason` without blocking valid operations in the same spec. Unsupported operations cannot be granted or executed.

## API contract

All `/api/v1/` endpoints require authentication (`Authorization: Bearer <jwt>`).

### Request-scoped secret & provider headers (never persisted or logged)

- `X-Upstream-Authorization: Bearer <token>` — Optional caller upstream bearer token forwarded only to the integration's approved `upstream_origin` and never sent to the LLM provider.
- `X-Provider-Api-Key: <key>` — Optional request-scoped OpenAI/OpenRouter API key used in memory for the current turn only.
- `X-Provider-Base-Url: <url>` — Optional request-scoped provider base URL override (must match `CHATBOT_ALLOWED_PROVIDER_BASE_URLS`, e.g., `https://openrouter.ai/api/v1`).
- `X-Provider-Model: <model>` — Optional request-scoped model override (e.g., `openai/gpt-4o`, `openai/gpt-5`, or any OpenRouter model slug).

### Endpoints

| Method | Path | Auth | Description |
|---|---|---|---|
| `GET` | `/healthcheck/` | Public | Liveness probe (`{"status": "OK"}`) |
| `POST` | `/auth/signup/` | Public | Register a user, auto-provision a personal `OWNER` workspace, return JWTs + `workspace_id` |
| `POST` | `/auth/token/` | Public | Log in and obtain JWT access/refresh tokens |
| `POST` | `/auth/token/refresh/` | Public | Refresh JWT access token |
| `GET/POST` | `/api/v1/integrations/` | Member / Admin | List or register workspace-scoped API integrations |
| `POST` | `/api/v1/integrations/{id}/import-spec/` | Admin | Import OpenAPI 3.0/3.1 or Swagger 2.0 spec with SHA-256 deduplication and diff preview |
| `GET` | `/api/v1/integrations/{id}/operations/` | Member | List paginated `ImportedOperation` descriptors on the active spec revision |
| `GET/POST` | `/api/v1/integrations/assistants/` | Member | List or create workspace-scoped assistants |
| `GET` | `/api/v1/integrations/assistants/{id}/` | Member | Retrieve assistant detail, active revision, grants, and published workflows |
| `POST` | `/api/v1/integrations/assistants/{id}/publish/` | Admin | Atomically publish a new `AssistantRevision` with validated `OperationGrant`s |
| `GET/POST` | `/api/v1/assistants/{id}/workflows/` | Member / Admin | List published `WorkflowRevision`s or validate & publish a new workflow revision (see [`docs/workflows.md`](docs/workflows.md)) |
| `POST` | `/api/v1/assistants/{id}/workflows/validate/` | Member | Dry-run static schema and grant validation for a workflow definition |
| `POST` | `/api/v1/integrations/confirmations/` | Member | Create a pending server-enforced `OperationConfirmation` |
| `GET/POST` | `/api/v1/conversations/` | Member | List caller's conversations or create a conversation pinned to an assistant's active revision |
| `GET` | `/api/v1/conversations/{id}/` | Owner + Member | Reload full turn history, active/latest workflow run, pending prompt, and pending confirmation |
| `POST` | `/api/v1/conversations/{id}/turns/` | Owner + Member | Deduplicated turn execution (`client_turn_id`). Returns JSON or ASGI SSE (`Accept: text/event-stream` or `?stream=true`) |
| `GET` | `/api/v1/workflow-runs/{id}/` | Owner + Member | Inspect persisted workflow run state, step, job ID, and result/error data |
| `POST` | `/api/v1/workflow-runs/{id}/status-check/` | Owner + Member | Poll upstream status for a `QUEUED` run with exponential backoff (`{"force": true}` bypasses backoff) |
| `POST` | `/v1/chat/completions` | JWT | Thin OpenAI-compatible text adapter (JSON or SSE; bound strictly to server-granted `DIRECT` tools) |

### SSE event taxonomy (`POST /api/v1/conversations/{id}/turns/`)

Each frame is emitted as `event: <type>\ndata: <json>\n\n`:

- `message.delta` — incremental assistant text (`{"type": "message.delta", "content": "..."}`)
- `tool.called` / `tool.result` — direct-chat granted tool invocation and sanitized outcome
- `workflow.step_completed` — completed intermediate workflow step
- `workflow.input_required` — structured input prompt with selectable `fields` and `options`
- `workflow.confirmation_required` — server-created `confirmation_id`, `expires_at`, and `target_summary`
- `workflow.queued` — asynchronous upstream job accepted (`run_id`, `job_id`, `next_check_after`); ends the turn immediately
- `workflow.completed` / `workflow.failed` / `workflow.unknown_outcome` — terminal or ambiguous-timeout recovery events
- `error` — structured error (including `code: "UPSTREAM_AUTH_REQUIRED"` on HTTP 401/403 while preserving workflow state)
- `turn.completed` — final turn envelope (`turn_id`, `client_turn_id`, `execution_status`)

## Demo fixtures & standalone `chatbot_core` CLI replay

Portable demo fixtures live under `backend/fixtures/portable/`:

- `demo_analytics_openapi_31.json` — Acme Analytics demo OpenAPI 3.1 spec
- `expected_demo_analytics_descriptors_v1.json` — golden `ToolDescriptor` output
- `demo_report_workflow_v1.json` — 6-step report creation workflow definition
- `demo_workflow_golden_trace.json` — deterministic step-by-step golden trace

Run the pure `chatbot_core` CLIs without Django (`DJANGO_SETTINGS_MODULE` unset):

```bash
cd backend
uv run python -m chatbot_core.importer.parser fixtures/portable/demo_analytics_openapi_31.json
uv run python -m chatbot_core.workflow.reducer \
  fixtures/portable/demo_report_workflow_v1.json \
  fixtures/portable/demo_workflow_golden_trace.json
```

## Deploy

The backend Docker deployment and Cloudflare frontend deployment are independent:

```bash
cd backend
cp .env.example .env
# Configure backend/.env (PostgreSQL DATABASE_URL, SECRET_KEY, OPENAI_API_KEY, FRONTEND_URL), then:
./start.sh
```

See [deployment.md](deployment.md) for release procedures, verification, updates, and rollback, [`backend/README.md`](backend/README.md) for backend developer workflows, and [`docs/workflows.md`](docs/workflows.md) for authoring declarative workflows.
