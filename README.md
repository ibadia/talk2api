# Chatbotify

Self-hostable, workspace-isolated OpenAPI tool and declarative multi-step workflow chatbot backend built on Django 4.2, Django REST Framework, and ASGI (`uvicorn`).

Point Chatbotify at any OpenAPI 3.0, OpenAPI 3.1, or Swagger 2.0 specification, grant specific operations to an assistant, optionally author deterministic JSON workflows, and stream turns over ASGI Server-Sent Events (SSE) or an OpenAI-compatible `/v1/chat/completions` endpoint.

## Architecture overview

The backend splits framework-free domain logic from Django persistence and HTTP delivery:

- **`backend/chatbot_core/` (zero Django imports, portable):**
  - `chatbot_core/importer/`: OpenAPI 3.0 & 3.1 JSON/YAML/Swagger UI HTML parser (`CSafeLoader` with `SafeLoader` fallback), opt-in Swagger 2.0 to OpenAPI 3.0.3 converter, local JSON Pointer `$ref` resolver with cycle detection, versioned `ToolDescriptor` (`format_version="1.0"`), argument validator, and revision diff engine.
  - `chatbot_core/workflow/`: Declarative JSON workflow schema (`format_version="1.0"`) supporting 5 step kinds (`call_operation`, `collect_input`, `confirm_action`, `check_job_status`, `finish`), RFC 6901 JSON Pointer extraction, publish-time static validator, and pure deterministic transition reducer. See [`docs/workflows.md`](docs/workflows.md).
- **`backend/apps/users/` & `backend/apps/authentications/` (workspace tenancy & JWT auth):**
  - `Organization`, `User` (email login), `WorkspaceMembership` (`owner`/`admin`/`member`), `IsWorkspaceMember`, and `IsWorkspaceAdmin` permissions enforcing strict workspace isolation. New signups (`POST /auth/signup/`) enforce Django password validators and automatically provision a personal `OWNER` workspace.
- **`backend/apps/integrations/` (spec catalog, grants & SSRF-safe executor):**
  - `ApiIntegration`, immutable SHA-256 `SpecRevision`, `ImportedOperation`, `Assistant`, atomic `AssistantRevision`, `OperationGrant` (`direct` vs `workflow_only`, policies `read`/`write`/`destructive`), server-enforced `OperationConfirmation` (atomic CAS consumption), `OperationAttempt` audit log, `ssrf_guard`, and `executor_service` with secret redaction and upstream `Idempotency-Key` headers.
- **`backend/apps/conversations/` (runtime, ASGI SSE & workflow runner):**
  - `WorkflowRevision` (list/validate/publish REST API), `Conversation`, `ConversationTurn` (atomic `UNIQUE(conversation, client_turn_id)` deduplication), `WorkflowRun` (optimistic CAS claims released before outbound HTTP calls), `OpenAIProviderAdapter` (OpenAI & OpenRouter compatible with per-request overrides), ASGI async SSE streaming (`EventStreamRenderer`), and `/api/v1/` + `/v1/chat/completions` endpoints.

## Quickstart

### Option 1: Local development (`uv`)

Install [`uv`](https://docs.astral.sh/uv/), sync dependencies, migrate, and seed the demo workspace:

```bash
cd backend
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
cd backend
cp .env.example .env
# Edit backend/.env: set SECRET_KEY, POSTGRES_PASSWORD, ALLOWED_HOSTS, FRONTEND_URL, BACKEND_URL
./start.sh
```

Readiness checks:
- `GET http://127.0.0.1:8000/healthcheck/` -> `200 OK` with `{"status": "OK"}`
- `GET http://127.0.0.1:8000/docs/` -> Swagger UI (requires a staff/admin session via `/admin/`)
- `GET http://127.0.0.1:8000/docs/?format=openapi` -> Machine-readable OpenAPI schema

See [`deployment.md`](deployment.md) for production HTTPS/TLS, external PostgreSQL, updates, and rollback procedures.

## Environment variables

See [`backend/.env.example`](backend/.env.example) for the complete annotated reference:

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

See [`backend/README.md`](backend/README.md) for the full endpoint table and developer guide.

## Standalone `chatbot_core` CLI replay

Portable demo fixtures live under `backend/fixtures/portable/` and run without Django:

```bash
cd backend
uv run python -m chatbot_core.importer.parser fixtures/portable/demo_analytics_openapi_31.json
uv run python -m chatbot_core.workflow.reducer \
  fixtures/portable/demo_report_workflow_v1.json \
  fixtures/portable/demo_workflow_golden_trace.json
```

## Documentation & community

- [`backend/README.md`](backend/README.md) — Backend developer workflows, endpoints, and test commands
- [`deployment.md`](deployment.md) — Docker Compose deployment, HTTPS hardening, updates, and rollback
- [`docs/workflows.md`](docs/workflows.md) — Declarative workflow JSON schema reference
- [`CONTRIBUTING.md`](CONTRIBUTING.md) — Contribution workflow and required checks
- [`SECURITY.md`](SECURITY.md) — Security architecture and vulnerability reporting
- [`LICENSE`](LICENSE) — MIT License
