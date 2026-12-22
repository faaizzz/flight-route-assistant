"""Tracing (one trace across both services), scores, and the nothing-configured mode."""

import asyncio
import base64
import hashlib
import json
import os
import threading

import httpx
import pytest
from assistant_api import bootstrap
from assistant_api.adapters.langchain_agent import LangChainAgentRuntime
from assistant_api.adapters.langfuse_scores import LangfuseScores
from assistant_api.adapters.otel_telemetry import (
    BaggageAttributes,
    DropMiddlewareSpans,
    OtelTelemetry,
)
from assistant_api.bootstrap import LiveScoring, build_telemetry, create_app, evaluation_attributes
from assistant_api.config import Secrets, Settings
from assistant_api.domain import Completed, Experiment, Failed, Score, Token, TurnContext
from assistant_api.ports import NoopTelemetry
from assistant_api.use_cases import ChatTurn
from assistant_fakes import FakeAgentRuntime, RecordingTelemetry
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


def score_telemetry(status=200, body=None, environment="evaluation"):
    """An OtelTelemetry whose Langfuse score sink talks to a mock; returns it and the requests."""
    seen: list[httpx.Request] = []

    def handler(request):
        seen.append(request)
        return httpx.Response(status, json=body or {})

    sink = LangfuseScores(
        "https://lf.example/", "pk", "sk", environment, httpx.MockTransport(handler)
    )
    return OtelTelemetry(score_sink=sink), seen


async def test_langfuse_scores_are_one_post_with_a_list_body():
    telemetry, seen = score_telemetry()
    scores = [
        Score("eval_case_passed", True),
        Score("turn_outcome", "answered"),
        Score("latency", 1.5, "slow"),
        Score("fail", False),
    ]
    await telemetry.score("a" * 32, scores, "b" * 16)
    (req,) = seen
    assert str(req.url) == "https://lf.example/api/public/scores"
    assert req.headers["authorization"] == "Basic " + base64.b64encode(b"pk:sk").decode()
    body = json.loads(req.content)

    def sid(name):
        return hashlib.sha256(f"{'a' * 32}:{'b' * 16}:{name}".encode()).hexdigest()

    def item(name, value, data_type, **extra):
        return {
            "id": sid(name), "traceId": "a" * 32, "observationId": "b" * 16, "name": name,
            "value": value, "dataType": data_type, "environment": "evaluation", **extra,
        }  # fmt: skip

    assert body == [
        item("eval_case_passed", 1, "BOOLEAN"),
        item("turn_outcome", "answered", "CATEGORICAL"),
        item("latency", 1.5, "NUMERIC", comment="slow"),
        item("fail", 0, "BOOLEAN"),
    ]
    assert [type(i["value"]) for i in body[:1] + body[3:]] == [int, int]  # 1/0, not true/false


async def test_scores_without_an_observation_id_omit_it_and_ids_are_stable():
    telemetry, seen = score_telemetry()
    await telemetry.score("t" * 32, [Score("user_feedback", True, "nice")])
    await telemetry.score("t" * 32, [Score("user_feedback", True, "nice")])
    first, second = (json.loads(r.content)[0] for r in seen)
    assert "observationId" not in first and first["comment"] == "nice"
    assert first["id"] == second["id"]  # a retry overwrites instead of duplicating
    assert first["id"] == hashlib.sha256(f"{'t' * 32}::user_feedback".encode()).hexdigest()
    assert first["environment"] == "evaluation"


async def test_empty_score_batches_send_nothing():
    telemetry, seen = score_telemetry()
    await telemetry.score("t", [])
    assert seen == []


@pytest.mark.parametrize("status", [200, 202])
async def test_accepted_scores_log_nothing(status, caplog):
    telemetry, _ = score_telemetry(status)
    await telemetry.score("t", [Score("n", True)])
    assert not caplog.records


async def test_a_207_logs_the_rejected_count_and_does_not_retry(caplog):
    telemetry, seen = score_telemetry(
        207, {"successes": [{"id": "1"}], "errors": [{"id": "2"}, {"id": "3"}]}
    )
    await telemetry.score("t", [Score("a", True), Score("b", True), Score("c", True)])
    assert len(seen) == 1
    assert "partly rejected: 2 of 3" in caplog.text and caplog.records[0].levelname == "WARNING"


async def test_score_failures_never_raise(caplog):
    def boom(request):
        raise httpx.ConnectError("down")

    scores = [Score("n", True)]
    await LangfuseScores("https://lf.example", "pk", "sk", "e", httpx.MockTransport(boom))(
        "t", scores
    )
    await LangfuseScores(
        "https://lf.example", "pk", "sk", "e", httpx.MockTransport(lambda r: httpx.Response(401))
    )("t", scores)
    await LangfuseScores(
        "https://lf.example",
        "pk",
        "sk",
        "e",
        httpx.MockTransport(lambda r: httpx.Response(207, text="x")),
    )("t", scores)
    assert (
        "not sent" in caplog.text
        and "HTTP 401" in caplog.text
        and "partly rejected: ?" in caplog.text
    )


async def test_scores_without_a_sink_are_only_logged(caplog):
    caplog.set_level("INFO")
    await OtelTelemetry().score("t" * 32, [Score("a", True)])
    assert "no score sink" in caplog.text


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


# --- turn span: usage, outcome, experiments ------------------------------------------------


@pytest.fixture
def traced():
    """An OtelTelemetry on its own provider with the experiment baggage processor installed."""
    exp = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(BaggageAttributes())
    provider.add_span_processor(SimpleSpanProcessor(exp))
    tracer = provider.get_tracer("t")
    return OtelTelemetry(tracer=tracer), tracer, exp


def span(exp, name):
    return next(s for s in exp.get_finished_spans() if s.name == name)


EXPERIMENT = Experiment(
    "run-t1", "run-t1", "ds1", "route-assistant-regression:c1", "{expected}", {"model": "m"}
)


def test_the_turn_span_counts_usage_under_turn_usage_not_gen_ai(traced):
    telemetry, _, exp = traced
    with telemetry.turn(CTX, "q") as handle:
        handle.end("a", {"total_tokens": 7}, "answered")
    attrs = span(exp, "chat_turn").attributes
    assert attrs["turn.usage.total_tokens"] == 7 and attrs["turn.outcome"] == "answered"
    assert not [k for k in attrs if k.startswith("gen_ai.usage")]
    assert "langfuse.observation.level" not in attrs


@pytest.mark.parametrize("outcome,level", [("failed", "ERROR"), ("cancelled", "WARNING")])
def test_failed_and_cancelled_turns_set_the_observation_level(traced, outcome, level):
    telemetry, _, exp = traced
    with telemetry.turn(CTX, "q") as handle:
        handle.end("", None, outcome)
    attrs = span(exp, "chat_turn").attributes
    assert attrs["turn.outcome"] == outcome and attrs["langfuse.observation.level"] == level


async def test_failed_events_carry_the_ids_of_the_turn_span(traced):
    telemetry, _, exp = traced
    runtime = FakeAgentRuntime([Token("a"), Failed("limit_exceeded", "x")])
    out = [e async for e in ChatTurn(runtime, telemetry, 5).run([], "q", CTX)]
    root = span(exp, "chat_turn")
    assert out[-1].trace_id == format(root.context.trace_id, "032x")
    assert out[-1].observation_id == format(root.context.span_id, "016x")
    assert root.attributes["langfuse.observation.level"] == "ERROR"


def test_an_experiment_is_on_the_turn_span_and_on_its_children(traced):
    telemetry, tracer, exp = traced
    ctx = TurnContext("s", ("t",), EXPERIMENT)
    with telemetry.turn(ctx, "the question") as handle:
        with (
            tracer.start_as_current_span("child"),
            tracer.start_as_current_span("grandchild"),
        ):
            pass
        handle.end("the answer")
    root_id = format(span(exp, "chat_turn").context.span_id, "016x")
    assert root_id == handle.observation_id
    shared = {
        "langfuse.experiment.id": "run-t1",
        "langfuse.experiment.name": "run-t1",
        "langfuse.experiment.dataset.id": "ds1",
        "langfuse.experiment.metadata.model": "m",
        "langfuse.experiment.item.id": "route-assistant-regression:c1",
        "langfuse.experiment.item.root_observation_id": root_id,
    }
    turn_attrs = span(exp, "chat_turn").attributes
    assert {k: turn_attrs[k] for k in shared} == shared
    assert turn_attrs["langfuse.experiment.item.expected_output"] == "{expected}"
    assert turn_attrs["langfuse.observation.input"] == "the question"
    assert turn_attrs["langfuse.observation.output"] == "the answer"
    for name in ("child", "grandchild"):
        attrs = span(exp, name).attributes
        assert {k: attrs[k] for k in shared} == shared
        assert "langfuse.experiment.item.expected_output" not in attrs
        assert "langfuse.observation.input" not in attrs


def test_the_experiment_baggage_is_detached_after_the_turn(traced):
    telemetry, tracer, exp = traced
    with telemetry.turn(TurnContext("s", (), EXPERIMENT), "q"):
        pass
    with tracer.start_as_current_span("later"):
        pass
    assert not [
        k for k in span(exp, "later").attributes or {} if k.startswith("langfuse.experiment")
    ]


def test_an_experiment_without_a_dataset_omits_the_dataset_id(traced):
    telemetry, _, exp = traced
    bare = Experiment("r", "r", "", "route-assistant-regression:c1")
    with telemetry.turn(TurnContext("s", (), bare), "q"):
        pass
    attrs = span(exp, "chat_turn").attributes
    assert "langfuse.experiment.dataset.id" not in attrs
    assert not [k for k in attrs if k.startswith("langfuse.experiment.metadata")]
    assert attrs["langfuse.experiment.id"] == "r"


def test_without_an_experiment_nothing_experimental_is_added(traced):
    telemetry, tracer, exp = traced
    with telemetry.turn(CTX, "q") as handle:
        with tracer.start_as_current_span("child"):
            pass
        handle.end("a", {"total_tokens": 1}, "answered")
    for name in ("chat_turn", "child"):
        assert not [k for k in span(exp, name).attributes if k.startswith("langfuse.experiment")]


# --- settings ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "attributes,expected",
    [
        (None, "default"),
        ("", "default"),
        ("service.version=1", "default"),
        ("deployment.environment=local", "local"),
        ("service.name=x, deployment.environment=staging ,a=b", "staging"),
        ("deployment.environment.name=prod", "prod"),
        ("deployment.environment=old,deployment.environment.name=new", "new"),
    ],
)
def test_environment_is_parsed_from_the_otel_resource_attributes(attributes, expected):
    env = {} if attributes is None else {"OTEL_RESOURCE_ATTRIBUTES": attributes}
    assert Settings.from_env(env).environment == expected


def test_eval_trials_default_and_override():
    assert Settings.from_env({}).eval_trials == 3
    assert Settings.from_env({"EVAL_TRIALS": "5"}).eval_trials == 5


def test_scores_get_the_environment_of_the_settings(monkeypatch):
    monkeypatch.setattr(bootstrap.otel_telemetry, "setup_otlp", lambda: lambda: True)
    settings = Settings.from_env(
        {
            "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT": "http://x",
            "LANGFUSE_PUBLIC_KEY": "a",
            "LANGFUSE_SECRET_KEY": "b",
            "OTEL_RESOURCE_ATTRIBUTES": "deployment.environment=staging",
        }
    )
    assert build_telemetry(settings)._sink._environment == "staging"


# --- live scoring and the evaluation entry point ------------------------------------------


class GatedTelemetry(RecordingTelemetry):
    """score() waits until the test opens the gate."""

    def __init__(self):
        super().__init__()
        self.gate = asyncio.Event()

    async def score(self, trace_id, scores, observation_id=""):
        await self.gate.wait()
        await super().score(trace_id, scores, observation_id)


LIVE_ENV = {
    "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT": "http://x",
    "LANGFUSE_PUBLIC_KEY": "a",
    "LANGFUSE_SECRET_KEY": "b",
    "ASSISTANT_MAX_TOOL_CALLS": "10",
}


async def post_chat(app):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        return await c.post("/v1/chat", json={"session_id": "s", "message": "Berlin to Lisbon?"})


async def test_live_scoring_runs_in_the_background_and_is_drained_at_shutdown(monkeypatch):
    telemetry = GatedTelemetry()
    monkeypatch.setattr(bootstrap, "build_telemetry", lambda settings: telemetry)
    with StubLLM([ROUND1, ROUND2]) as stub:
        settings = Settings.from_env({**LIVE_ENV, "LLM_BASE_URL": stub.url, "API_KEY": "k"})
        assert settings.scores == "langfuse"
        app = create_app(settings, mcp_target=build_server(discovery()))
        async with app.router.lifespan_context(app):
            resp = await post_chat(app)  # returns although scoring is blocked
            assert "event: final" in resp.text and telemetry.batches == []
            telemetry.gate.set()
    (batch,) = telemetry.batches  # the shutdown waited for it
    assert telemetry.flushed == 1
    assert batch["trace_id"] == telemetry.turns[0]["trace_id"]
    assert batch["observation_id"] == telemetry.turns[0]["observation_id"]
    assert {s.name: s.value for s in batch["scores"]}["turn_outcome"] == "answered"


async def test_no_live_scoring_when_scores_are_off(monkeypatch):
    telemetry = RecordingTelemetry()
    monkeypatch.setattr(bootstrap, "build_telemetry", lambda settings: telemetry)
    with StubLLM([ROUND1, ROUND2]) as stub:
        env = {k: v for k, v in LIVE_ENV.items() if "LANGFUSE" not in k}
        settings = Settings.from_env({**env, "LLM_BASE_URL": stub.url, "API_KEY": "k"})
        assert settings.scores == "off"
        app = create_app(settings, mcp_target=build_server(discovery()))
        async with app.router.lifespan_context(app):
            await post_chat(app)
    assert telemetry.batches == []


async def test_live_scoring_also_runs_for_cancelled_turns():
    telemetry = RecordingTelemetry()
    live = LiveScoring(telemetry, 10)
    runtime = FakeAgentRuntime([Token("a")] * 50, delay=0.05)
    task = asyncio.create_task(collect_all(ChatTurn(runtime, telemetry, 5, live)))
    await asyncio.sleep(0.12)
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    await live.drain()
    (batch,) = telemetry.batches
    assert {s.name: s.value for s in batch["scores"]} == {
        "turn_outcome": "cancelled",
        "tool_budget_exhausted": False,
    }
    assert batch["trace_id"] == telemetry.turns[0]["trace_id"]


async def test_a_scoring_error_is_logged_and_drain_survives(caplog):
    class Broken(RecordingTelemetry):
        async def score(self, *args, **kwargs):
            raise RuntimeError("down")

    telemetry = Broken()
    out = [
        e
        async for e in ChatTurn(FakeAgentRuntime(), telemetry, 5, LiveScoring(telemetry, 10)).run(
            [], "q", CTX
        )
    ]
    assert isinstance(out[-1], Completed)
    await asyncio.sleep(0)  # let the background task run
    assert "live scoring failed" in caplog.text


async def collect_all(chat):
    return [e async for e in chat.run([], "hi", CTX)]


@pytest.mark.parametrize(
    "attributes,expected",
    [
        ("", "deployment.environment=evaluation"),
        (
            "deployment.environment=local,service.version=1",
            "service.version=1,deployment.environment=evaluation",
        ),
        (
            "a=b,deployment.environment.name=prod,deployment.environment=x",
            "a=b,deployment.environment=evaluation",
        ),
    ],
)
def test_evaluation_attributes_force_the_environment_and_keep_the_rest(attributes, expected):
    assert evaluation_attributes(attributes) == expected


def test_eval_main_forces_the_evaluation_environment_before_settings_are_read(monkeypatch):
    monkeypatch.setenv("OTEL_RESOURCE_ATTRIBUTES", "deployment.environment=local,a=b")
    seen = {}

    async def fake_evaluate(settings, cases, reports):
        seen["environment"] = settings.environment
        return 0

    monkeypatch.setattr(bootstrap, "_evaluate", fake_evaluate)
    assert bootstrap.eval_main() == 0
    assert seen["environment"] == "evaluation"
    assert os.environ["OTEL_RESOURCE_ATTRIBUTES"] == "a=b,deployment.environment=evaluation"


CASES = """
cases:
  - id: finds
    question: Can I fly from Berlin to Lisbon directly?
    checks: [{tool_called: find_direct_routes}]
  - id: never
    question: Can I fly from Berlin to Lisbon directly?
    critical: %s
    checks: [{tool_called: find_airports}]
"""


async def evaluate(tmp_path, monkeypatch, critical, telemetry=None, **settings_kw):
    cases = tmp_path / "cases.yaml"
    cases.write_text(CASES % critical, encoding="utf-8")
    if telemetry:
        monkeypatch.setattr(bootstrap, "build_telemetry", lambda settings: telemetry)
    with StubLLM([ROUND1, ROUND2] * 4) as stub:
        settings = Settings(
            **{
                "llm_base_url": stub.url,
                "secrets": Secrets(api_key="k"),
                "eval_trials": 2,
                "eval_min_pass_rate": 0.4,
                **settings_kw,
            }
        )
        code = await bootstrap._evaluate(
            settings, cases, tmp_path / "reports", build_server(discovery())
        )
    (path,) = (tmp_path / "reports").glob("*.json")
    return code, json.loads(path.read_text(encoding="utf-8"))


async def test_the_eval_runs_every_trial_and_the_exit_code_uses_the_pass_rate(
    tmp_path, monkeypatch
):
    code, report = await evaluate(tmp_path, monkeypatch, "false")
    assert code == 0 and report["trials"] == 2 and len(report["results"]) == 4
    assert report["pass_rate"] == 0.5 and report["critical_failures"] == []
    assert [r["trial"] for r in report["results"]] == [1, 1, 2, 2]


async def test_a_critical_failure_fails_the_exit_code_despite_the_pass_rate(tmp_path, monkeypatch):
    code, report = await evaluate(tmp_path, monkeypatch, "true")
    assert code == 1 and report["critical_failures"] == ["never"] and report["pass_rate"] == 0.5


async def test_the_eval_syncs_the_dataset_and_files_turns_under_it(tmp_path, monkeypatch):
    telemetry = RecordingTelemetry()
    synced = []

    def fake_sync(*args):
        synced.append(args)
        return "ds-9"

    monkeypatch.setattr(bootstrap.langfuse_datasets, "sync_dataset", fake_sync)
    keys = Secrets(api_key="k", langfuse_public_key="pk", langfuse_secret_key="sk")
    await evaluate(
        tmp_path, monkeypatch, "false", telemetry,
        otlp_endpoint="http://x", secrets=keys, llm_model="m/x",
    )  # fmt: skip
    assert synced[0][:5] == (
        "https://cloud.langfuse.com",
        "pk",
        "sk",
        "route-assistant-regression",
        synced[0][4],
    )
    assert [c.id for c in synced[0][4]] == ["finds", "never"]
    exp = telemetry.turns[0]["ctx"].experiment
    assert exp.dataset_id == "ds-9" and exp.metadata == {
        "prompt_version": "v5",
        "model": "m/x",
    }
    assert telemetry.flushed == 1 and telemetry.batches  # scores were posted


async def test_no_dataset_sync_without_scores(tmp_path, monkeypatch):
    def forbidden(*args):
        raise AssertionError("must not sync")

    monkeypatch.setattr(bootstrap.langfuse_datasets, "sync_dataset", forbidden)
    telemetry = RecordingTelemetry()
    await evaluate(tmp_path, monkeypatch, "false", telemetry)
    assert telemetry.turns[0]["ctx"].experiment.dataset_id == ""


# --- prompt link ----------------------------------------------------------------------------------

NAME, VERSION = "langfuse.observation.prompt.name", "langfuse.observation.prompt.version"


def child_attributes(traced, ctx=CTX):
    telemetry, tracer, exp = traced
    with telemetry.turn(ctx, "q"), tracer.start_as_current_span("llm"):
        pass
    return span(exp, "llm").attributes, span(exp, "chat_turn").attributes


def test_child_spans_carry_the_prompt_name_and_an_integer_version_after_link_prompt(traced):
    traced[0].link_prompt("route-assistant-system", 7)
    child, turn = child_attributes(traced)
    assert child[NAME] == "route-assistant-system" and child[VERSION] == 7
    assert type(child[VERSION]) is int
    assert NAME not in turn  # only the spans below the turn are generations


def test_nothing_is_linked_before_link_prompt_or_for_version_zero(traced):
    assert not [k for k in child_attributes(traced)[0] if "prompt" in k]
    traced[0].link_prompt("route-assistant-system", 0)
    assert not [k for k in child_attributes(traced)[0] if "prompt" in k]
    traced[0].link_prompt("route-assistant-system", 2)
    traced[0].link_prompt("route-assistant-system", 0)  # a later failure unlinks again
    assert not [k for k in child_attributes(traced)[0] if "prompt" in k]


def test_prompt_and_experiment_entries_share_the_baggage(traced):
    traced[0].link_prompt("p", 3)
    child, _ = child_attributes(traced, TurnContext("s", (), EXPERIMENT))
    assert child[VERSION] == 3 and child["langfuse.experiment.id"] == "run-t1"


# --- prompt sync wiring ------------------------------------------------------------


class LinkRecorder(OtelTelemetry):
    def __init__(self):
        super().__init__()
        self.linked: list[tuple[str, int]] = []

    def link_prompt(self, name, version):
        self.linked.append((name, version))


def wire(monkeypatch, telemetry, sync):
    monkeypatch.setattr(bootstrap, "build_telemetry", lambda settings: telemetry)
    monkeypatch.setattr(bootstrap.langfuse_prompts, "sync_prompt", sync)


async def test_the_app_syncs_in_the_background_links_the_version_and_uses_the_environment(
    monkeypatch,
):
    telemetry, calls = LinkRecorder(), []

    def sync(*args):
        calls.append(args)
        return 6

    wire(monkeypatch, telemetry, sync)
    with StubLLM([ROUND1, ROUND2]) as stub:
        env = {**LIVE_ENV, "LLM_BASE_URL": stub.url, "API_KEY": "k"}
        settings = Settings.from_env(
            {**env, "OTEL_RESOURCE_ATTRIBUTES": "deployment.environment=Production"}
        )
        app = create_app(settings, mcp_target=build_server(discovery()))
        async with app.router.lifespan_context(app):
            await post_chat(app)
            for _ in range(50):  # the background task finishes on its own
                if telemetry.linked:
                    break
                await asyncio.sleep(0.02)
    assert telemetry.linked == [("route-assistant-system", 6)]
    base, pk, sk, name, text, label, file_version = calls[0]
    assert (base, pk, sk, name) == (
        "https://cloud.langfuse.com",
        "a",
        "b",
        "route-assistant-system",
    )
    assert (
        text == settings.prompt_text()
        and label == "production"
        and file_version == settings.prompt_version
    )


@pytest.mark.parametrize("behaviour", ["hang", "zero", "raise"])
async def test_the_app_starts_and_serves_when_the_sync_hangs_or_fails(monkeypatch, behaviour):
    telemetry, release = LinkRecorder(), threading.Event()

    def sync(*args):
        if behaviour == "hang":
            release.wait(10)
        if behaviour == "raise":
            raise RuntimeError("langfuse down")
        return 0

    wire(monkeypatch, telemetry, sync)
    try:
        with StubLLM([ROUND1, ROUND2]) as stub:
            settings = Settings.from_env({**LIVE_ENV, "LLM_BASE_URL": stub.url, "API_KEY": "k"})
            app = create_app(settings, mcp_target=build_server(discovery()))
            async with app.router.lifespan_context(app):  # returns although the sync hangs
                resp = await post_chat(app)
                assert "event: final" in resp.text
    finally:
        release.set()
    assert telemetry.linked == []


async def test_the_prompt_is_not_synced_with_scores_off(monkeypatch, prompt_sync):
    wire(monkeypatch, RecordingTelemetry(), lambda *a: prompt_sync.append(a) or 1)
    with StubLLM([ROUND1, ROUND2]) as stub:
        env = {k: v for k, v in LIVE_ENV.items() if "LANGFUSE" not in k}
        settings = Settings.from_env({**env, "LLM_BASE_URL": stub.url, "API_KEY": "k"})
        app = create_app(settings, mcp_target=build_server(discovery()))
        async with app.router.lifespan_context(app):
            await post_chat(app)
    assert prompt_sync == []


async def test_the_eval_syncs_the_prompt_first_links_it_and_records_the_version(
    tmp_path, monkeypatch
):
    telemetry = LinkRecorder()
    telemetry.turns = []  # LinkRecorder is an OtelTelemetry: capture what the eval would trace
    wire(monkeypatch, telemetry, lambda *a: 9)
    monkeypatch.setattr(bootstrap.langfuse_datasets, "sync_dataset", lambda *a: "ds")
    contexts = []
    real_turn = telemetry.turn

    def turn(ctx, input):  # noqa: A002
        contexts.append(ctx)
        return real_turn(ctx, input)

    telemetry.turn = turn
    keys = Secrets(api_key="k", langfuse_public_key="pk", langfuse_secret_key="sk")
    await evaluate(tmp_path, monkeypatch, "false", None, otlp_endpoint="http://x", secrets=keys)
    assert telemetry.linked == [("route-assistant-system", 9)]
    assert contexts[0].experiment.metadata["langfuse_prompt_version"] == "9"
    assert contexts[0].experiment.metadata["prompt_version"] == "v5"


async def test_a_failed_eval_prompt_sync_adds_no_version_to_the_metadata(tmp_path, monkeypatch):
    telemetry = RecordingTelemetry()
    monkeypatch.setattr(bootstrap.langfuse_datasets, "sync_dataset", lambda *a: "ds")
    keys = Secrets(api_key="k", langfuse_public_key="pk", langfuse_secret_key="sk")
    await evaluate(
        tmp_path, monkeypatch, "false", telemetry, otlp_endpoint="http://x", secrets=keys
    )
    assert "langfuse_prompt_version" not in telemetry.turns[0]["ctx"].experiment.metadata
