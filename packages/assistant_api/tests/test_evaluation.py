import json
from pathlib import Path

import httpx
import pytest
from assistant_api.adapters.eval_cli import format_report, load_cases, write_report
from assistant_api.adapters.langfuse_datasets import sync_dataset
from assistant_api.domain import Completed, Failed, Message, Score, Token, ToolFinished, ToolStarted
from assistant_api.use_cases import SCORERS, Case, CaseResult, ChatTurn, EvalReport, RunEvaluation
from assistant_fakes import FakeAgentRuntime, RecordingTelemetry

CASES_FILE = Path(__file__).resolve().parents[3] / "evals" / "cases.yaml"


def turn(tool="find_direct_routes", status="ok", text="Yes, SXF. This is historical data (2014)."):
    return [
        ToolStarted("c1", tool, {}),
        ToolFinished(
            "c1", tool, True, "s", 1, {"status": status, "result_count": 1, "results": ["SXF"]}
        ),
        Token(text),
        Completed(),
    ]


def evaluation(events, telemetry=None, **kw):
    telemetry = telemetry or RecordingTelemetry()
    runtime = FakeAgentRuntime(events)
    return RunEvaluation(ChatTurn(runtime, telemetry, 5), telemetry, **kw), telemetry, runtime


def test_scorers_on_a_typical_turn():
    ev = turn()
    assert SCORERS["tool_called"](ev, "find_direct_routes")
    assert not SCORERS["tool_called"](ev, "find_airports")
    assert SCORERS["tool_status"](ev, {"tool": "find_direct_routes", "status": "ok"})
    assert not SCORERS["tool_status"](ev, {"tool": "find_airports", "status": "ok"})
    assert SCORERS["tool_result_contains"](ev, "SXF")
    assert SCORERS["answer_contains_any"](ev, ["sxf"])
    assert SCORERS["answer_not_contains"](ev, ["€"])
    assert SCORERS["answer_states_history"](ev, True)
    assert not SCORERS["no_tool_called"](ev, True)
    assert SCORERS["answer_short"](ev, 100)


def test_regex_scorers_are_case_insensitive_and_take_a_list():
    ev = [Token("TXL has no routes in this dataset.")]
    assert SCORERS["answer_matches_any"](ev, ["nothing", r"\bHAS NO routes\b"])
    assert not SCORERS["answer_matches_any"](ev, ["nothing", "flights"])
    assert not SCORERS["answer_not_matches"](ev, ["nothing", r"txl has no"])
    assert SCORERS["answer_not_matches"](ev, ["nothing", "flights"])
    assert SCORERS["answer_not_matches"](ev, [])
    assert not SCORERS["answer_matches_any"](ev, [])


async def test_run_evaluation_scores_cases_and_posts_one_batch_per_trace():
    good = Case(
        "good", "q", (("tool_called", "find_direct_routes"), ("answer_states_history", True))
    )
    bad = Case("bad", "q", (("tool_called", "find_airports"),))
    run, telemetry, _ = evaluation(turn())
    report = await run([good, bad], "r1")
    assert [r.passed for r in report.results] == [True, False]
    assert report.pass_rate == 0.5
    assert report.results[1].scores == {"completed": True, "tool_called": False}
    assert telemetry.turns[0]["ctx"].tags == ("eval:r1", "good")
    assert telemetry.turns[0]["ctx"].session_id == "eval-r1-good"
    assert len(telemetry.batches) == 2
    first, second = telemetry.batches
    assert first["trace_id"] == telemetry.turns[0]["trace_id"] == report.results[0].trace_id
    assert first["observation_id"] == telemetry.turns[0]["observation_id"]
    assert first["scores"] == [
        Score("eval_completed", True),
        Score("eval_tool_called", True),
        Score("eval_answer_states_history", True),
        Score("eval_case_passed", True),
        Score("turn_outcome", "answered"),
        Score("tool_budget_exhausted", False),
        Score("preamble_leak", False),
    ]
    assert Score("eval_tool_called", False) in second["scores"]
    assert Score("eval_case_passed", False) in second["scores"]


async def test_a_repeated_check_must_hold_every_time_even_when_the_first_fails():
    case = Case("c", "q", (("tool_called", "find_airports"), ("tool_called", "find_direct_routes")))
    run, telemetry, _ = evaluation(turn())
    report = await run([case], "r")
    assert report.results[0].scores == {"completed": True, "tool_called": False}
    assert report.results[0].passed is False
    assert Score("eval_tool_called", False) in telemetry.scores
    swapped = Case(
        "c", "q", (("tool_called", "find_direct_routes"), ("tool_called", "find_airports"))
    )
    assert (await run([swapped], "r")).results[0].scores["tool_called"] is False


async def test_a_failed_turn_fails_the_case_and_still_sends_scores():
    run, telemetry, _ = evaluation([Token("a"), Failed("runtime_error", "x", True)])
    report = await run([Case("c", "q", ())], "r")
    result = report.results[0]
    assert result.passed is False and result.scores == {"completed": False}
    assert result.trace_id == telemetry.turns[0]["trace_id"]
    (batch,) = telemetry.batches
    assert batch["trace_id"] == result.trace_id
    assert batch["observation_id"] == telemetry.turns[0]["observation_id"]
    assert batch["scores"] == [
        Score("eval_completed", False),
        Score("eval_case_passed", False),
        Score("turn_outcome", "failed"),
        Score("tool_budget_exhausted", False),
    ]


async def test_every_trial_is_an_experiment_run_item():
    case = Case("c1", "q", (("tool_called", "find_direct_routes"),), note="why")
    run, telemetry, _ = evaluation(
        turn(), dataset_id="ds1", metadata={"model": "m", "prompt_version": "v1"}
    )
    report = await run([case, Case("c2", "q", ())], "r7", trials=2)
    assert report.trials == 2
    assert [(r.case_id, r.trial) for r in report.results] == [
        ("c1", 1), ("c2", 1), ("c1", 2), ("c2", 2),
    ]  # fmt: skip
    ctxs = [t["ctx"] for t in telemetry.turns]
    assert [c.experiment.id for c in ctxs] == ["r7-t1", "r7-t1", "r7-t2", "r7-t2"]
    exp = ctxs[0].experiment
    assert (
        exp.name == "r7-t1"
        and exp.dataset_id == "ds1"
        and exp.metadata
        == {
            "model": "m",
            "prompt_version": "v1",
        }
    )
    assert exp.item_id == "route-assistant-regression:c1"
    assert json.loads(exp.expected_output) == {
        "checks": [{"tool_called": "find_direct_routes"}],
        "note": "why",
    }
    assert ctxs[0].session_id == "eval-r7-c1" and ctxs[0].tags == ("eval:r7", "c1")
    assert len(telemetry.batches) == 4


async def test_a_case_history_is_passed_to_the_runtime_and_the_scorers():
    history = (Message("user", "Berlin to Lisbon?"), Message("assistant", "Yes, SXF."))
    case = Case("c", "And back?", (), history)
    events = [Token("Back: (LIS) to (SXF)"), Completed()]
    run, telemetry, runtime = evaluation(events)
    await run([case], "r")
    assert runtime.calls[0][0] == list(history) and runtime.calls[0][1] == "And back?"
    got = {s.name: s for s in telemetry.scores}
    assert got["codes_grounded"].value is False and got["codes_grounded"].comment == "missing: LIS"


async def test_max_tool_calls_reaches_the_budget_score():
    run, telemetry, _ = evaluation(turn(), max_tool_calls=1)
    await run([Case("c", "q", ())], "r")
    assert Score("tool_budget_exhausted", True) in telemetry.scores


def result(case_id, passed, critical=False, trial=1):
    return CaseResult(case_id, passed, {}, "", trial=trial, critical=critical)


def test_report_pass_rate_critical_failures_and_gate():
    report = EvalReport(
        "r",
        [result("a", True), result("a", False), result("b", True, True), result("b", True, True)],
        trials=2,
    )
    assert report.pass_rate == 0.75 and report.critical_failures == []
    assert report.ok(0.75) and not report.ok(0.8)
    report.results.append(result("c", False, True, 1))
    report.results.append(result("c", True, True, 2))  # one failed trial is enough
    assert report.critical_failures == ["c"]
    assert not report.ok(0.0)  # a critical failure fails the run whatever the rate
    assert EvalReport("empty").pass_rate == 0.0


async def test_a_critical_case_failing_in_one_trial_only_fails_the_run():
    case = Case("c", "q", (("answer_contains_any", ["trial"]),), critical=True)
    outputs = iter([[Token("trial one"), Completed()], [Token("nope"), Completed()]])

    class Alternating(FakeAgentRuntime):
        async def stream(self, history, message, ctx):
            self.events = next(outputs)
            async for event in super().stream(history, message, ctx):
                yield event

    telemetry = RecordingTelemetry()
    run = RunEvaluation(ChatTurn(Alternating(), telemetry, 5), telemetry)
    report = await run([case], "r", trials=2)
    assert [r.passed for r in report.results] == [True, False]
    assert report.critical_failures == ["c"] and report.pass_rate == 0.5
    assert not report.ok(0.5)


# --- cases file, report -------------------------------------------------------------------------


def test_the_shipped_cases_load_and_have_15_to_30_entries():
    cases = load_cases(CASES_FILE)
    assert 15 <= len(cases) <= 30
    assert len({c.id for c in cases}) == len(cases)


def test_cases_parse_history_critical_and_note(tmp_path):
    f = tmp_path / "c.yaml"
    f.write_text(
        """
cases:
  - id: a
    question: And back?
    history:
      - {role: user, content: 'Berlin to Lisbon?'}
      - {role: assistant, content: Yes.}
    critical: true
    note: why
    checks:
      - answer_not_matches: ['no routes']
  - id: b
    question: q
    checks: [{no_tool_called: true}]
""",
        encoding="utf-8",
    )
    a, b = load_cases(f)
    assert a.history == (Message("user", "Berlin to Lisbon?"), Message("assistant", "Yes."))
    assert a.critical is True and a.note == "why"
    assert a.checks == (("answer_not_matches", ["no routes"]),)
    assert b.history == () and b.critical is False and b.note == ""


def test_unknown_check_is_rejected(tmp_path):
    f = tmp_path / "c.yaml"
    f.write_text(
        "cases:\n  - id: a\n    question: q\n    checks:\n      - nope: 1\n", encoding="utf-8"
    )
    with pytest.raises(ValueError, match="unknown check"):
        load_cases(f)


async def test_report_formatting_and_json_show_trials_and_critical_failures(tmp_path):
    run, _, _ = evaluation(turn())
    cases = [
        Case("good", "q", (("tool_called", "find_direct_routes"),)),
        Case("risky", "q", (("tool_called", "find_airports"),), critical=True),
    ]
    report = await run(cases, "r9", trials=2)
    text = format_report(report)
    assert "Pass rate: 2/4 = 50%" in text and "2 trial(s)" in text
    assert "t2" in text and "Critical failures: risky" in text
    body = json.loads(write_report(report, tmp_path).read_text(encoding="utf-8"))
    assert body["pass_rate"] == 0.5 and body["trials"] == 2
    assert body["critical_failures"] == ["risky"]
    assert [(r["case_id"], r["trial"], r["critical"]) for r in body["results"]][:3] == [
        ("good", 1, False), ("risky", 1, True), ("good", 2, False),
    ]  # fmt: skip


# --- dataset sync ---------------------------------------------------------------------------------


def test_sync_dataset_creates_the_dataset_and_one_item_per_case():
    seen: list[httpx.Request] = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, json={"id": "ds-1"})

    cases = [
        Case("a", "q1", (("tool_called", "x"),), (Message("user", "h"),), True, "n"),
        Case("b", "q2", ()),
    ]
    got = sync_dataset("https://lf.example/", "pk", "sk", "ds", cases, httpx.MockTransport(handler))
    assert got == "ds-1"
    assert [(r.method, r.url.path) for r in seen] == [
        ("POST", "/api/public/v2/datasets"),
        ("POST", "/api/public/dataset-items"),
        ("POST", "/api/public/dataset-items"),
    ]
    assert all(r.headers["authorization"].startswith("Basic ") for r in seen)
    assert json.loads(seen[0].content)["name"] == "ds"
    assert "description" in json.loads(seen[0].content)
    assert json.loads(seen[1].content) == {
        "datasetName": "ds",
        "id": "ds:a",
        "input": {"question": "q1", "history": [{"role": "user", "content": "h"}]},
        "expectedOutput": {"checks": [{"tool_called": "x"}], "note": "n"},
        "metadata": {"critical": True},
    }
    assert json.loads(seen[2].content)["metadata"] == {"critical": False}


@pytest.mark.parametrize(
    "handler",
    [
        lambda r: httpx.Response(401),  # dataset call rejected
        lambda r: (
            httpx.Response(200, json={"id": "d"})
            if r.url.path.endswith("datasets")
            else httpx.Response(500)
        ),  # an item rejected
        lambda r: httpx.Response(200, json={"no": "id"}),
        lambda r: httpx.Response(200, text="not json"),
    ],
)
def test_dataset_sync_failure_returns_an_empty_id(handler, caplog):
    got = sync_dataset(
        "https://lf", "pk", "sk", "ds", [Case("a", "q", ())], httpx.MockTransport(handler)
    )
    assert got == "" and "dataset not synced" in caplog.text


def test_dataset_sync_survives_an_unreachable_server(caplog):
    def down(request):
        raise httpx.ConnectError("down")

    assert sync_dataset("https://lf", "pk", "sk", "ds", [], httpx.MockTransport(down)) == ""
    assert "dataset not synced" in caplog.text
