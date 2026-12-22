import asyncio

import pytest
from assistant_api.domain import (
    Completed,
    Failed,
    Message,
    Score,
    Token,
    ToolFinished,
    ToolStarted,
    TurnContext,
)
from assistant_api.ports import NoopTelemetry
from assistant_api.use_cases import (
    ChatTurn,
    FinishedTurn,
    RecordFeedback,
    score_turn,
    turn_outcome,
)
from assistant_fakes import FakeAgentRuntime, RecordingTelemetry

CTX = TurnContext(session_id="s1")


async def collect(chat, history=(), message="hi"):
    return [e async for e in chat.run(history, message, CTX)]


async def test_events_pass_through_and_final_carries_the_trace_id():
    events = [
        ToolStarted("c1", "find_direct_routes", {"origin": "Berlin"}),
        ToolFinished("c1", "find_direct_routes", True, "ok: 1 result(s)", 7),
        Token("Yes"),
        Token("!"),
        Completed(usage={"total_tokens": 9}),
    ]
    telemetry = RecordingTelemetry()
    runtime = FakeAgentRuntime(events)
    out = await collect(ChatTurn(runtime, telemetry, 5), [Message("user", "earlier")], "Berlin?")
    assert out[:-1] == events[:-1]
    final = out[-1]
    assert isinstance(final, Completed) and final.usage == {"total_tokens": 9}
    assert final.trace_id == telemetry.turns[0]["trace_id"]
    assert final.observation_id == telemetry.turns[0]["observation_id"]
    assert telemetry.turns[0]["outcome"] == "failed_tools"  # no tool result carried data
    assert telemetry.turns[0]["output"] == "Yes!" and telemetry.turns[0]["usage"] == {
        "total_tokens": 9
    }
    assert telemetry.turns[0]["closed"]
    assert runtime.calls[0][0] == [Message("user", "earlier")] and runtime.calls[0][1] == "Berlin?"


async def test_a_completed_event_is_synthesised_when_the_runtime_forgets_it():
    out = await collect(ChatTurn(FakeAgentRuntime([Token("x")]), NoopTelemetry(), 5))
    assert isinstance(out[-1], Completed) and len(out[-1].trace_id) == 32


async def test_runtime_failure_event_ends_the_turn_without_completed():
    failed = Failed("limit_exceeded", "too many steps")
    telemetry = RecordingTelemetry()
    out = await collect(ChatTurn(FakeAgentRuntime([Token("a"), failed, Token("b")]), telemetry, 5))
    tid, oid = telemetry.turns[0]["trace_id"], telemetry.turns[0]["observation_id"]
    assert out == [Token("a"), Failed("limit_exceeded", "too many steps", False, tid, oid)]


async def test_runtime_exception_becomes_a_retryable_failed_event():
    runtime = FakeAgentRuntime([Token("a")], raises=RuntimeError("boom"))
    out = await collect(ChatTurn(runtime, NoopTelemetry(), 5))
    assert out[0] == Token("a")
    assert isinstance(out[-1], Failed) and out[-1].code == "runtime_error" and out[-1].retryable
    assert "boom" not in out[-1].message  # internals are not leaked to the client


async def test_turn_timeout():
    runtime = FakeAgentRuntime([Token("a"), Token("b")], delay=0.2)
    telemetry = RecordingTelemetry()
    out = await collect(ChatTurn(runtime, telemetry, 0.05))
    assert isinstance(out[-1], Failed) and out[-1].code == "timeout"
    assert telemetry.turns[0]["closed"]


async def test_cancellation_reaches_the_runtime_and_closes_the_turn():
    runtime = FakeAgentRuntime([Token("a")] * 50, delay=0.05)
    telemetry = RecordingTelemetry()
    task = asyncio.create_task(collect(ChatTurn(runtime, telemetry, 5)))
    await asyncio.sleep(0.12)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert runtime.cancelled
    assert telemetry.turns[0]["closed"]


async def test_feedback_becomes_a_score():
    telemetry = RecordingTelemetry()
    await RecordFeedback(telemetry)("abc", 1, "nice")
    await RecordFeedback(telemetry)("abc", 0)
    assert telemetry.batches == [
        {"trace_id": "abc", "observation_id": "", "scores": [Score("user_feedback", True, "nice")]},
        {"trace_id": "abc", "observation_id": "", "scores": [Score("user_feedback", False, None)]},
    ]


# --- on_finished -----------------------------------------------------------------------------


class Finished:
    """An on_finished callback that remembers its calls and whether the span was closed."""

    def __init__(self, telemetry):
        self.telemetry, self.calls, self.closed = telemetry, [], []

    def __call__(self, finished: FinishedTurn) -> None:
        self.calls.append(finished)
        self.closed.append(self.telemetry.turns[-1].get("closed"))


def tool_turn(*tail):
    return [
        ToolStarted("c1", "find_direct_routes", {}),
        ToolFinished("c1", "find_direct_routes", True, "s", 1, {"status": "ok", "result_count": 1}),
        Token("Yes"),
        *tail,
    ]


async def test_on_finished_runs_once_after_the_span_closed_with_everything_seen():
    telemetry = RecordingTelemetry()
    done = Finished(telemetry)
    history = [Message("user", "earlier"), Message("assistant", "reply")]
    chat = ChatTurn(FakeAgentRuntime(tool_turn(Completed())), telemetry, 5, done)
    out = await collect(chat, history, "Berlin?")
    (finished,) = done.calls
    assert done.closed == [True]
    assert finished.trace_id == telemetry.turns[0]["trace_id"] == out[-1].trace_id
    assert finished.observation_id == telemetry.turns[0]["observation_id"]
    assert finished.message == "Berlin?" and finished.history == tuple(history)
    assert finished.events[:3] == tuple(out[:3]) and isinstance(finished.events[-1], Completed)
    assert finished.outcome == "answered"


@pytest.mark.parametrize(
    "runtime,limit,outcome,code",
    [
        (
            FakeAgentRuntime([Token("a"), Failed("limit_exceeded", "x")]),
            5,
            "failed",
            "limit_exceeded",
        ),
        (FakeAgentRuntime([Token("a")], raises=RuntimeError("boom")), 5, "failed", "runtime_error"),
        (FakeAgentRuntime([Token("a")] * 5, delay=0.1), 0.05, "failed", "timeout"),
    ],
)
async def test_on_finished_runs_for_failed_and_timed_out_turns(runtime, limit, outcome, code):
    telemetry = RecordingTelemetry()
    done = Finished(telemetry)
    out = await collect(ChatTurn(runtime, telemetry, limit, done))
    (finished,) = done.calls
    assert done.closed == [True] and finished.outcome == outcome
    assert isinstance(out[-1], Failed) and out[-1].code == code
    assert out[-1].trace_id == finished.trace_id == telemetry.turns[0]["trace_id"]
    assert finished.events[-1] == out[-1]
    assert telemetry.turns[0]["outcome"] == outcome


async def test_on_finished_runs_when_the_task_is_cancelled():
    runtime = FakeAgentRuntime([Token("a")] * 50, delay=0.05)
    telemetry = RecordingTelemetry()
    done = Finished(telemetry)
    task = asyncio.create_task(collect(ChatTurn(runtime, telemetry, 5, done)))
    await asyncio.sleep(0.12)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    (finished,) = done.calls
    assert done.closed == [True] and finished.outcome == "cancelled"
    assert finished.trace_id == telemetry.turns[0]["trace_id"]
    assert telemetry.turns[0]["outcome"] == "cancelled"


async def test_on_finished_runs_when_the_consumer_closes_the_generator():
    runtime = FakeAgentRuntime([Token("a")] * 50, delay=0.01)
    telemetry = RecordingTelemetry()
    done = Finished(telemetry)
    stream = ChatTurn(runtime, telemetry, 5, done).run([], "hi", CTX)
    assert await anext(stream) == Token("a")
    await stream.aclose()  # GeneratorExit at the yield: the client went away
    (finished,) = done.calls
    assert done.closed == [True] and finished.outcome == "cancelled"


async def test_an_exception_in_on_finished_is_logged_and_never_raised(caplog):
    def boom(finished):
        raise RuntimeError("scoring bug")

    out = await collect(ChatTurn(FakeAgentRuntime(), RecordingTelemetry(), 5, boom))
    assert isinstance(out[-1], Completed)
    assert "on_finished failed" in caplog.text


async def test_the_history_reaches_the_runtime_in_a_multi_turn_conversation():
    history = [
        Message("user", "Berlin to Lisbon?"),
        Message("assistant", "Yes, SXF."),
    ]
    runtime = FakeAgentRuntime()
    await collect(ChatTurn(runtime, NoopTelemetry(), 5), history, "And back?")
    assert runtime.calls[0][0] == history and runtime.calls[0][1] == "And back?"


# --- turn outcome and per-turn scores ----------------------------------------------------------


def call(name, data, ok=True, id="c"):
    return [ToolStarted(id, name, {}), ToolFinished(id, name, ok, "s", 1, data)]


OK1 = {"status": "ok", "result_count": 2}
OK0 = {"status": "ok", "result_count": 0}


@pytest.mark.parametrize(
    "events,outcome",
    [
        ([Token("x"), Failed("timeout", "x")], "failed"),
        ([Token("x"), Failed("cancelled", "x")], "cancelled"),
        ([Token("x"), Completed()], "no_tool"),
        ([*call("find_direct_routes", None, ok=False), Token("x")], "failed_tools"),
        ([*call("find_direct_routes", OK1), Token("x")], "answered"),
        ([*call("find_airports", {"status": "ambiguous", "result_count": 0})], "ambiguous"),
        ([*call("find_direct_routes", {"status": "not_found", "result_count": 0})], "not_found"),
        ([*call("find_direct_routes", OK0)], "empty"),
        # the LAST call that carries data decides; a failed call after it carries none
        ([*call("find_airports", OK1, id="a"), *call("find_direct_routes", OK0, id="b")], "empty"),
        (
            [*call("find_direct_routes", OK0, id="a"), *call("find_airports", OK1, id="b")],
            "answered",
        ),
        (
            [
                *call("find_direct_routes", OK1, id="a"),
                *call("find_direct_routes", None, False, "b"),
            ],
            "answered",
        ),
        # empty last call, but a route tool earlier returned results
        (
            [*call("find_direct_routes", OK1, id="a"), *call("find_airports", OK0, id="b")],
            "answered",
        ),
        (
            [
                *call("suggest_alternative_routes", OK1, id="a"),
                *call("find_direct_routes", OK0, id="b"),
            ],
            "answered",
        ),
        # an earlier non-route call with results does not rescue an empty last call
        ([*call("find_airports", OK1, id="a"), *call("find_airports", OK0, id="b")], "empty"),
    ],
)
def test_turn_outcome(events, outcome):
    assert turn_outcome(events) == outcome


def finished(events, message="hi", history=(), outcome=None):
    return FinishedTurn(
        "t", "o", message, tuple(history), tuple(events), outcome or turn_outcome(events)
    )


def by_name(scores):
    return {s.name: s for s in scores}


def test_score_turn_a_clean_answer():
    events = [*call("find_direct_routes", OK1), Token("Yes."), Completed()]
    assert score_turn(finished(events), 10) == [
        Score("turn_outcome", "answered"),
        Score("tool_budget_exhausted", False),
        Score("preamble_leak", False),
    ]


def test_tool_budget_exhausted_counts_started_calls():
    events = [ToolStarted(str(i), "find_airports", {}) for i in range(3)]
    assert by_name(score_turn(finished(events), 3))["tool_budget_exhausted"].value is True
    assert by_name(score_turn(finished(events), 4))["tool_budget_exhausted"].value is False


def test_preamble_leak_is_only_scored_when_a_tool_started():
    leak = [Token("Let me check. "), *call("find_airports", OK1), Token("Done")]
    assert by_name(score_turn(finished(leak), 10))["preamble_leak"].value is True
    blank = [Token("  \n"), *call("find_airports", OK1), Token("Done")]
    assert by_name(score_turn(finished(blank), 10))["preamble_leak"].value is False
    assert "preamble_leak" not in by_name(score_turn(finished([Token("Hello")]), 10))


def test_codes_grounded_checks_parenthesised_codes_and_table_cells():
    answer = "Berlin (SXF) flies to Lisbon (LIS).\n| MUC | Munich |\n| FRA – Frankfurt | x |"
    events = [
        *call("find_direct_routes", {"status": "ok", "result_count": 1, "x": "SXF LIS"}),
        Token(answer),
    ]
    score = by_name(score_turn(finished(events, message="from MUC?"), 10))["codes_grounded"]
    assert score.value is False and score.comment == "missing: FRA"


def test_codes_grounded_sources_are_results_arguments_history_and_the_user_message():
    events = [
        ToolStarted("c", "find_airports", {"query": "TXL"}),
        ToolFinished("c", "find_airports", True, "s", 1, {"status": "ok", "codes": ["SXF"]}),
        Token("(SXF) (TXL) (HAM) (BRE) (txl)"),
    ]
    history = [Message("assistant", "earlier: HAM")]
    score = by_name(score_turn(finished(events, "any BRE?", history), 10))["codes_grounded"]
    assert score.value is True and score.comment is None


def test_codes_grounded_is_absent_without_codes_in_the_answer():
    events = [Token("No codes here, just BER and | Yes | and (2014) and (Berlin)")]
    assert "codes_grounded" not in by_name(score_turn(finished(events), 10))


def test_failed_and_cancelled_turns_only_get_outcome_and_budget():
    for code, outcome in (("timeout", "failed"), ("cancelled", "cancelled")):
        events = [*call("find_direct_routes", OK1), Token("(XXX)"), Failed(code, "x")]
        got = score_turn(finished(events), 10)
        assert [s.name for s in got] == ["turn_outcome", "tool_budget_exhausted"]
        assert got[0].value == outcome
