# Chatbotify Django Backend

Self-hostable OpenAPI tool and declarative workflow chatbot backend built on Django 4.2 + Django REST Framework + ASGI (`uvicorn`).

## What's included

- **Pure portable core** (`chatbot_core/`): zero Django imports; OpenAPI 3.0/3.1 + opt-in Swagger 2.0 importer & diff engine (`chatbot_core/importer/`) and declarative 5-step workflow static validator + deterministic reducer (`chatbot_core/workflow/`).
- **Integrations** (`apps/integrations`): workspace-owned `ApiIntegration`, immutable SHA-256 `SpecRevision`, `ImportedOperation`, `Assistant`, atomic `AssistantRevision` publishing, `OperationGrant` (`direct` vs `workflow_only`, `read`/`write`/`destructive`), SSRF-guarded `HttpExecutorService`, server-enforced `OperationConfirmation` (CAS), and redacted `OperationAttempt` audit log.
- **Conversations & Workflows** (`apps/conversations`): `WorkflowRevision` (list/validate/publish REST API), `Conversation`, `ConversationTurn` (atomic `client_turn_id` dedup), `WorkflowRun` (optimistic CAS step claims), `OpenAIProviderAdapter` (OpenAI & OpenRouter support with per-request provider overrides), ASGI async SSE streaming (`EventStreamRenderer`), status-check polling with backoff, and thin `/v1/chat/completions` adapter.
- **Auth & Workspace Tenancy** (`apps/authentications`, `apps/users`): JWT signup (with automatic personal `OWNER` workspace provisioning), login, refresh, password management, custom `User` (email login), `Organization`, `WorkspaceMembership`, `IsWorkspaceMember`, and `IsWorkspaceAdmin`.
- **Swagger/OpenAPI** docs at `/docs/` (via `drf-yasg`, admin-protected).
- **Celery** wiring (`core/celery.py`) and sample `apps/jobs` module (optional; Redis not required for HTTP API or tests).
- **App scaffold** (`conf/app_template`) and shared `utils/` helpers.

## Prerequisites

- **[`uv`](https://docs.astral.sh/uv/)** (manages Python 3.12 and the `.venv` virtual environment from `pyproject.toml` + `uv.lock`)
- **Python 3.11+** (verified on Python 3.12)
- **PostgreSQL** for staging/production (SQLite works out of the box for local dev/tests)
- (Optional) **Redis** — only needed if running Celery workers/beat

## Getting started

### 1. Sync dependencies with `uv`

```bash
uv sync
```

### 2. Configure environment variables

```bash
cp .env.example .env
```

Key optional environment variables (all have safe defaults; see `.env.example` for full comments):

- `ALLOWED_HOSTS` (default `*`), `CORS_ALLOW_ALL_ORIGINS` (defaults to `DEBUG`)
- `OPENAI_API_KEY`, `OPENAI_BASE_URL` (e.g., `https://openrouter.ai/api/v1`), `OPENAI_DEFAULT_MODEL`
- `CHATBOT_ALLOWED_PROVIDER_BASE_URLS` (default `https://api.openai.com/v1,https://openrouter.ai/api/v1`)
- `CHATBOT_ALLOWED_INTERNAL_ORIGINS` (keep empty in production unless targeting an explicitly approved internal host)
- `CHATBOT_SPEC_FETCH_TIMEOUT_SECONDS` (default `5,10`), `CHATBOT_UPSTREAM_TIMEOUT_SECONDS` (default `5,15`)
- `CHATBOT_UPSTREAM_MAX_RESPONSE_BYTES` (default `2097152`)
- `CHATBOT_CONFIRMATION_TTL_SECONDS` (default `300`)
- `CHATBOT_WORKFLOW_POLL_BASE_SECONDS` (`2`), `CHATBOT_WORKFLOW_POLL_MAX_SECONDS` (`60`), `CHATBOT_WORKFLOW_MAX_POLL_WINDOW_SECONDS` (`1800`)

### 3. Migrate & seed the local demo workspace

```bash
uv run python manage.py migrate
uv run python manage.py seed_dev_workspace
```

`seed_dev_workspace` idempotently provisions `admin@chatbotify.local` / `admin123`, `Demo Workspace`, the `Acme Analytics Demo API` integration, `Acme Analytics Assistant`, and the `demo_create_report_v1` workflow.

### 4. Run the ASGI server

Use `uvicorn` so ASGI async SSE streams flush incrementally with zero Django 4.2 synchronous-iterator warnings:

```bash
uv run uvicorn core.asgi:application --host 0.0.0.0 --port 8000 --lifespan off
```

Readiness checks:
- `GET http://127.0.0.1:8000/healthcheck/` -> `{"status": "OK"}`
- `GET http://127.0.0.1:8000/docs/` -> Swagger UI (requires admin session via `/admin/`)

## Key endpoints

| Method | Path | Auth | Description |
|--------|------|------|-------------|
| `GET` | `/healthcheck/` | Public | Liveness probe (`{"status": "OK"}`) |
| `POST` | `/auth/signup/` | Public | Register a user, auto-provision personal `OWNER` workspace, return JWTs + `workspace_id` |
| `POST` | `/auth/token/` | Public | Log in, returns JWT tokens |
| `POST` | `/auth/token/refresh/` | Public | Refresh access token |
| `POST` | `/auth/change-password/` | JWT | Change password |
| `GET/POST` | `/api/admin/users/` | Staff | List/create users |
| `GET/POST` | `/api/admin/organizations/` | Staff | List/create workspaces |
| `GET/POST` | `/api/v1/integrations/` | Workspace member/admin | List or register workspace API integrations |
| `POST` | `/api/v1/integrations/{id}/import-spec/` | Workspace admin | Import OpenAPI 3.0/3.1 or Swagger 2.0 JSON, YAML, Swagger HTML, or remote URL |
| `GET` | `/api/v1/integrations/{id}/operations/` | Workspace member | List paginated imported operations |
| `GET/POST` | `/api/v1/integrations/assistants/` | Workspace member | List or create workspace assistants |
| `GET` | `/api/v1/integrations/assistants/{id}/` | Workspace member | Retrieve assistant detail, active revision, grants, and workflows |
| `POST` | `/api/v1/integrations/assistants/{id}/publish/` | Workspace admin | Atomically publish an `AssistantRevision` with grants |
| `GET/POST` | `/api/v1/assistants/{id}/workflows/` | Workspace member/admin | List published `WorkflowRevision`s or validate & publish a new revision |
| `POST` | `/api/v1/assistants/{id}/workflows/validate/` | Workspace member | Dry-run static schema and grant validation for a workflow definition |
| `POST` | `/api/v1/integrations/confirmations/` | Workspace member | Create a pending server-side `OperationConfirmation` |
| `GET/POST` | `/api/v1/conversations/` | Workspace member | List caller's conversations or create a conversation pinned to an assistant's active revision |
| `GET` | `/api/v1/conversations/{id}/` | Owner + member | Reload conversation history and active workflow state |
| `POST` | `/api/v1/conversations/{id}/turns/` | Owner + member | Deduplicated turn execution (JSON or ASGI SSE via `Accept: text/event-stream` / `?stream=true`) |
| `GET` | `/api/v1/workflow-runs/{id}/` | Owner + member | Retrieve persisted workflow run state |
| `POST` | `/api/v1/workflow-runs/{id}/status-check/` | Owner + member | Poll upstream status for a `QUEUED` run with backoff |
| `POST` | `/v1/chat/completions` | JWT | Thin OpenAI-compatible text adapter (JSON or SSE; server-granted direct tools only) |
| `GET` | `/docs/` | Admin | Swagger UI / OpenAPI schema (`?format=openapi`) |
| — | `/admin/` | Staff | Django Admin (integrations, side-by-side schema/HTTP review, assistants, workflow revisions, runs, redacted attempts) |

### Request-scoped headers (memory-only, never logged or persisted)

- `X-Upstream-Authorization: Bearer <token>` — forwarded only to the integration's approved `upstream_origin` and scrubbed from DB records, audit logs, client errors, and LLM payloads.
- `X-Provider-Api-Key`, `X-Provider-Base-Url`, `X-Provider-Model` — optional request-scoped OpenAI/OpenRouter overrides for chat turns and `/v1/chat/completions`.

See [`../docs/workflows.md`](../docs/workflows.md) for the complete declarative workflow schema reference.

## Supported OpenAPI 3.0, 3.1 & Swagger 2.0 subset

- Supports OpenAPI `3.0.x` and `3.1.x` (JSON, YAML, static Swagger UI HTML, SSRF-validated remote URL), max 2 MB, nesting depth <= 32, local `#/...` `$ref` resolution with cycle detection, grouped `path`/`query`/`body` schemas (`application/json`), and auth-header stripping.
- Automatically converts Swagger 2.0 (`"swagger": "2.0"`) documents to OpenAPI 3.0.3 when `convert_swagger2=true` (enabled by default on `/import-spec/`; opt-in in `chatbot_core`).
- Marks individual operations containing external `$ref`s, recursive schemas, or unsupported media types/parameter locations as `unsupported` with an explicit `support_reason` and blocks them from publish/execution.

## Demo fixtures & standalone CLI replay

Portable demo fixtures live under `fixtures/portable/`:

```bash
# Parse demo Acme Analytics OpenAPI 3.1 spec (zero Django dependency)
uv run python -m chatbot_core.importer.parser fixtures/portable/demo_analytics_openapi_31.json

# Replay the 6-step demo workflow golden trace (zero Django dependency)
uv run python -m chatbot_core.workflow.reducer \
  fixtures/portable/demo_report_workflow_v1.json \
  fixtures/portable/demo_workflow_golden_trace.json
```

## Adding a new app (feature module)

```bash
mkdir apps/my_feature
uv run python manage.py startapp my_feature apps/my_feature --template conf/app_template --extension py
```

1. Add `"apps.my_feature"` to `LOCAL_APPS` in `core/settings.py`.
2. Wire routes in `core/urls.py` inside `api_urlpatterns`.
3. Define models, services, serializers, and thin views; run `uv run python manage.py makemigrations` / `uv run python manage.py migrate`.
4. Add tests under `apps/my_feature/tests/` (<= 5 tests per file, >= 90% coverage per `../AGENTS.md`).

## Testing, linting, formatting

```bash
uv run python manage.py check
uv run python manage.py makemigrations --check --dry-run
uv run pytest -vv --cov=apps --cov=chatbot_core --cov=utils --cov-report=term-missing
uv run ruff check .
uv run black --check chatbot_core apps/integrations apps/conversations apps/users/models.py apps/users/admin.py apps/users/permissions.py apps/users/services/ apps/users/tests/ utils/redis/locker.py core/settings.py core/urls.py
```

## Project layout

```
chatbot_core/        # Framework-free OpenAPI importer & workflow reducer
fixtures/portable/   # Demo Acme Analytics OpenAPI 3.1 & workflow golden fixtures
apps/
  authentications/   # JWT auth endpoints & signup workspace auto-provisioning
  conversations/     # Conversations, workflow REST API, ASGI SSE turns, workflow runner, OpenAI adapter
  integrations/      # OpenAPI specs, assistant revisions, grants, SSRF executor, confirmations
  jobs/              # Sample Celery job endpoints
  users/             # User, Organization, WorkspaceMembership & workspace permissions
conf/app_template/   # Scaffold for new apps
core/                # settings, urls, wsgi/asgi, celery
utils/               # Shared helpers (response, pagination, db, redis locker, etc.)
```
