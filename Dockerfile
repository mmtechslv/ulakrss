# syntax=docker/dockerfile:1.7

# Stage 1: Build lightweight TypeScript Web UI with bun
FROM oven/bun:1-slim AS frontend-builder
WORKDIR /web
COPY web/package.json web/bun.lock* ./
RUN bun install --frozen-lockfile || bun install
COPY web/ ./
RUN bun run build

# Stage 2: Single Python 3.12-slim runtime image for both `api` and `worker`
FROM python:3.12-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    LITELLM_LOCAL_MODEL_COST_MAP=True \
    PATH="/app/.venv/bin:$PATH"

# Install WeasyPrint (>=70.0) runtime dependencies + curl for API healthchecks
RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates \
    curl \
    fonts-dejavu-core \
    fonts-liberation \
    libglib2.0-0 \
    libpango-1.0-0 \
    libpangoft2-1.0-0 \
    libharfbuzz0b \
    libffi8 \
    shared-mime-info \
    && rm -rf /var/lib/apt/lists/*

# Install uv binary matching modern lockfile format
COPY --from=ghcr.io/astral-sh/uv:latest /uv /uvx /usr/local/bin/

WORKDIR /app

# Install locked Python dependencies first for layer caching
COPY pyproject.toml uv.lock README.md LICENSE ./
RUN uv sync --frozen --no-dev --no-install-project

# Copy application source, migrations, and built Web UI bundle
COPY alembic.ini ./
COPY alembic/ ./alembic/
COPY src/ ./src/
COPY --from=frontend-builder /web/dist ./web/dist

RUN uv sync --frozen --no-dev

# Create non-root runtime user and shared data directory.
# Symlink /app/data -> /data so relative ./data paths from .env share the /data volume.
RUN useradd --create-home --uid 10001 ulakrss \
    && mkdir -p /data/archives \
    && ln -s /data /app/data \
    && chown -R ulakrss:ulakrss /app /data

USER ulakrss

EXPOSE 8000

# Default entrypoint runs the API; override command for worker (`python -m ulakrss.worker`)
CMD ["uvicorn", "ulakrss.main:app", "--host", "0.0.0.0", "--port", "8000"]
