"""assistant-api domain: conversation types and the events a chat turn produces (stdlib only)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal


@dataclass(frozen=True, slots=True)
class Message:
    role: Literal["user", "assistant"]
    content: str


@dataclass(frozen=True, slots=True)
class TurnContext:
    session_id: str
    tags: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class Token:
    text: str


@dataclass(frozen=True, slots=True)
class ToolStarted:
    id: str
    name: str
    arguments: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class ToolFinished:
    id: str
    name: str
    ok: bool
    summary: str
    latency_ms: int = 0
    data: dict[str, Any] | None = None  # structured tool result, shown in the UI's tool box


@dataclass(frozen=True, slots=True)
class Completed:
    usage: dict[str, Any] | None = None
    trace_id: str = ""


@dataclass(frozen=True, slots=True)
class Failed:
    code: str  # timeout | limit_exceeded | runtime_error | cancelled
    message: str
    retryable: bool = False


TurnEvent = Token | ToolStarted | ToolFinished | Completed | Failed


class AssistantError(Exception):
    """Base class for errors raised by the core."""


class TurnTimeout(AssistantError):
    pass
