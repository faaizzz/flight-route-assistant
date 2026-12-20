"""The real ChatOpenAI + create_agent + MCP client, against a replaying stub LLM and route-mcp in memory."""

import asyncio
import json
import warnings

import pytest
from assistant_api.adapters.langchain_agent import LangChainAgentRuntime
from assistant_api.config import Secrets, Settings
from assistant_api.domain import (
    Completed,
    Failed,
    Token,
    ToolFinished,
    ToolStarted,
    TurnContext,
)
from assistant_api.use_cases import ChatTurn
from assistant_fakes import RecordingTelemetry
from route_fakes import fixture_discovery
from route_mcp.adapters.mcp_server import build_server
from stub_llm import ROUND1, ROUND2, StubLLM

CTX = TurnContext(session_id="s")


def settings(url: str, **kw) -> Settings:
    return Settings(llm_base_url=url, secrets=Secrets(api_key="test"), **kw)


async def run(stub, message="Can I fly from Berlin to Lisbon directly?", **kw):
    runtime = LangChainAgentRuntime(
        settings(stub.url, **kw), "You are a test assistant.", build_server(fixture_discovery())
    )
    async with runtime.lifespan():
        assert runtime.ready()
        events = [e async for e in runtime.stream([], message, CTX)]
    assert not runtime.ready()
    return events


async def test_a_turn_streams_tool_events_then_answer_tokens():
    with StubLLM([ROUND1, ROUND2]) as stub:
        events = await run(stub)
    kinds = [type(e) for e in events]
    assert kinds[0] is ToolStarted and kinds[1] is ToolFinished and kinds[-1] is Completed
    started, finished = events[0], events[1]
    assert started.name == "find_direct_routes" and started.arguments == {
        "origin": "Berlin",
        "destination": "Lisbon",
    }
    assert finished.ok and finished.data["results"][0]["origin"]["code"] == "SXF"
    assert finished.summary == "ok: 1 result(s)" and finished.latency_ms >= 0
    text = "".join(e.text for e in events if isinstance(e, Token))
    assert text.startswith("Yes") and "historical" in text.lower()
    # node filter: no reasoning deltas and no tool output leak into the answer text
    assert "Answer with" not in text and '"status"' not in text
    assert events[-1].usage and events[-1].usage["total_tokens"] > 0


async def test_the_tool_result_reaches_the_model_in_round_two():
    with StubLLM([ROUND1, ROUND2]) as stub:
        await run(stub)
    round2 = stub.requests[1]["messages"]
    assert [m["role"] for m in round2] == ["system", "user", "assistant", "tool"]
    content = round2[3]["content"]
    text = content if isinstance(content, str) else "".join(b["text"] for b in content)
    assert json.loads(text)["results"][0]["origin"]["code"] == "SXF"


async def test_tool_error_is_reported_as_not_ok_and_the_model_can_continue():
    with StubLLM([ROUND1, ROUND2]) as stub:
        events = (
            await run(
                stub,
            )
            if False
            else None
        )  # placeholder to keep the block explicit
    bad = ROUND1.read_bytes().replace(
        b'\\"origin\\":\\"Berlin', b'\\"origin\\":\\"'
    )  # empty origin -> invalid
    with StubLLM([bad, ROUND2]) as stub:
        events = await run(stub)
    finished = next(e for e in events if isinstance(e, ToolFinished))
    assert finished.ok is False and finished.data is None
    assert isinstance(events[-1], Completed)


async def test_model_call_limit_becomes_a_limit_exceeded_failure_not_text():
    with StubLLM([ROUND1, ROUND1, ROUND1]) as stub:  # the model keeps asking for tools
        events = await run(stub, max_model_calls=2)
    assert isinstance(events[-1], Failed) and events[-1].code == "limit_exceeded"
    assert not events[-1].retryable
    assert not any(isinstance(e, Token) and "limit" in e.text.lower() for e in events)


async def test_llm_http_error_surfaces_to_chat_turn_as_failed():
    with StubLLM([500, 500, 500]) as stub:
        runtime = LangChainAgentRuntime(settings(stub.url), "p", build_server(fixture_discovery()))
        async with runtime.lifespan():
            out = [e async for e in ChatTurn(runtime, RecordingTelemetry(), 20).run([], "hi", CTX)]
    assert isinstance(out[-1], Failed) and out[-1].code == "runtime_error" and out[-1].retryable


async def test_one_shared_mcp_client_survives_concurrent_turns():
    with StubLLM([ROUND1, ROUND1, ROUND1, ROUND2, ROUND2, ROUND2]) as stub:
        runtime = LangChainAgentRuntime(settings(stub.url), "p", build_server(fixture_discovery()))
        async with runtime.lifespan():

            async def one():
                return [e async for e in runtime.stream([], "q", CTX)]

            results = await asyncio.gather(one(), one(), one())
    for events in results:
        assert sum(isinstance(e, ToolFinished) and e.ok for e in events) >= 1
        assert isinstance(events[-1], Completed)


def test_beta_warning_is_silenced():
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        import assistant_api.adapters.langchain_agent  # noqa: F401


@pytest.mark.parametrize("env,expected", [({"LLM_FALLBACK_MODELS": "a/b, c/d"}, ("a/b", "c/d"))])
def test_settings_parse_fallback_models(env, expected):
    assert Settings.from_env(env).llm_fallback_models == expected
