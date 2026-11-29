# Stage 1: Build stage
FROM python:3.15.2-slim as builder

# Install build dependencies
RUN apt-get update && apt-get install -y \
    curl \
    python3-dev \
    gcc \
    && rm -rf /var/lib/apt/lists/*

COPY --from=ghcr.io/astral-sh/uv:0.13.9 /uv /usr/local/bin/uv

# The venv is copied into the runtime stage, so it must be built at the same path it runs from
WORKDIR /app

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never

COPY pyproject.toml uv.lock .python-version ./
RUN uv sync --locked --no-dev --no-cache

# Stage 2: Runtime stage
FROM python:3.15.2-slim

# Create non-root user early
RUN useradd -m appuser

# Set working directory
WORKDIR /app

# Install only runtime dependencies
RUN apt-get update && apt-get install -y \
    curl \
    && rm -rf /var/lib/apt/lists/*

COPY --from=builder /app/.venv /app/.venv
ENV PATH="/app/.venv/bin:$PATH"

# Create and set ownership of necessary directories
RUN mkdir -p static && chown appuser:appuser /app /app/static

# Copy application code
COPY SimplyTransport SimplyTransport/
COPY migrations migrations/

# Set ownership of application files
RUN chown -R appuser:appuser /app/SimplyTransport /app/migrations

# Switch to non-root user
USER appuser

# Command to run the application
CMD ["uvicorn", "SimplyTransport.app:create_app", "--host", "0.0.0.0", "--port", "8000"] 