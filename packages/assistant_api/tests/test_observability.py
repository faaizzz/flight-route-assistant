"""Tracing (one trace across both services), scores, and the nothing-configured mode."""

import base64
import json

import httpx
import pytest
from assistant_api.adapters.langchain_agent import LangChainAgentRuntime
from assistant_api.adapters.langfuse_scores import LangfuseScores
from assistant_api.adapters.otel_telemetry import DropMiddlewareSpans, OtelTelemetry
from assistant_api.bootstrap import build_telemetry, create_app
from assistant_api.config import Secrets, Settings
from assistant_api.domain import Completed, TurnContext
from assistant_api.ports import NoopTelemetry
from assistant_api.use_cases import ChatTurn
from opentelemetry import trace
from opentelemetry.instrumentation.langchain import LangchainInstrumentor
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from route_fakes import discovery
from route_mcp.adapters.mcp_server import build_server
from stub_llm import ROUND1, ROUND2, StubLLM

CTX = TurnContext(session_id="sess-1")


@pytest.fixture(scope="module")
def exporter():
    exp = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exp))
    trace.set_tracer_provider(provider)
    LangchainInstrumentor().instrument()
    yield exp
    LangchainInstrumentor().uninstrument()


async def test_one_turn_is_one_trace_across_assistant_and_route_mcp(exporter):
    with StubLLM([ROUND1, ROUND2]) as stub:
        settings = Settings(llm_base_url=stub.url, secrets=Secrets(api_key="k"))
        runtime = LangChainAgentRuntime(settings, "p", build_server(discovery()))
        chat = ChatTurn(runtime, OtelTelemetry(), 20)
        async with runtime.lifespan():
            exporter.clear()  # startup (tools/list) is its own trace, not part of a turn
            events = [e async for e in chat.run([], "Berlin to Lisbon?", CTX)]
    final = events[-1]
    assert isinstance(final, Completed) and len(final.trace_id) == 32
    spans = [s for s in exporter.get_finished_spans() if s.name != "create_agent"]
    by_name = {s.name for s in spans}
    root = next(s for s in spans if s.name == "chat_turn")
    assert root.parent is None
    assert format(root.context.trace_id, "032x") == final.trace_id
    stray = [
        (s.name, s.parent and format(s.parent.span_id, "x"))
        for s in spans
        if s.context.trace_id != root.context.trace_id
    ]
    assert not stray, stray
    assert any("ChatOpenAI" in n or n.startswith("chat") for n in by_name), by_name  # LLM span
    assert any("find_direct_routes" in n for n in by_name), by_name  # tool span(s)
    server_side = [s for s in spans if "tools/call" in s.name or s.name.startswith("tool ")]
    assert server_side, f"no fastmcp spans in {sorted(by_name)}"
    assert root.attributes["langfuse.trace.name"] == "chat_turn"
    assert root.attributes["langfuse.observation.input"] == "Berlin to Lisbon?"
    assert root.attributes["langfuse.observation.output"].startswith("Yes")
    assert root.attributes["session.id"] == "sess-1"


async def test_langfuse_score_request_shape():
    seen: list[httpx.Request] = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, json={"id": "x"})

    sink = LangfuseScores("https://lf.example/", "pk", "sk", httpx.MockTransport(handler))
    await OtelTelemetry(score_sink=sink).score("a" * 32, "user_feedback", 1.0, "ok")
    req = seen[0]
    assert str(req.url) == "https://lf.example/api/public/scores"
    assert req.headers["authorization"] == "Basic " + base64.b64encode(b"pk:sk").decode()
    assert json.loads(req.content) == {
        "traceId": "a" * 32,
        "name": "user_feedback",
        "value": 1.0,
        "dataType": "NUMERIC",
        "comment": "ok",
    }


async def test_score_failures_never_raise():
    def boom(request):
        raise httpx.ConnectError("down")

    await LangfuseScores("https://lf.example", "pk", "sk", httpx.MockTransport(boom))(
        "t", "n", 1.0, None
    )
    await LangfuseScores(
        "https://lf.example", "pk", "sk", httpx.MockTransport(lambda r: httpx.Response(401))
    )("t", "n", 1.0, None)


def test_nothing_configured_means_noop_and_both_modes_off():
    settings = Settings.from_env({})
    assert isinstance(build_telemetry(settings), NoopTelemetry)
    assert (settings.tracing, settings.scores) == ("off", "off")
    keys_only = Settings.from_env({"LANGFUSE_PUBLIC_KEY": "a", "LANGFUSE_SECRET_KEY": "b"})
    assert (
        keys_only.scores == "off"
    )  # scores need tracing, otherwise there is no trace to attach to


async def test_minimal_mode_runs_a_full_turn_and_healthz_says_off():
    """No OTEL endpoint, no Langfuse keys: the app works exactly the same (make test-minimal)."""
    with StubLLM([ROUND1, ROUND2]) as stub:
        settings = Settings.from_env({"LLM_BASE_URL": stub.url, "API_KEY": "k"})
        app = create_app(settings, mcp_target=build_server(discovery()))
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c,
        ):
            health = (await c.get("/healthz")).json()
            resp = await c.post(
                "/v1/chat", json={"session_id": "s", "message": "Berlin to Lisbon?"}
            )
            fb = await c.post("/v1/feedback", json={"trace_id": "t", "value": 1})
    assert health["ready"] and health["tracing"] == "off" and health["scores"] == "off"
    assert "event: tool_result" in resp.text and "event: final" in resp.text
    assert fb.status_code == 202


async def test_health_probes_are_never_traced(exporter):
    """Probes run every few seconds: tracing them used up a Langfuse free plan in a day."""
    with StubLLM([]) as stub:
        settings = Settings.from_env({"LLM_BASE_URL": stub.url, "API_KEY": "k"})
        app = create_app(settings, mcp_target=build_server(discovery()))
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c,
        ):
            exporter.clear()
            for _ in range(3):
                assert (await c.get("/healthz")).status_code == 200
                assert (await c.get("/ping")).status_code == 200
            assert (await c.post("/v1/feedback", json={"trace_id": "t", "value": 1})).is_success
    spans = exporter.get_finished_spans()
    assert [s.name for s in spans] == ["POST /v1/feedback"], [s.name for s in spans]


def test_middleware_noise_spans_are_dropped_but_others_kept(caplog):
    exp = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(DropMiddlewareSpans(SimpleSpanProcessor(exp)))
    tracer = provider.get_tracer("t")
    with tracer.start_as_current_span("chat_turn"):
        with tracer.start_as_current_span("execute_task ModelCallLimitMiddleware.before_model"):
            pass
        with tracer.start_as_current_span("execute_task model"):
            pass
    assert sorted(s.name for s in exp.get_finished_spans()) == ["chat_turn", "execute_task model"]
    assert not [r for r in caplog.records if r.levelname == "ERROR"]  # the SDK logs processor bugs
