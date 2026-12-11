# Security Policy

## Reporting a Vulnerability

Please **do not** open a public GitHub issue for security vulnerabilities.

Instead, report vulnerabilities privately via GitHub Security Advisories ("Report a vulnerability" in the repository's **Security** tab) or by contacting the maintainer directly. Include:

- A clear description of the vulnerability and affected endpoint/module.
- Reproduction steps or a minimal proof of concept.
- Potential impact and any suggested remediation.

We aim to acknowledge reports within 72 hours and coordinate a fix before public disclosure.

## Built-in Security Controls

Chatbotify enforces the following security invariants by default (verified in CI):

- **Secure-by-default authentication:** DRF enforces `IsAuthenticated` globally; public (`AllowAny`) routes are restricted to an explicitly audited allowlist (`healthcheck/` and JWT auth endpoints). Swagger UI (`/docs/`) and Celery smoke-test endpoints (`/api/jobs/`) require `IsAdminUser`.
- **Workspace isolation:** Every integration, assistant, workflow, conversation, and run is scoped to `WorkspaceMembership` (`owner`/`admin`/`member`).
- **SSRF protection (`apps/integrations/services/ssrf_guard.py`):** Outbound OpenAPI spec fetches and API calls block private, loopback, link-local, multicast, reserved, and unspecified IPv4/IPv6 ranges, embedded URL credentials, plain HTTP (unless explicitly allowlisted via `CHATBOT_ALLOWED_INTERNAL_ORIGINS`), and redirects.
- **Memory-only credentials & audit redaction (`apps/integrations/services/executor_service.py`):** `X-Upstream-Authorization` and `X-Provider-Api-Key` headers are never persisted or logged, and upstream audit records scrub bearer tokens, API keys, cookies, and configured secrets.
- **Server-side confirmation gate:** Mutating/destructive tool calls requiring confirmation use single-use, TTL-bound, argument-digest-checked `OperationConfirmation` tokens consumed atomically.
- **Rate limiting & HTTPS hardening:** DRF rate limits apply to anonymous, authenticated, and auth endpoints; setting `DEBUG=False` automatically enables secure cookies, SSL redirect, HSTS, `X-Content-Type-Options: nosniff`, and `X-Frame-Options: DENY`.
