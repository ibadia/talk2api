# Agent Instructions

Run checks from the repository root:
- `.venv/bin/python -m pytest --cov=apps.integrations --cov=apps.conversations --cov=chatbot_core --cov-fail-under=90`
- `.venv/bin/ruff check . && .venv/bin/black --check .`

Keep work synchronous when it reliably finishes within 20–30s; otherwise use an idempotent Celery task returning `202` + status polling.
