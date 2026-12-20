"""Composition root: settings -> telemetry -> runtime -> use cases -> FastAPI app."""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI

from assistant_api.adapters import http_api, langchain_agent, langfuse_scores, otel_telemetry
from assistant_api.config import Settings, configure_logging
from assistant_api.ports import NoopTelemetry, Telemetry
from assistant_api.use_cases import ChatTurn, RecordFeedback

log = logging.getLogger("assistant_api")


def build_telemetry(settings: Settings) -> Telemetry:
    """Tracing only with an OTLP endpoint; scores only with Langfuse keys (and tracing)."""
    if not settings.otlp_endpoint:
        return NoopTelemetry()
    flush = otel_telemetry.setup_otlp()
    sink = None
    if settings.scores == "langfuse":
        keys = settings.secrets
        sink = langfuse_scores.LangfuseScores(
            settings.langfuse_base_url, keys.langfuse_public_key, keys.langfuse_secret_key
        )
    return otel_telemetry.OtelTelemetry(
        score_sink=sink,
        flush=flush,
        attributes={
            "dataset": "openflights",
            "prompt.version": settings.prompt_version,
            "llm.model": settings.llm_model,
        },
    )


def create_app(settings: Settings | None = None, mcp_target=None) -> FastAPI:
    settings = settings or Settings.from_env()
    configure_logging(settings.log_level, settings.log_format)
    telemetry = build_telemetry(settings)
    runtime = langchain_agent.LangChainAgentRuntime(settings, settings.prompt_text(), mcp_target)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        async with runtime.lifespan():
            yield
        telemetry.flush()

    return http_api.create_app(
        chat=ChatTurn(runtime, telemetry, settings.turn_timeout_seconds),
        feedback=RecordFeedback(telemetry),
        runtime=runtime,
        info={
            "model": settings.llm_model,
            "tracing": settings.tracing,
            "scores": settings.scores,
            "prompt_version": settings.prompt_version,
        },  # fmt: skip
        max_history=settings.max_history_messages,
        max_concurrent=settings.max_concurrent_turns,
        ping_seconds=settings.sse_ping_seconds,
        lifespan=lifespan,
    )
