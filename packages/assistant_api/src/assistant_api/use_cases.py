"""assistant-api use cases (stdlib only): ChatTurn and RecordFeedback."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Sequence
from contextlib import aclosing

from assistant_api.domain import Completed, Failed, Message, Token, TurnContext, TurnEvent
from assistant_api.ports import AgentRuntime, Telemetry

log = logging.getLogger(__name__)


class ChatTurn:
    """One conversational turn: telemetry scope, turn timeout, cancellation and error policy.

    Always ends with exactly one Completed (carrying the trace id) or one Failed.
    """

    def __init__(self, runtime: AgentRuntime, telemetry: Telemetry, timeout_seconds: float) -> None:
        self.runtime = runtime
        self.telemetry = telemetry
        self.timeout_seconds = timeout_seconds

    async def run(
        self, history: Sequence[Message], message: str, ctx: TurnContext
    ) -> AsyncIterator[TurnEvent]:
        answer: list[str] = []
        usage: dict | None = None
        with self.telemetry.turn(ctx, message) as handle:
            try:
                async with asyncio.timeout(self.timeout_seconds):
                    async with aclosing(self.runtime.stream(history, message, ctx)) as events:
                        async for event in events:
                            if isinstance(event, Token):
                                answer.append(event.text)
                            elif isinstance(event, Failed):
                                yield event
                                return
                            elif isinstance(event, Completed):
                                usage = event.usage
                                continue  # the final event is emitted below with the trace id
                            yield event
            except TimeoutError:
                yield Failed("timeout", "The request took too long. Please try again.", True)
                return
            except asyncio.CancelledError:
                raise  # client went away: nothing more to send
            except Exception:
                log.exception("agent runtime failed")
                yield Failed("runtime_error", "Something went wrong. Please try again.", True)
                return
            finally:
                handle.end("".join(answer), usage)
            yield Completed(usage=usage, trace_id=handle.trace_id)


class RecordFeedback:
    """Thumbs up/down from the UI, recorded as a score on the turn's trace."""

    def __init__(self, telemetry: Telemetry) -> None:
        self.telemetry = telemetry

    async def __call__(self, trace_id: str, value: int, comment: str | None = None) -> None:
        await self.telemetry.score(trace_id, "user_feedback", float(value), comment)
