"""assistant-api use cases (stdlib only): ChatTurn, RecordFeedback and RunEvaluation."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import aclosing
from dataclasses import dataclass, field, replace
from typing import Any

from assistant_api.domain import (
    Completed,
    Experiment,
    Failed,
    Message,
    Score,
    Token,
    ToolFinished,
    ToolStarted,
    TurnContext,
    TurnEvent,
)
from assistant_api.ports import AgentRuntime, Telemetry

log = logging.getLogger(__name__)
DATASET_NAME = "route-assistant-regression"
ROUTE_TOOLS = ("find_direct_routes", "list_destinations", "suggest_alternative_routes")


def _answer(events: Sequence[TurnEvent]) -> str:
    return "".join(e.text for e in events if isinstance(e, Token))


def _count(data: dict) -> int:
    if "result_count" in data:
        return data["result_count"]
    return len(data["results"]) if "results" in data else 1


def turn_outcome(events: Sequence[TurnEvent]) -> str:
    """One word for how the turn ended, from the last tool call that carries data."""
    failures = [e for e in events if isinstance(e, Failed)]
    if failures:
        return "cancelled" if failures[-1].code == "cancelled" else "failed"
    names = {e.id: e.name for e in events if isinstance(e, ToolStarted)}
    if not names:
        return "no_tool"
    calls = [(names.get(e.id), e.data) for e in events if isinstance(e, ToolFinished) and e.data]
    if not calls:
        return "failed_tools"
    last = calls[-1][1]
    if last.get("status") in ("ambiguous", "not_found"):
        return last["status"]
    if _count(last) > 0 or any(n in ROUTE_TOOLS and _count(d) > 0 for n, d in calls[:-1]):
        return "answered"
    return "empty"


@dataclass(frozen=True, slots=True)
class FinishedTurn:
    trace_id: str
    observation_id: str
    message: str
    history: tuple[Message, ...]
    events: tuple[TurnEvent, ...]
    outcome: str


class ChatTurn:
    """One conversational turn: telemetry scope, turn timeout, cancellation and error policy.

    Always ends with exactly one Completed or one Failed, both carrying the trace id.
    `on_finished` is called once per turn, after the telemetry span closed, whatever the ending.
    """

    def __init__(
        self,
        runtime: AgentRuntime,
        telemetry: Telemetry,
        timeout_seconds: float,
        on_finished: Callable[[FinishedTurn], None] | None = None,
    ) -> None:
        self.runtime = runtime
        self.telemetry = telemetry
        self.timeout_seconds = timeout_seconds
        self.on_finished = on_finished

    async def run(
        self, history: Sequence[Message], message: str, ctx: TurnContext
    ) -> AsyncIterator[TurnEvent]:
        seen: list[TurnEvent] = []
        usage: dict | None = None
        failure: Failed | None = None
        trace_id = observation_id = ""
        try:
            with self.telemetry.turn(ctx, message) as handle:
                trace_id, observation_id = handle.trace_id, handle.observation_id
                try:
                    async with asyncio.timeout(self.timeout_seconds):
                        async with aclosing(self.runtime.stream(history, message, ctx)) as events:
                            async for event in events:
                                if isinstance(event, Completed):
                                    usage = event.usage  # the final event is emitted below
                                elif isinstance(event, Failed):
                                    failure = event
                                    break
                                else:
                                    seen.append(event)
                                    yield event
                except TimeoutError:
                    failure = Failed(
                        "timeout", "The request took too long. Please try again.", True
                    )
                except (asyncio.CancelledError, GeneratorExit):
                    failure = Failed("cancelled", "The client went away.")
                    raise  # nothing more to send
                except Exception:
                    log.exception("agent runtime failed")
                    failure = Failed(
                        "runtime_error", "Something went wrong. Please try again.", True
                    )
                finally:
                    if failure:
                        failure = replace(failure, trace_id=trace_id, observation_id=observation_id)
                        seen.append(failure)
                    handle.end(_answer(seen), usage, turn_outcome(seen))
            final = failure or Completed(usage, trace_id, observation_id)
            if not failure:
                seen.append(final)
            yield final
        finally:
            if self.on_finished:
                finished = FinishedTurn(
                    trace_id, observation_id, message, tuple(history), tuple(seen),
                    turn_outcome(seen),
                )  # fmt: skip
                try:
                    self.on_finished(finished)
                except Exception:
                    log.exception("on_finished failed")


class RecordFeedback:
    """Thumbs up/down from the UI, recorded as a score on the turn's trace."""

    def __init__(self, telemetry: Telemetry) -> None:
        self.telemetry = telemetry

    async def __call__(self, trace_id: str, value: int, comment: str | None = None) -> None:
        await self.telemetry.score(trace_id, [Score("user_feedback", bool(value), comment)])


# --- per-turn scores: cheap checks over what happened, also run live on production turns ---

_CODE = re.compile(r"\(([A-Z]{3})\)|\|\s*([A-Z]{3})\s*(?=[|–—-])")  # "(XXX)", "| XXX |", "| XXX – "


def _codes_grounded(f: FinishedTurn, _: int) -> Score | None:
    codes = dict.fromkeys(a or b for a, b in _CODE.findall(_answer(f.events)))
    if not codes:
        return None
    known = [f.message, *(m.content for m in f.history)]
    for e in f.events:
        if isinstance(e, ToolStarted):
            known.append(json.dumps(e.arguments, ensure_ascii=False))
        elif isinstance(e, ToolFinished):
            known.append(json.dumps(e.data, ensure_ascii=False) if e.data else e.summary)
    text = "\n".join(known)
    missing = [c for c in codes if not re.search(rf"\b{c}\b", text, re.IGNORECASE)]
    return Score(
        "codes_grounded", not missing, f"missing: {', '.join(missing)}" if missing else None
    )


def _preamble_leak(f: FinishedTurn, _: int) -> Score | None:
    first_tool = next((i for i, e in enumerate(f.events) if isinstance(e, ToolStarted)), None)
    if first_tool is None:
        return None
    return Score("preamble_leak", bool(_answer(f.events[:first_tool]).strip()))


TURN_SCORERS: dict[str, Callable[[FinishedTurn, int], Score | None]] = {
    "turn_outcome": lambda f, _: Score("turn_outcome", f.outcome),
    "tool_budget_exhausted": lambda f, max_calls: Score(
        "tool_budget_exhausted", sum(isinstance(e, ToolStarted) for e in f.events) >= max_calls
    ),
    "codes_grounded": _codes_grounded,
    "preamble_leak": _preamble_leak,
}


ALWAYS = ("turn_outcome", "tool_budget_exhausted")


def score_turn(finished: FinishedTurn, max_tool_calls: int) -> list[Score]:
    """Failed and cancelled turns have no answer worth checking: outcome and budget only."""
    names = ALWAYS if finished.outcome in ("failed", "cancelled") else TURN_SCORERS
    scores = (TURN_SCORERS[n](finished, max_tool_calls) for n in names)
    return [s for s in scores if s is not None]


# --- evaluation: cases -> ChatTurn -> scorers (plain functions over the events) ---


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
    "answer_matches_any": lambda ev, arg: any(re.search(p, _answer(ev), re.I) for p in arg),
    "answer_not_matches": lambda ev, arg: not any(re.search(p, _answer(ev), re.I) for p in arg),
}


@dataclass(frozen=True, slots=True)
class Case:
    id: str
    question: str
    checks: tuple[tuple[str, Any], ...]  # (scorer name, argument)
    history: tuple[Message, ...] = ()
    critical: bool = False  # a failure in any trial fails the whole run
    note: str = ""

    @property
    def expected(self) -> dict[str, Any]:
        return {"checks": [{name: arg} for name, arg in self.checks], "note": self.note}


@dataclass(slots=True)
class CaseResult:
    case_id: str
    passed: bool
    scores: dict[str, bool]
    answer: str
    trace_id: str = ""
    seconds: float = 0.0
    trial: int = 1
    critical: bool = False


@dataclass(slots=True)
class EvalReport:
    run: str
    results: list[CaseResult] = field(default_factory=list)
    trials: int = 1

    @property
    def pass_rate(self) -> float:
        return sum(r.passed for r in self.results) / len(self.results) if self.results else 0.0

    @property
    def critical_failures(self) -> list[str]:
        return list(dict.fromkeys(r.case_id for r in self.results if r.critical and not r.passed))

    def ok(self, min_rate: float) -> bool:
        return not self.critical_failures and self.pass_rate >= min_rate


class RunEvaluation:
    """Runs cases through the production ChatTurn and scores them; scores go to telemetry.

    Every trial of every case is one Langfuse experiment run item, filed under `<run>-t<n>`.
    """

    def __init__(
        self,
        chat: ChatTurn,
        telemetry: Telemetry,
        dataset_id: str = "",
        metadata: dict[str, str] | None = None,
        max_tool_calls: int = 10,
    ) -> None:
        self.chat = chat
        self.telemetry = telemetry
        self.dataset_id = dataset_id
        self.metadata = metadata or {}
        self.max_tool_calls = max_tool_calls

    async def __call__(self, cases: Sequence[Case], run: str, trials: int = 1) -> EvalReport:
        report = EvalReport(run, trials=trials)
        for trial in range(1, trials + 1):
            for case in cases:
                report.results.append(await self._one(case, run, trial))
        return report

    async def _one(self, case: Case, run: str, trial: int) -> CaseResult:
        t0 = time.monotonic()
        name = f"{run}-t{trial}"
        experiment = Experiment(
            name, name, self.dataset_id, f"{DATASET_NAME}:{case.id}",
            json.dumps(case.expected, ensure_ascii=False), dict(self.metadata),
        )  # fmt: skip
        ctx = TurnContext(f"eval-{run}-{case.id}", (f"eval:{run}", case.id), experiment)
        events = [e async for e in self.chat.run(case.history, case.question, ctx)]
        final = events[-1] if events else None
        scores = {"completed": isinstance(final, Completed)}
        for check, arg in case.checks:  # a check named twice must hold both times
            scores[check] = scores.get(check, True) and bool(SCORERS[check](events, arg))
        passed = all(scores.values())
        trace_id = final.trace_id if isinstance(final, Completed | Failed) else ""
        if trace_id:
            finished = FinishedTurn(
                trace_id, final.observation_id, case.question, case.history, tuple(events),
                turn_outcome(events),
            )  # fmt: skip
            posted = [Score(f"eval_{check}", ok) for check, ok in scores.items()]
            posted += [
                Score("eval_case_passed", passed),
                *score_turn(finished, self.max_tool_calls),
            ]
            await self.telemetry.score(trace_id, posted, final.observation_id)
        return CaseResult(case.id, passed, scores, _answer(events), trace_id,
                          round(time.monotonic() - t0, 1), trial, case.critical)  # fmt: skip
