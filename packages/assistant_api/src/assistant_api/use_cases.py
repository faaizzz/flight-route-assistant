"""assistant-api use cases (stdlib only): ChatTurn and RecordFeedback."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import aclosing
from dataclasses import dataclass, field
from typing import Any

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


# --- evaluation: cases -> ChatTurn -> scorers (plain functions over the events) ---


def _answer(events: Sequence[TurnEvent]) -> str:
    return "".join(e.text for e in events if isinstance(e, Token))


def _tool_data(events: Sequence[TurnEvent], tool: str | None = None) -> list[dict]:
    names = {e.id: e.name for e in events if isinstance(e, ToolStarted)}
    return [
        e.data
        for e in events
        if isinstance(e, ToolFinished) and e.data and tool in (None, names.get(e.id))
    ]


def _history_words(text: str) -> bool:
    return any(w in text.lower() for w in ("histor", "2014", "snapshot", "not live", "outdated"))


# Each scorer: (events, argument) -> bool. Cases name them in `checks`.
SCORERS: dict[str, Callable[[Sequence[TurnEvent], Any], bool]] = {
    "tool_called": lambda ev, arg: any(isinstance(e, ToolStarted) and e.name == arg for e in ev),
    "no_tool_called": lambda ev, arg: not any(isinstance(e, ToolStarted) for e in ev),
    "tool_status": lambda ev, arg: any(
        d.get("status") == arg["status"] for d in _tool_data(ev, arg["tool"])
    ),
    "tool_result_contains": lambda ev, arg: arg in json.dumps(_tool_data(ev), ensure_ascii=False),
    "answer_contains_any": lambda ev, arg: any(w.lower() in _answer(ev).lower() for w in arg),
    "answer_not_contains": lambda ev, arg: not any(w.lower() in _answer(ev).lower() for w in arg),
    "answer_states_history": lambda ev, arg: _history_words(_answer(ev)) == bool(arg),
    "answer_short": lambda ev, arg: len(_answer(ev)) <= int(arg),
}


@dataclass(frozen=True, slots=True)
class Case:
    id: str
    question: str
    checks: tuple[tuple[str, Any], ...]  # (scorer name, argument)


@dataclass(slots=True)
class CaseResult:
    case_id: str
    passed: bool
    scores: dict[str, bool]
    answer: str
    trace_id: str = ""
    seconds: float = 0.0


@dataclass(slots=True)
class EvalReport:
    run: str
    results: list[CaseResult] = field(default_factory=list)

    @property
    def pass_rate(self) -> float:
        return sum(r.passed for r in self.results) / len(self.results) if self.results else 0.0


class RunEvaluation:
    """Runs cases through the production ChatTurn and scores them; scores go to telemetry."""

    def __init__(self, chat: ChatTurn, telemetry: Telemetry) -> None:
        self.chat = chat
        self.telemetry = telemetry

    async def __call__(self, cases: Sequence[Case], run: str) -> EvalReport:
        report = EvalReport(run)
        for case in cases:
            t0 = time.monotonic()
            ctx = TurnContext(session_id=f"eval-{run}-{case.id}", tags=(f"eval:{run}", case.id))
            events = [e async for e in self.chat.run([], case.question, ctx)]
            final = events[-1] if events else None
            scores = {"completed": isinstance(final, Completed)}
            for name, arg in case.checks:
                scores[name] = bool(SCORERS[name](events, arg))
            trace_id = final.trace_id if isinstance(final, Completed) else ""
            result = CaseResult(case.id, all(scores.values()), scores, _answer(events), trace_id,
                                round(time.monotonic() - t0, 1))  # fmt: skip
            report.results.append(result)
            if trace_id:
                for name, ok in scores.items():
                    await self.telemetry.score(trace_id, f"eval_{name}", float(ok), case.id)
                await self.telemetry.score(trace_id, "eval_case_passed", float(result.passed), run)
        return report
