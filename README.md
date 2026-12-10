# Chatbotify

Self-hostable OpenAPI tool and workflow chatbot backend (`backend/`).

Quickstart: `cd backend && cp .env.example .env && uv sync && uv run python manage.py migrate && uv run uvicorn core.asgi:application --port 8000 --lifespan off`
