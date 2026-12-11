#!/usr/bin/env bash

set -Eeuo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")"

if [[ ! -f .env ]]; then
    echo "Missing backend/.env. Copy .env.example to .env and configure it first." >&2
    exit 1
fi

if ! command -v docker >/dev/null 2>&1; then
    echo "Docker is not installed or not on PATH." >&2
    exit 1
fi

# Guard against deploying production mode with placeholder secrets.
debug_val="$(grep -E '^DEBUG=' .env | tail -n 1 | cut -d'=' -f2- | tr '[:upper:]' '[:lower:]' || true)"
secret_val="$(grep -E '^SECRET_KEY=' .env | tail -n 1 | cut -d'=' -f2- || true)"
if [[ "${debug_val}" == "false" || "${debug_val}" == "0" ]]; then
    if [[ -z "${secret_val}" || "${secret_val}" == "change-me" ]]; then
        echo "Refusing to start with DEBUG=False and placeholder SECRET_KEY in backend/.env." >&2
        exit 1
    fi
fi

# Optional: pass --pull to fast-forward the checkout before building.
if [[ "${1:-}" == "--pull" ]]; then
    git pull --ff-only
fi

docker compose build
docker compose up -d --wait db redis
docker compose run --rm backend python manage.py migrate --noinput
docker compose run --rm backend python manage.py collectstatic --noinput
docker compose up -d --wait backend
docker compose up -d celery-worker celery-beat

docker compose ps
