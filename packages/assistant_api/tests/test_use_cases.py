import asyncio

import pytest
from assistant_api.domain import (
    Completed,
    Failed,
    Message,
    Token,
    ToolFinished,
    ToolStarted,
    TurnContext,
)
from assistant_api.ports import NoopTelemetry
from assistant_api.use_cases import ChatTurn, RecordFeedback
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
    out = await collect(
        ChatTurn(FakeAgentRuntime([Token("a"), failed, Token("b")]), NoopTelemetry(), 5)
    )
    assert out == [Token("a"), failed]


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
    assert telemetry.scores == [
        {"trace_id": "abc", "name": "user_feedback", "value": 1.0, "comment": "nice"}
    ]
