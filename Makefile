# Convenience only: every target is a plain `docker compose ...` / `uv run ...` command (see README).
.PHONY: up down logs check lint test test-minimal smoke eval images hooks data

up:
	docker compose up --build

down:
	docker compose down

logs:
	docker compose logs -f

data:  # verify the committed OpenFlights data against SHA256SUMS
	uv run python scripts/fetch_data.py

lint:
	uv run ruff check
	uv run ruff format --check
	uv run lint-imports

test:
	uv run pytest

check: lint test

# the app must behave identically with tracing and scores switched off
test-minimal:
	OTEL_EXPORTER_OTLP_TRACES_ENDPOINT= LANGFUSE_PUBLIC_KEY= LANGFUSE_SECRET_KEY= uv run pytest -m "not eval"

smoke:
	uv run python scripts/smoke.py

eval:  # needs the stack up (route-mcp published on localhost:8001)
	MCP_URL=http://localhost:8001/mcp uv run --env-file .env python -m assistant_api eval

images:
	docker buildx build --platform linux/amd64,linux/arm64 --target route-mcp -t flight-route-mcp .
	docker buildx build --platform linux/amd64,linux/arm64 --target assistant-api -t flight-assistant-api .
	docker buildx build --platform linux/amd64,linux/arm64 --target ui -t flight-ui .

hooks:
	printf '#!/bin/sh\nexec gitleaks git --pre-commit --staged --redact --no-banner\n' > .git/hooks/pre-commit
	chmod +x .git/hooks/pre-commit
