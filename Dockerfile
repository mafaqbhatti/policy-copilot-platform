# UNVERIFIED: written without Docker in the build sandbox; never built or run. See docs/VERIFICATION.md.
FROM python:3.12-slim AS build
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy
COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv
WORKDIR /app
COPY pyproject.toml uv.lock README.md ./
# Dependencies only: the project itself runs from /app/src so the code that locates the repo root
# (agent/factory.py: config, prompts and mcp_servers live next to src) finds /app.
RUN uv sync --frozen --no-dev --no-install-project

FROM python:3.12-slim
RUN useradd --create-home --uid 10001 app
WORKDIR /app
COPY --from=build /app/.venv /app/.venv
COPY src ./src
COPY config ./config
COPY prompts ./prompts
COPY mcp_servers ./mcp_servers
COPY evals/corpus ./evals/corpus
ENV PATH="/app/.venv/bin:$PATH" PYTHONPATH=/app/src:/app PYTHONUNBUFFERED=1
USER app
EXPOSE 8000
HEALTHCHECK --interval=15s --timeout=3s --retries=3 \
  CMD python -c "import urllib.request as u; u.urlopen('http://127.0.0.1:8000/healthz', timeout=2)"
# Graceful drain waits up to AIPLATFORM_SHUTDOWN_GRACE_S; give uvicorn a little longer.
CMD ["uvicorn", "aiplatform.bootstrap:build_app", "--factory", "--host", "0.0.0.0", "--port", "8000", "--timeout-graceful-shutdown", "20"]
