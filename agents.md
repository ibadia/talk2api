# Agent Instructions

Run backend checks from `backend/`:
- `.venv/bin/python -m pytest --cov=apps.integrations --cov=apps.conversations --cov=chatbot_core --cov-fail-under=90`
- `.venv/bin/ruff check . && .venv/bin/black --check .`
- `.venv/bin/python manage.py check`

Keep work synchronous when it reliably finishes within 20–30s; otherwise use an idempotent Celery task returning `202` + status polling.
