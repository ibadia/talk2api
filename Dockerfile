# Use an official Python runtime as a parent image
FROM python:3.12-slim

# Copy uv binaries from the official Astral image
COPY --from=ghcr.io/astral-sh/uv:latest /uv /uvx /bin/

# Set environment variables for Python and uv
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    PATH="/opt/venv/bin:$PATH"

WORKDIR /app

# Apply security updates without bloating the runtime image
RUN apt-get update && apt-get upgrade -y && \
    rm -rf /var/lib/apt/lists/*

# Create a dedicated non-root user for runtime execution
RUN groupadd --gid 10001 appgroup && \
    useradd --uid 10001 --gid appgroup --shell /usr/sbin/nologin --create-home appuser

# Install production Python dependencies from the lockfile for layer caching
COPY pyproject.toml uv.lock .python-version /app/
RUN uv sync --frozen --no-dev

# Copy application code and prepare writable asset directories for appuser
COPY --chown=appuser:appgroup . /app/
RUN mkdir -p /app/staticfiles /app/media && \
    chown -R appuser:appgroup /app/staticfiles /app/media

USER appuser

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthcheck/', timeout=3)"]

CMD ["uvicorn", "core.asgi:application", "--host", "0.0.0.0", "--port", "8000", "--lifespan", "off"]
