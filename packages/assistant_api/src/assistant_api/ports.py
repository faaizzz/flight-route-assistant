"""assistant-api ports (typing.Protocol, no base classes)."""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator, Sequence
from contextlib import AbstractContextManager, contextmanager
from typing import Any, Protocol

from assistant_api.domain import Message, TurnContext, TurnEvent


class AgentRuntime(Protocol):
    def ready(self) -> bool: ...

    def stream(
        self, history: Sequence[Message], message: str, ctx: TurnContext
    ) -> AsyncIterator[TurnEvent]: ...


class TurnHandle(Protocol):
    trace_id: str

    def end(self, output: str, usage: dict[str, Any] | None = None) -> None: ...


class Telemetry(Protocol):
    def turn(self, ctx: TurnContext, input: str) -> AbstractContextManager[TurnHandle]: ...

    async def score(
        self, trace_id: str, name: str, value: float, comment: str | None = None
    ) -> None: ...

    def flush(self) -> None: ...


class _NoopHandle:
    def __init__(self) -> None:
        self.trace_id = uuid.uuid4().hex  # random 32-hex id, so feedback still has an id to carry

    def end(self, output: str, usage: dict[str, Any] | None = None) -> None:
        return None


class NoopTelemetry:
    """Default Telemetry: tracing off. Also used by tests."""

    @contextmanager
    def turn(self, ctx: TurnContext, input: str):  # noqa: A002
        yield _NoopHandle()

    async def score(
        self, trace_id: str, name: str, value: float, comment: str | None = None
    ) -> None:
        return None

    def flush(self) -> None:
        return None
