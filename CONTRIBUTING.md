# Contributing

Thank you for contributing to Chatbotify.

## 1. Discuss significant changes first

- Check existing GitHub issues before starting work.
- Open an issue describing the bug or proposal for larger changes.

## 2. Set up locally

```bash
git clone <repository-url>
cd chatbotify/backend
cp .env.example .env
uv sync
uv run python manage.py migrate
```

Create a topic branch from `main`:

```bash
git switch main
git pull origin main
git switch -c <issue-number>-short-description
```

## 3. Code & quality standards

- Keep framework-free domain logic inside `backend/chatbot_core/` (zero Django/DRF imports).
- Keep ORM writes and transactions in `services/`, keeping API views thin and wrapped in `APIResponse.get_response` (except the OpenAI-compatible adapter).
- Keep test files focused (at most 5 test functions per `test_*.py` file — enforced by `core/tests/test_repo_hygiene.py`).
- Never commit secrets, `.env` files, or local database files.

Run all required checks from `backend/` before opening a pull request:

```bash
uv run python -m pytest -vv --cov=apps.integrations --cov=apps.conversations --cov=chatbot_core --cov-fail-under=90
uv run ruff check .
uv run black --check .
uv run python manage.py check
uv run python manage.py makemigrations --check --dry-run
```

## 4. Open a pull request

- Keep PRs focused on a single issue or feature.
- Explain what changed, why, and how you verified it.
- Link related issues using closing keywords (`Fixes #123`, `Closes #123`).
