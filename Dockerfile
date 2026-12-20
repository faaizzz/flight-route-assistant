# syntax=docker/dockerfile:1
# One multi-stage Dockerfile, three targets: route-mcp, assistant-api, ui.
# Multi-arch friendly: python slim base, pure-Python wheels, no arch-specific binaries.
ARG PYTHON_VERSION=3.12

# ---- build environment with uv -------------------------------------------------------------
FROM python:${PYTHON_VERSION}-slim AS builder-base
COPY --from=ghcr.io/astral-sh/uv:0.11 /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never UV_NO_EDITABLE=1
WORKDIR /app
COPY pyproject.toml uv.lock .python-version README.md ./
COPY packages ./packages

FROM builder-base AS build-route-mcp
RUN uv sync --frozen --no-dev --package route-mcp

FROM builder-base AS build-assistant-api
RUN uv sync --frozen --no-dev --package assistant-api

FROM builder-base AS build-ui
RUN uv sync --frozen --no-dev --package ui

# ---- the dataset: fetched and verified (pinned commit + sha256) in the build, never committed ----
FROM python:${PYTHON_VERSION}-slim AS data
ARG OPENFLIGHTS_COMMIT=2e38b7b630b1ad1341e36357ede6eb8b8247d544
ENV OPENFLIGHTS_COMMIT=${OPENFLIGHTS_COMMIT}
COPY scripts/fetch_data.py /fetch_data.py
RUN python /fetch_data.py /data

# ---- runtime base: non-root, no writes at runtime (readOnlyRootFilesystem works) ----------------
FROM python:${PYTHON_VERSION}-slim AS runtime-base
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PATH="/app/.venv/bin:$PATH"
RUN useradd --system --uid 10001 --no-create-home app
WORKDIR /app
USER 10001

# ---- route-mcp: the ONLY image that contains the dataset ----------------------------------------
FROM runtime-base AS route-mcp
COPY --from=build-route-mcp /app/.venv /app/.venv
COPY --from=data /data /app/data
ENV OPENFLIGHTS_DATA_DIR=/app/data ROUTE_MCP_TRANSPORT=http ROUTE_MCP_HOST=0.0.0.0 ROUTE_MCP_PORT=8000 \
    OTEL_SERVICE_NAME=route-mcp
EXPOSE 8000
HEALTHCHECK --interval=10s --timeout=3s --start-period=15s --retries=5 \
  CMD ["python", "-c", "import urllib.request as u; u.urlopen('http://127.0.0.1:8000/healthz', timeout=2)"]
CMD ["python", "-m", "route_mcp"]

# ---- assistant-api -------------------------------------------------------------------------------
FROM runtime-base AS assistant-api
COPY --from=build-assistant-api /app/.venv /app/.venv
ENV ASSISTANT_API_PORT=8080 ASSISTANT_SHUTDOWN_GRACE_SECONDS=75 OTEL_SERVICE_NAME=assistant-api
EXPOSE 8080
HEALTHCHECK --interval=10s --timeout=3s --start-period=20s --retries=6 \
  CMD ["python", "-c", "import urllib.request as u,sys,json; sys.exit(0 if json.load(u.urlopen('http://127.0.0.1:8080/healthz', timeout=2)).get('ready') else 1)"]
CMD ["sh", "-c", "exec uvicorn --factory assistant_api.bootstrap:create_app --host 0.0.0.0 --port ${ASSISTANT_API_PORT} --timeout-graceful-shutdown ${ASSISTANT_SHUTDOWN_GRACE_SECONDS}"]

# ---- ui ------------------------------------------------------------------------------------------
FROM runtime-base AS ui
COPY --from=build-ui /app/.venv /app/.venv
ENV UI_PORT=8501 STREAMLIT_BROWSER_GATHER_USAGE_STATS=false HOME=/tmp
EXPOSE 8501
HEALTHCHECK --interval=10s --timeout=3s --start-period=15s --retries=5 \
  CMD ["python", "-c", "import urllib.request as u; u.urlopen('http://127.0.0.1:8501/_stcore/health', timeout=2)"]
CMD ["python", "-m", "ui"]
