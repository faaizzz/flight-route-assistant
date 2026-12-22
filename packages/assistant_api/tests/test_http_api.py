import asyncio
import json

import httpx
from assistant_api.adapters.http_api import create_app
from assistant_api.domain import Completed, Failed, Score, Token, ToolFinished, ToolStarted
from assistant_api.ports import NoopTelemetry
from assistant_api.use_cases import ChatTurn, RecordFeedback
from assistant_fakes import FakeAgentRuntime, RecordingTelemetry

BODY = {"session_id": "s1", "message": "Berlin to Lisbon?", "history": []}


def make_app(runtime=None, telemetry=None, **kw):
    runtime = runtime or FakeAgentRuntime()
    telemetry = telemetry or RecordingTelemetry()
    app = create_app(
        chat=ChatTurn(runtime, telemetry, 5),
        feedback=RecordFeedback(telemetry),
        runtime=runtime,
        info={"model": "m", "tracing": "off", "scores": "off"},
        **kw,
    )
    return app, telemetry


def client(app):
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t")


def frames(text: str) -> list[tuple[str, dict]]:
    out, event = [], None
    for line in text.splitlines():
        if line.startswith("event:"):
            event = line.split(":", 1)[1].strip()
        elif line.startswith("data:") and event:
            out.append((event, json.loads(line.split(":", 1)[1])))
            event = None
    return out


async def test_chat_streams_typed_sse_events():
    runtime = FakeAgentRuntime(
        [
            ToolStarted("c1", "find_direct_routes", {"origin": "Berlin"}),
            ToolFinished("c1", "find_direct_routes", True, "ok: 1 result(s)", 12, {"status": "ok"}),
            Token("Yes"),
            Completed(usage={"total_tokens": 5}),
        ]
    )
    async with client(make_app(runtime)[0]) as c:
        resp = await c.post("/v1/chat", json=BODY)
    assert resp.headers["content-type"].startswith("text/event-stream")
    got = frames(resp.text)
    assert [e for e, _ in got] == ["tool_call", "tool_result", "token", "final"]
    assert all(d["v"] == 1 for _, d in got)
    assert got[0][1] == {
        "v": 1,
        "id": "c1",
        "name": "find_direct_routes",
        "arguments": {"origin": "Berlin"},
    }
    assert got[1][1]["latency_ms"] == 12 and got[1][1]["data"] == {"status": "ok"}
    assert got[3][1]["usage"] == {"total_tokens": 5} and len(got[3][1]["trace_id"]) == 32
    assert set(got[3][1]) == {"v", "trace_id", "usage"}  # the v1 contract gained no fields


async def test_failure_is_an_error_event():
    runtime = FakeAgentRuntime([Failed("limit_exceeded", "too many steps")])
    async with client(make_app(runtime)[0]) as c:
        got = frames((await c.post("/v1/chat", json=BODY)).text)
    assert got == [
        (
            "error",
            {"v": 1, "code": "limit_exceeded", "message": "too many steps", "retryable": False},
        )
    ]


async def test_keep_alive_ping_while_a_tool_is_slow():
    runtime = FakeAgentRuntime([Token("a"), Completed()], delay=0.35)
    async with client(make_app(runtime, ping_seconds=0.1)[0]) as c:
        resp = await c.post("/v1/chat", json=BODY)
    assert ": ping" in resp.text


async def test_validation_and_history_limit():
    app, _ = make_app(max_history=2)
    hist = [{"role": "user", "content": "x"}] * 3
    async with client(app) as c:
        assert (await c.post("/v1/chat", json={**BODY, "message": ""})).status_code == 422
        assert (await c.post("/v1/chat", json={**BODY, "history": hist})).status_code == 422


async def test_429_when_busy_and_ping_reports_healthy_busy():
    runtime = FakeAgentRuntime([Token("a"), Completed()], delay=0.3)
    app, _ = make_app(runtime, max_concurrent=1)
    async with client(app) as c:
        assert (await c.get("/ping")).json() == {"status": "Healthy"}
        first = asyncio.create_task(c.post("/v1/chat", json=BODY))
        await asyncio.sleep(0.1)
        assert (await c.get("/ping")).json() == {"status": "HealthyBusy"}
        busy = await c.post("/v1/chat", json=BODY)
        assert busy.status_code == 429 and busy.headers["retry-after"] == "5"
        assert (await first).status_code == 200
        assert (await c.get("/ping")).json() == {"status": "Healthy"}


async def test_feedback_returns_202_and_records_a_score():
    app, telemetry = make_app()
    async with client(app) as c:
        resp = await c.post("/v1/feedback", json={"trace_id": "t1", "value": 1})
        assert resp.status_code == 202
        assert (
            await c.post("/v1/feedback", json={"trace_id": "t1", "value": 5})
        ).status_code == 422
    assert telemetry.batches[0]["trace_id"] == "t1"
    assert telemetry.scores == [Score("user_feedback", True)]


async def test_healthz_modes():
    app, _ = make_app(FakeAgentRuntime(is_ready=False))
    async with client(app) as c:
        assert (await c.get("/healthz")).json() == {
            "ready": False,
            "model": "m",
            "tracing": "off",
            "scores": "off",
        }


def test_noop_telemetry_gives_random_trace_ids():
    with NoopTelemetry().turn(None, "x") as a, NoopTelemetry().turn(None, "x") as b:
        assert a.trace_id != b.trace_id and len(a.trace_id) == 32
