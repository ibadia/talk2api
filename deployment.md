# Docker Deployment Guide

The backend ships with a self-contained Docker Compose stack in `backend/docker-compose.yml` and a hardened non-root image in `backend/Dockerfile`.

## Services

`backend/docker-compose.yml` runs:

- **`backend`** — Django 4.2 + DRF + ASGI (`uvicorn`), bound by default to `127.0.0.1:8000` (put TLS termination / reverse proxy in front of it).
- **`db`** — PostgreSQL 16 (`postgres:16-alpine`), internal Docker network only, persisted in `postgres_data`.
- **`redis`** — Redis 7 (`redis:7-alpine`), internal Docker network only, persisted in `redis_data` (used for Celery broker/backend and DRF throttling cache).
- **`celery-worker`** — Celery worker pool (`-c 4`).
- **`celery-beat`** — Celery beat scheduler (`django-celery-beat`).

Neither PostgreSQL nor Redis publishes host ports by default.

## Prerequisites

- Docker Engine and the Docker Compose v2 plugin (`docker compose version`)
- A TLS-terminating reverse proxy (Caddy, Nginx, Traefik, Cloudflare Tunnel, or a cloud load balancer) forwarding `X-Forwarded-Proto: https` to `127.0.0.1:8000`

## First deployment

```bash
git clone <repository-url>
cd <repository>/backend
cp .env.example .env
```

Generate a strong `SECRET_KEY`:

```bash
python3 -c "import secrets; print(secrets.token_urlsafe(64))"
```

Configure `backend/.env` for production:

```dotenv
SECRET_KEY=<generated-64-byte-secret>
DEBUG=False
ALLOWED_HOSTS=api.example.com
CORS_ALLOW_ALL_ORIGINS=False
FRONTEND_URL=https://app.example.com
BACKEND_URL=https://api.example.com
POSTGRES_DB=chatbotify
POSTGRES_USER=chatbotify
POSTGRES_PASSWORD=<strong-db-password>
```

When `DEBUG=False`, Django automatically enables:
- `SESSION_COOKIE_SECURE=True`
- `CSRF_COOKIE_SECURE=True`
- `SECURE_SSL_REDIRECT=True` (with `/healthcheck/` exempt so local/LB health probes succeed over HTTP)
- `SECURE_HSTS_SECONDS=31536000` and `SECURE_HSTS_INCLUDE_SUBDOMAINS=True`
- `SECURE_CONTENT_TYPE_NOSNIFF=True` and `X_FRAME_OPTIONS="DENY"`

> **Local HTTP-only Docker testing:** If you are testing `DEBUG=False` locally without HTTPS termination, set `SECURE_SSL_REDIRECT=False`, `SESSION_COOKIE_SECURE=False`, `CSRF_COOKIE_SECURE=False`, and `SECURE_HSTS_SECONDS=0` in `backend/.env`.

> **External managed PostgreSQL:** Set `DOCKER_DATABASE_URL=postgres://<user>:<password>@<host>:5432/<db>` in `backend/.env` to point the Docker services at an external database instead of the bundled `db` container.

Start the stack:

```bash
./start.sh
```

`start.sh`:
1. verifies `backend/.env` exists and refuses to deploy `DEBUG=False` with a placeholder `SECRET_KEY`;
2. optionally pulls updates when invoked as `./start.sh --pull`;
3. builds the non-root backend image;
4. starts `db` and `redis` and waits until both pass health checks;
5. runs `manage.py migrate --noinput` and `manage.py collectstatic --noinput`;
6. starts `backend` (waiting for its `/healthcheck/` health check), `celery-worker`, and `celery-beat`.

## Verification

```bash
docker compose ps
curl --fail --show-error http://127.0.0.1:8000/healthcheck/
```

Expected response:

```json
{"status":"OK"}
```

Run Django's production deployment check inside the container:

```bash
docker compose exec backend python manage.py check --deploy
```

Create an initial superuser (for `/admin/` and `/docs/`):

```bash
docker compose exec backend python manage.py createsuperuser
```

Review logs:

```bash
docker compose logs --since 10m backend celery-worker celery-beat db redis
```

## Updates and rollback

Update from `backend/`:

```bash
git checkout <release-branch-or-tag>
./start.sh --pull
```

To roll back:
1. restore your pre-deployment PostgreSQL backup if migrations are incompatible;
2. check out the previous release tag;
3. run `./start.sh`;
4. re-run the verification checks above.

Do not run `docker compose down -v` unless deleting all persisted PostgreSQL and Redis volumes is intentional.
