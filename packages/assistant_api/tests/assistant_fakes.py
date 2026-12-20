"""Test doubles for assistant-api (one file per service)."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator, Sequence
from contextlib import contextmanager
from typing import Any

from assistant_api.domain import Completed, Message, Token, TurnContext, TurnEvent


class FakeAgentRuntime:
    """Replays a fixed list of events, optionally slowly or ending in an exception."""

    def __init__(
        self,
        events: Sequence[TurnEvent] | None = None,
        *,
        delay: float = 0.0,
        raises: Exception | None = None,
        is_ready: bool = True,
    ) -> None:
        self.events = list(events) if events is not None else [Token("hello"), Completed()]
        self.delay = delay
        self.raises = raises
        self.is_ready = is_ready
        self.calls: list[tuple[list[Message], str, TurnContext]] = []
        self.cancelled = False

    def ready(self) -> bool:
        return self.is_ready

    async def stream(
        self, history: Sequence[Message], message: str, ctx: TurnContext
    ) -> AsyncIterator[TurnEvent]:
        self.calls.append((list(history), message, ctx))
        try:
            for event in self.events:
                if self.delay:
                    await asyncio.sleep(self.delay)
                yield event
            if self.raises is not None:
                raise self.raises
        except asyncio.CancelledError:
            self.cancelled = True
            raise


class RecordingTelemetry:
    """Telemetry that records what the core asked of it."""

    def __init__(self) -> None:
        self.turns: list[dict[str, Any]] = []
        self.scores: list[dict[str, Any]] = []
        self.flushed = 0

    @contextmanager
    def turn(self, ctx: TurnContext, input: str):  # noqa: A002
        record: dict[str, Any] = {"ctx": ctx, "input": input, "output": None, "usage": None}
        self.turns.append(record)

        class Handle:
            trace_id = uuid.uuid4().hex

            def end(self_, output: str, usage: dict[str, Any] | None = None) -> None:  # noqa: N805
                record["output"], record["usage"] = output, usage

        record["trace_id"] = Handle.trace_id
        try:
            yield Handle()
        finally:
            record["closed"] = True

    async def score(
        self, trace_id: str, name: str, value: float, comment: str | None = None
    ) -> None:
        self.scores.append({"trace_id": trace_id, "name": name, "value": value, "comment": comment})

    def flush(self) -> None:
        self.flushed += 1
