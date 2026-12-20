"""Composition root: settings -> telemetry -> runtime -> use cases -> FastAPI app."""

from __future__ import annotations

import asyncio
import logging
import time
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI

from assistant_api.adapters import (
    eval_cli,
    http_api,
    langchain_agent,
    langfuse_scores,
    otel_telemetry,
)
from assistant_api.config import Settings, configure_logging
from assistant_api.ports import NoopTelemetry, Telemetry
from assistant_api.use_cases import ChatTurn, RecordFeedback, RunEvaluation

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


async def _evaluate(settings: Settings, cases_path: Path, reports_dir: Path) -> int:
    telemetry = build_telemetry(settings)
    runtime = langchain_agent.LangChainAgentRuntime(settings, settings.prompt_text())
    chat = ChatTurn(runtime, telemetry, settings.turn_timeout_seconds)
    run = time.strftime("%Y%m%d-%H%M%S")
    async with runtime.lifespan():
        report = await RunEvaluation(chat, telemetry)(eval_cli.load_cases(cases_path), run)
    telemetry.flush()
    print(eval_cli.format_report(report))
    print(f"Report: {eval_cli.write_report(report, reports_dir)}")
    return 0 if report.pass_rate >= settings.eval_min_pass_rate else 1


def eval_main() -> int:
    settings = Settings.from_env()
    configure_logging("WARNING", settings.log_format)
    return asyncio.run(_evaluate(settings, Path("evals/cases.yaml"), Path("evals/reports")))
