"""Composition root: settings -> telemetry -> runtime -> use cases -> FastAPI app."""

from __future__ import annotations

import asyncio
import logging
import os
import time
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI

from assistant_api.adapters import (
    eval_cli,
    http_api,
    langchain_agent,
    langfuse_datasets,
    langfuse_prompts,
    langfuse_scores,
    otel_telemetry,
)
from assistant_api.config import Settings, configure_logging
from assistant_api.ports import NoopTelemetry, Telemetry
from assistant_api.use_cases import (
    DATASET_NAME,
    ChatTurn,
    FinishedTurn,
    RecordFeedback,
    RunEvaluation,
    score_turn,
)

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
            settings.langfuse_base_url,
            keys.langfuse_public_key,
            keys.langfuse_secret_key,
            settings.environment,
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


class LiveScoring:
    """Scores every finished production turn in a background task: the SSE stream never waits."""

    def __init__(self, telemetry: Telemetry, max_tool_calls: int) -> None:
        self.telemetry = telemetry
        self.max_tool_calls = max_tool_calls
        self._tasks: set[asyncio.Task] = (
            set()
        )  # strong references: tasks are weakly held by asyncio

    def __call__(self, finished: FinishedTurn) -> None:
        task = asyncio.get_running_loop().create_task(self._score(finished))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _score(self, f: FinishedTurn) -> None:
        try:
            scores = score_turn(f, self.max_tool_calls)
            await self.telemetry.score(f.trace_id, scores, f.observation_id)
        except Exception:
            log.exception("live scoring failed")

    async def drain(self, seconds: float = 5.0) -> None:
        if self._tasks:
            await asyncio.wait(self._tasks, timeout=seconds)


async def sync_prompt(settings: Settings, telemetry: Telemetry, text: str) -> int:
    """Copy the system prompt to Langfuse (off the event loop) and link turns to its version."""
    keys = settings.secrets
    version = await asyncio.to_thread(
        langfuse_prompts.sync_prompt,
        settings.langfuse_base_url,
        keys.langfuse_public_key,
        keys.langfuse_secret_key,
        langfuse_prompts.PROMPT_NAME,
        text,
        settings.environment.lower(),  # so a local run can never move the production label
        settings.prompt_version,
    )
    if version and isinstance(telemetry, otel_telemetry.OtelTelemetry):
        telemetry.link_prompt(langfuse_prompts.PROMPT_NAME, version)
    return version


def create_app(settings: Settings | None = None, mcp_target=None) -> FastAPI:
    settings = settings or Settings.from_env()
    configure_logging(settings.log_level, settings.log_format)
    telemetry = build_telemetry(settings)
    prompt = settings.prompt_text()
    runtime = langchain_agent.LangChainAgentRuntime(settings, prompt, mcp_target)
    live = (
        LiveScoring(telemetry, settings.max_tool_calls) if settings.scores == "langfuse" else None
    )

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        # in the background: neither startup nor readiness waits for Langfuse
        syncing = asyncio.create_task(sync_prompt(settings, telemetry, prompt)) if live else None
        try:
            async with runtime.lifespan():
                yield
        finally:
            if syncing:
                syncing.cancel()
                await asyncio.gather(syncing, return_exceptions=True)
        if live:
            await live.drain()
        telemetry.flush()

    return http_api.create_app(
        chat=ChatTurn(runtime, telemetry, settings.turn_timeout_seconds, live),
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


def evaluation_attributes(attributes: str) -> str:
    """OTEL_RESOURCE_ATTRIBUTES with deployment.environment forced to "evaluation"."""
    keep = [a for a in attributes.split(",") if a and not a.startswith("deployment.environment")]
    return ",".join([*keep, "deployment.environment=evaluation"])


async def _evaluate(
    settings: Settings, cases_path: Path, reports_dir: Path, mcp_target=None
) -> int:
    telemetry = build_telemetry(settings)
    prompt = settings.prompt_text()
    runtime = langchain_agent.LangChainAgentRuntime(settings, prompt, mcp_target)
    chat = ChatTurn(runtime, telemetry, settings.turn_timeout_seconds)
    run = time.strftime("%Y%m%d-%H%M%S")
    cases = eval_cli.load_cases(cases_path)
    dataset_id = ""
    metadata = {"prompt_version": settings.prompt_version, "model": settings.llm_model}
    if settings.scores == "langfuse":
        keys = settings.secrets
        dataset_id = await asyncio.to_thread(
            langfuse_datasets.sync_dataset,
            settings.langfuse_base_url,
            keys.langfuse_public_key,
            keys.langfuse_secret_key,
            DATASET_NAME,
            cases,
        )
        if version := await sync_prompt(settings, telemetry, prompt):
            metadata["langfuse_prompt_version"] = str(version)
    evaluation = RunEvaluation(chat, telemetry, dataset_id, metadata, settings.max_tool_calls)
    async with runtime.lifespan():
        report = await evaluation(cases, run, settings.eval_trials)
    telemetry.flush()
    print(eval_cli.format_report(report))
    print(f"Report: {eval_cli.write_report(report, reports_dir)}")
    return 0 if report.ok(settings.eval_min_pass_rate) else 1


def eval_main() -> int:
    # before any telemetry exists: the OTel resource and the scores both read it
    attributes = os.environ.get("OTEL_RESOURCE_ATTRIBUTES", "")
    os.environ["OTEL_RESOURCE_ATTRIBUTES"] = evaluation_attributes(attributes)
    settings = Settings.from_env()
    configure_logging("WARNING", settings.log_format)
    return asyncio.run(_evaluate(settings, Path("evals/cases.yaml"), Path("evals/reports")))
