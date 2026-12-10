# Use an official Python runtime as a parent image
FROM python:3.12-slim

# Copy uv binaries from the official Astral image
COPY --from=ghcr.io/astral-sh/uv:latest /uv /uvx /bin/

# Set environment variables for Python and uv.
# Place the virtual environment outside /app so bind-mounting .:/app in
# docker-compose.yml does not shadow the container's Linux environment.
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    PATH="/opt/venv/bin:$PATH"

# Set the working directory inside the container
WORKDIR /app

# Install system dependencies required by psycopg2-binary (source fallback) and WeasyPrint.
RUN apt-get update && apt-get upgrade -y && \
    apt-get install -y --no-install-recommends \
        build-essential \
        libpq-dev \
        libglib2.0-0 \
        libcairo2 \
        libpango-1.0-0 \
        libpangocairo-1.0-0 \
        libgdk-pixbuf-2.0-0 \
        libffi-dev \
        shared-mime-info \
        fonts-dejavu-core \
    && rm -rf /var/lib/apt/lists/*

# Install production Python dependencies from the lockfile for layer caching
COPY pyproject.toml uv.lock .python-version /app/
RUN uv sync --frozen --no-dev

# Copy the rest of the application code into the container
COPY . /app/

# Expose the port the app will run on
EXPOSE 8000
