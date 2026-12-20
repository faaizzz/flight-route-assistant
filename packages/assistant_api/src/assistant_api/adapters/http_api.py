"""FastAPI inbound adapter: POST /v1/chat (SSE v1), POST /v1/feedback, GET /healthz, GET /ping.

Phase 0: only the SSE v1 wire models live here. The app itself is added in phase 2.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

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
