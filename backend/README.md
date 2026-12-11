# Chatbotify Django Backend

Self-hostable OpenAPI tool and declarative workflow chatbot backend built on Django 4.2 + Django REST Framework + ASGI (`uvicorn`).

## What's included

- **Pure portable core** (`chatbot_core/`): zero Django imports; OpenAPI 3.0/3.1 + opt-in Swagger 2.0 importer & diff engine (`chatbot_core/importer/`) and declarative 5-step workflow static validator + deterministic reducer (`chatbot_core/workflow/`).
- **Integrations** (`apps/integrations`): workspace-owned `ApiIntegration`, immutable SHA-256 `SpecRevision`, `ImportedOperation`, `Assistant`, atomic `AssistantRevision` publishing, `OperationGrant` (`direct` vs `workflow_only`, `read`/`write`/`destructive`), SSRF-guarded `HttpExecutorService`, server-enforced `OperationConfirmation` (CAS), and redacted `OperationAttempt` audit log.
- **Conversations & Workflows** (`apps/conversations`): `WorkflowRevision` (list/validate/publish REST API), `Conversation`, `ConversationTurn` (atomic `client_turn_id` dedup), `WorkflowRun` (optimistic CAS step claims), `OpenAIProviderAdapter` (OpenAI & OpenRouter support with per-request provider overrides), ASGI async SSE streaming (`EventStreamRenderer`), status-check polling with backoff, and thin `/v1/chat/completions` adapter.
- **Auth & Workspace Tenancy** (`apps/authentications`, `apps/users`): rate-limited JWT signup (with Django password validation and automatic personal `OWNER` workspace provisioning), login, refresh, password change, custom `User` (email login), `Organization`, `WorkspaceMembership`, `IsWorkspaceMember`, and `IsWorkspaceAdmin`.
- **Swagger/OpenAPI** docs at `/docs/` (via `drf-yasg`, admin-protected).
- **Celery** wiring (`core/celery.py`) and admin-protected `apps/jobs` verification endpoints (optional; Redis not required for local HTTP API or tests).
- **App scaffold** (`conf/app_template`) and shared `utils/` helpers.

## Prerequisites

- **[`uv`](https://docs.astral.sh/uv/)** (manages Python 3.12 and `.venv` from `pyproject.toml` + `uv.lock`)
- **Python 3.11+** (verified on Python 3.12)
- **PostgreSQL** for staging/production (SQLite works out of the box for local dev/tests)
- **Redis** (optional locally; used in Docker Compose for Celery and shared rate-limit cache)

## Getting started

```bash
cp .env.example .env
uv sync
uv run python manage.py migrate
uv run python manage.py seed_dev_workspace
uv run uvicorn core.asgi:application --host 0.0.0.0 --port 8000 --lifespan off
```

Readiness checks:
- `GET http://127.0.0.1:8000/healthcheck/` -> `{"status": "OK"}`
- `GET http://127.0.0.1:8000/docs/` -> Swagger UI (requires admin session via `/admin/`)

## Key endpoints

| Method | Path | Auth | Description |
|--------|------|------|-------------|
| `GET` | `/healthcheck/` | Public | Liveness probe (`{"status": "OK"}`) |
| `POST` | `/auth/signup/` | Public (throttled) | Register a user, auto-provision personal `OWNER` workspace, return JWTs + `workspace_id` |
| `POST` | `/auth/token/` | Public (throttled) | Log in, returns JWT tokens |
| `POST` | `/auth/token/refresh/` | Public (throttled) | Refresh access token |
| `POST` | `/auth/change-password/` | JWT | Change password (verifies `current_password` and password strength) |
| `GET/POST` | `/api/admin/users/` | Staff | List/create users |
| `GET/POST` | `/api/admin/organizations/` | Staff | List/create workspaces |
| `POST` | `/api/jobs/trigger/` | Staff | Enqueue a smoke-test Celery task (`202`) |
| `GET` | `/api/jobs/{task_id}/` | Staff | Inspect Celery task status/result |
| `GET/POST` | `/api/v1/integrations/` | Workspace member/admin | List or register workspace API integrations |
| `POST` | `/api/v1/integrations/{id}/import-spec/` | Workspace admin | Import OpenAPI 3.0/3.1 or Swagger 2.0 JSON, YAML, Swagger HTML, or remote URL |
| `GET` | `/api/v1/integrations/{id}/operations/` | Workspace member | List paginated imported operations |
| `GET/POST` | `/api/v1/integrations/assistants/` | Workspace member | List or create workspace assistants |
| `GET/POST` | `/api/v1/integrations/assistants/{id}/` | Workspace member | Retrieve assistant detail, active revision, grants, and workflows |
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
| — | `/admin/` | Staff | Django Admin |

## Testing, linting, formatting

```bash
uv run python manage.py check
uv run python manage.py makemigrations --check --dry-run
uv run python -m pytest -vv --cov=apps.integrations --cov=apps.conversations --cov=chatbot_core --cov-fail-under=90
uv run ruff check .
uv run black --check .
```

## Project layout

```
chatbot_core/        # Framework-free OpenAPI importer & workflow reducer
fixtures/portable/   # Demo Acme Analytics OpenAPI 3.1 & workflow golden fixtures
apps/
  authentications/   # Rate-limited JWT auth endpoints & signup workspace auto-provisioning
  conversations/     # Conversations, workflow REST API, ASGI SSE turns, workflow runner, OpenAI adapter
  integrations/      # OpenAPI specs, assistant revisions, grants, SSRF executor, confirmations
  jobs/              # Admin-only Celery job smoke-test endpoints
  users/             # User, Organization, WorkspaceMembership & workspace permissions
conf/app_template/   # Scaffold for new apps
core/                # settings, urls, wsgi/asgi, celery, contract tests
utils/               # Shared helpers (response, pagination, db, redis locker, etc.)
```
