# Chatbotify

Self-hostable, workspace-isolated OpenAPI tool and declarative multi-step workflow chatbot backend built on Django 4.2, Django REST Framework, and ASGI (`uvicorn`).

Point Chatbotify at any OpenAPI 3.0, OpenAPI 3.1, or Swagger 2.0 specification, grant specific operations to an assistant, optionally author deterministic JSON workflows, and stream turns over ASGI Server-Sent Events (SSE) or an OpenAI-compatible `/v1/chat/completions` endpoint.

## Architecture overview

The backend splits framework-free domain logic from Django persistence and HTTP delivery:

- **`chatbot_core/` (zero Django imports, portable):**
  - `chatbot_core/importer/`: OpenAPI 3.0 & 3.1 JSON/YAML/Swagger UI HTML parser (`CSafeLoader` with `SafeLoader` fallback), opt-in Swagger 2.0 to OpenAPI 3.0.3 converter, local JSON Pointer `$ref` resolver with cycle detection, versioned `ToolDescriptor` (`format_version="1.0"`), argument validator, and revision diff engine.
  - `chatbot_core/workflow/`: Declarative JSON workflow schema (`format_version="1.0"`) supporting 5 step kinds (`call_operation`, `collect_input`, `confirm_action`, `check_job_status`, `finish`), RFC 6901 JSON Pointer extraction, publish-time static validator, and pure deterministic transition reducer. See [`docs/workflows.md`](docs/workflows.md).
- **`apps/users/` & `apps/authentications/` (workspace tenancy & JWT auth):**
  - `Organization`, `User` (email login), `WorkspaceMembership` (`owner`/`admin`/`member`), `IsWorkspaceMember`, and `IsWorkspaceAdmin` permissions enforcing strict workspace isolation. New signups (`POST /auth/signup/`) enforce Django password validators and automatically provision a personal `OWNER` workspace.
- **`apps/integrations/` (spec catalog, grants & SSRF-safe executor):**
  - `ApiIntegration`, immutable SHA-256 `SpecRevision`, `ImportedOperation`, `Assistant`, atomic `AssistantRevision`, `OperationGrant` (`direct` vs `workflow_only`, policies `read`/`write`/`destructive`), server-enforced `OperationConfirmation` (atomic CAS consumption), `OperationAttempt` audit log, `ssrf_guard`, and `executor_service` with secret redaction and upstream `Idempotency-Key` headers.
- **`apps/conversations/` (runtime, ASGI SSE & workflow runner):**
  - `WorkflowRevision` (list/validate/publish REST API), `Conversation`, `ConversationTurn` (atomic `UNIQUE(conversation, client_turn_id)` deduplication), `WorkflowRun` (optimistic CAS claims released before outbound HTTP calls), `OpenAIProviderAdapter` (OpenAI & OpenRouter compatible with per-request overrides), ASGI async SSE streaming (`EventStreamRenderer`), and `/api/v1/` + `/v1/chat/completions` endpoints.

## Quickstart

### Option 1: Local development (`uv`)

Install [`uv`](https://docs.astral.sh/uv/), sync dependencies, migrate, and seed the demo workspace:

```bash
cp .env.example .env
uv sync
uv run python manage.py migrate
uv run python manage.py seed_dev_workspace
uv run uvicorn core.asgi:application --host 0.0.0.0 --port 8000 --lifespan off
```

`seed_dev_workspace` is idempotent and creates:
- Local dev superuser: `admin@chatbotify.local` / `admin123`
- Demo workspace (`Demo Workspace`), integration (`Acme Analytics Demo API`), published assistant (`Acme Analytics Assistant`), and 6-step workflow (`demo_create_report_v1`).

### Option 2: Docker Compose (PostgreSQL + Redis + ASGI + Celery)

```bash
cp .env.example .env
# Edit .env: set SECRET_KEY, POSTGRES_PASSWORD, ALLOWED_HOSTS, FRONTEND_URL, BACKEND_URL
./start.sh
```

Readiness checks:
- `GET http://127.0.0.1:8000/healthcheck/` -> `200 OK` with `{"status": "OK"}`
- `GET http://127.0.0.1:8000/docs/` -> Swagger UI (requires a staff/admin session via `/admin/`)
- `GET http://127.0.0.1:8000/docs/?format=openapi` -> Machine-readable OpenAPI schema

See [`deployment.md`](deployment.md) for production HTTPS/TLS, external PostgreSQL, updates, and rollback procedures.

## Environment variables

See [`.env.example`](.env.example) for the complete annotated reference:

| Variable | Required | Default | Purpose |
|---|---|---|---|
| `SECRET_KEY` | Yes | — | Django secret key (use a 50+ char random value in production) |
| `DEBUG` | No | `False` | Django debug mode |
| `ALLOWED_HOSTS` | No | `localhost,127.0.0.1` | Comma-separated allowed Django hostnames |
| `DATABASE_URL` | Yes | `sqlite:///db.sqlite3` | SQLite (local dev) or PostgreSQL (`postgres://...`) |
| `FRONTEND_URL` | Yes | `http://localhost:3000` | Primary allowed CORS/CSRF client origin |
| `BACKEND_URL` | Yes | `http://localhost:8000` | Public backend base URL |
| `CORS_ALLOW_ALL_ORIGINS` | No | `DEBUG` | Allow any CORS origin (`False` by default in production) |
| `CORS_ALLOWED_ORIGINS` | No | `""` | Additional comma-separated allowed CORS origins |
| `CSRF_TRUSTED_ORIGINS` | No | `""` | Additional comma-separated trusted CSRF origins |
| `SESSION_COOKIE_SECURE` | No | `not DEBUG` | Require HTTPS for session cookies |
| `CSRF_COOKIE_SECURE` | No | `not DEBUG` | Require HTTPS for CSRF cookies |
| `SECURE_SSL_REDIRECT` | No | `not DEBUG` | Redirect HTTP to HTTPS (`/healthcheck/` is exempt) |
| `SECURE_HSTS_SECONDS` | No | `0` (`DEBUG`) / `31536000` | HTTP Strict Transport Security max-age |
| `REDIS_CACHE_URL` | No | `""` | Redis cache URL for shared DRF throttling (falls back to in-memory cache) |
| `DRF_THROTTLE_ANON_RATE` | No | `60/min` | Anonymous request rate limit |
| `DRF_THROTTLE_USER_RATE` | No | `300/min` | Authenticated request rate limit |
| `DRF_THROTTLE_AUTH_RATE` | No | `20/min` | Auth endpoint rate limit (`/auth/token/`, `/auth/signup/`, `/auth/token/refresh/`) |
| `OPENAI_API_KEY` | No | `""` | OpenAI or OpenRouter API key for direct-tool turns (never persisted or logged) |
| `OPENAI_BASE_URL` | No | `""` | Custom OpenAI-compatible base URL (e.g., `https://openrouter.ai/api/v1`) |
| `OPENAI_DEFAULT_MODEL` | No | `gpt-4o-mini` | Default model when not overridden on `AssistantRevision` or request |
| `CHATBOT_ALLOWED_PROVIDER_BASE_URLS` | No | `https://api.openai.com/v1,https://openrouter.ai/api/v1` | Allowlist for per-request `X-Provider-Base-Url` overrides |
| `CHATBOT_ALLOWED_INTERNAL_ORIGINS` | No | `""` | Comma-separated internal origins explicitly allowlisted past SSRF private-IP checks |
| `CHATBOT_SPEC_FETCH_TIMEOUT_SECONDS` | No | `5,10` | Connect,read timeout (seconds) for remote OpenAPI spec fetches |
| `CHATBOT_UPSTREAM_TIMEOUT_SECONDS` | No | `5,15` | Connect,read timeout (seconds) for upstream API calls |
| `CHATBOT_UPSTREAM_MAX_RESPONSE_BYTES` | No | `2097152` | Max upstream response body size (2 MiB) |
| `CHATBOT_CONFIRMATION_TTL_SECONDS` | No | `300` | Server-side confirmation token TTL (seconds) |
| `CHATBOT_WORKFLOW_POLL_BASE_SECONDS` | No | `2` | Initial exponential backoff for `status-check` polling |
| `CHATBOT_WORKFLOW_POLL_MAX_SECONDS` | No | `60` | Maximum backoff interval between polls |
| `CHATBOT_WORKFLOW_MAX_POLL_WINDOW_SECONDS` | No | `1800` | Maximum elapsed polling window before failing a queued run |

## API & request-scoped headers

All `/api/v1/` endpoints require authentication (`Authorization: Bearer <jwt>`).

Request-scoped headers are kept in memory for the active request only and are never persisted or logged:
- `X-Upstream-Authorization: Bearer <token>` — Forwarded only to the integration's approved `upstream_origin` and never sent to the LLM provider.
- `X-Provider-Api-Key: <key>` — Optional request-scoped OpenAI/OpenRouter API key.
- `X-Provider-Base-Url: <url>` — Optional provider base URL override (validated against `CHATBOT_ALLOWED_PROVIDER_BASE_URLS`).
- `X-Provider-Model: <model>` — Optional model slug override.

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

## Standalone `chatbot_core` CLI replay

Portable demo fixtures live under `fixtures/portable/` and run without Django:

```bash
uv run python -m chatbot_core.importer.parser fixtures/portable/demo_analytics_openapi_31.json
uv run python -m chatbot_core.workflow.reducer \
  fixtures/portable/demo_report_workflow_v1.json \
  fixtures/portable/demo_workflow_golden_trace.json
```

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

## Documentation & community

- [`deployment.md`](deployment.md) — Docker Compose deployment, HTTPS hardening, updates, and rollback
- [`docs/workflows.md`](docs/workflows.md) — Declarative workflow JSON schema reference
- [`CONTRIBUTING.md`](CONTRIBUTING.md) — Contribution workflow and required checks
- [`SECURITY.md`](SECURITY.md) — Security architecture and vulnerability reporting
- [`LICENSE`](LICENSE) — MIT License
