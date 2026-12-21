"""FastAPI inbound adapter: POST /v1/chat (SSE v1), POST /v1/feedback, GET /healthz, GET /ping.

SSE v1 events (every payload carries "v": 1): token, tool_call, tool_result, final, error.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager
from typing import Any, Literal

from fastapi import BackgroundTasks, FastAPI
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sse_starlette import EventSourceResponse

from assistant_api.domain import (
    Completed,
    Failed,
    Message,
    Token,
    ToolFinished,
    ToolStarted,
    TurnContext,
    TurnEvent,
)
from assistant_api.ports import AgentRuntime
from assistant_api.use_cases import ChatTurn, RecordFeedback

log = logging.getLogger(__name__)
SSE_VERSION = 1


class _Event(BaseModel):
    v: int = SSE_VERSION


class TokenEvent(_Event):
    text: str


class ToolCallEvent(_Event):
    id: str
    name: str
    arguments: dict[str, Any]


class ToolResultEvent(_Event):
    id: str
    ok: bool
    summary: str
    latency_ms: int
    data: dict[str, Any] | None = None


class FinalEvent(_Event):
    trace_id: str
    usage: dict[str, Any] | None = None


class ErrorEvent(_Event):
    code: str
    message: str
    retryable: bool


class ChatMessage(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(max_length=8000)


class ChatRequest(BaseModel):
    session_id: str = Field(min_length=1, max_length=100)
    message: str = Field(min_length=1, max_length=2000)
    history: list[ChatMessage] = Field(default_factory=list)


class FeedbackRequest(BaseModel):
    trace_id: str = Field(min_length=1, max_length=64)
    value: Literal[0, 1]  # 0 = thumbs down, 1 = thumbs up
    comment: str | None = Field(default=None, max_length=1000)


def to_sse(event: TurnEvent) -> dict[str, str]:
    """Core TurnEvent -> one SSE frame ({event, data})."""
    match event:
        case Token(text):
            name, body = "token", TokenEvent(text=text)
        case ToolStarted():
            name, body = (
                "tool_call",
                ToolCallEvent(id=event.id, name=event.name, arguments=event.arguments),
            )
        case ToolFinished():
            name, body = (
                "tool_result",
                ToolResultEvent(
                    id=event.id,
                    ok=event.ok,
                    summary=event.summary,
                    latency_ms=event.latency_ms,
                    data=event.data,
                ),
            )
        case Completed():
            name, body = "final", FinalEvent(trace_id=event.trace_id, usage=event.usage)
        case Failed():
            name, body = (
                "error",
                ErrorEvent(code=event.code, message=event.message, retryable=event.retryable),
            )
    return {"event": name, "data": body.model_dump_json()}


def create_app(
    *,
    chat: ChatTurn,
    feedback: RecordFeedback,
    runtime: AgentRuntime,
    info: dict[str, Any],
    max_history: int = 40,
    max_concurrent: int = 20,
    ping_seconds: float = 15.0,
    lifespan: Callable[[Any], AbstractAsyncContextManager[None]] | None = None,
) -> FastAPI:
    app = FastAPI(
        title="assistant-api",
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        telemetry={"exclude": _is_probe, "operation_spans": False},
    )
    slots = asyncio.Semaphore(max_concurrent)

    @app.post("/v1/chat")
    async def post_chat(req: ChatRequest):
        if len(req.history) > max_history:
            return JSONResponse({"detail": f"history is limited to {max_history} messages"}, 422)
        if slots.locked():  # check and acquire without an await in between: no race
            return JSONResponse(
                {"detail": "busy, retry shortly"}, 429, headers={"Retry-After": "5"}
            )
        await slots.acquire()
        history = [Message(m.role, m.content) for m in req.history]
        ctx = TurnContext(session_id=req.session_id)

        async def frames() -> AsyncIterator[dict[str, str]]:
            try:
                async for event in chat.run(history, req.message, ctx):
                    yield to_sse(event)
            finally:
                slots.release()

        return EventSourceResponse(frames(), ping=ping_seconds)

    @app.post("/v1/feedback", status_code=202)
    async def post_feedback(req: FeedbackRequest, background: BackgroundTasks):
        background.add_task(_safe, feedback(req.trace_id, req.value, req.comment))
        return {"status": "accepted"}

    @app.get("/healthz")
    async def healthz():
        return {"ready": runtime.ready(), **info}

    @app.get("/ping")
    async def ping():
        return {"status": "HealthyBusy" if slots.locked() else "Healthy"}

    return app


PROBE_PATHS = frozenset({"/healthz", "/ping"})


def _is_probe(scope: Any) -> bool:
    """FastAPI's built-in tracing skips health probes. Docker, Kubernetes and AgentCore call them
    every few seconds, and tracing each call would bill one trace per probe in the backend."""
    return scope.get("path") in PROBE_PATHS


async def _safe(awaitable) -> None:
    try:
        await awaitable
    except Exception:
        log.exception("recording feedback failed")
