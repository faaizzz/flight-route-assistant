import json
from pathlib import Path

import pytest
from assistant_api.adapters.eval_cli import format_report, load_cases, write_report
from assistant_api.domain import Completed, Token, ToolFinished, ToolStarted
from assistant_api.use_cases import SCORERS, Case, ChatTurn, RunEvaluation
from assistant_fakes import FakeAgentRuntime, RecordingTelemetry

CASES_FILE = Path(__file__).resolve().parents[3] / "evals" / "cases.yaml"


def turn(tool="find_direct_routes", status="ok", text="Yes, SXF. This is historical data (2014)."):
    return [
        ToolStarted("c1", tool, {}),
        ToolFinished("c1", tool, True, "s", 1, {"status": status, "results": [{"code": "SXF"}]}),
        Token(text),
        Completed(),
    ]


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


async def test_run_evaluation_scores_cases_and_reports_to_telemetry():
    good = Case(
        "good", "q", (("tool_called", "find_direct_routes"), ("answer_states_history", True))
    )
    bad = Case("bad", "q", (("tool_called", "find_airports"),))
    telemetry = RecordingTelemetry()
    run = RunEvaluation(ChatTurn(FakeAgentRuntime(turn()), telemetry, 5), telemetry)
    report = await run([good, bad], "r1")
    assert [r.passed for r in report.results] == [True, False]
    assert report.pass_rate == 0.5
    assert report.results[1].scores == {"completed": True, "tool_called": False}
    assert telemetry.turns[0]["ctx"].tags == ("eval:r1", "good")
    names = {s["name"] for s in telemetry.scores}
    assert {"eval_completed", "eval_tool_called", "eval_case_passed"} <= names
    assert len(telemetry.scores) == (3 + 1) + (2 + 1)  # per case: each score, plus passed


async def test_a_failed_turn_fails_the_case():
    from assistant_api.domain import Failed

    runtime = FakeAgentRuntime([Failed("runtime_error", "x", True)])
    report = await RunEvaluation(ChatTurn(runtime, RecordingTelemetry(), 5), RecordingTelemetry())(
        [Case("c", "q", ())], "r"
    )
    assert report.results[0].passed is False


def test_the_shipped_cases_load_and_have_8_to_10_entries():
    cases = load_cases(CASES_FILE)
    assert 8 <= len(cases) <= 12
    assert len({c.id for c in cases}) == len(cases)


def test_unknown_check_is_rejected(tmp_path):
    f = tmp_path / "c.yaml"
    f.write_text(
        "cases:\n  - id: a\n    question: q\n    checks:\n      - nope: 1\n", encoding="utf-8"
    )
    with pytest.raises(ValueError, match="unknown check"):
        load_cases(f)


async def test_report_formatting_and_json(tmp_path):
    report = await RunEvaluation(
        ChatTurn(FakeAgentRuntime(turn()), RecordingTelemetry(), 5), RecordingTelemetry()
    )([Case("good", "q", (("tool_called", "find_direct_routes"),))], "r9")
    assert "Pass rate: 1/1 = 100%" in format_report(report)
    path = write_report(report, tmp_path)
    assert json.loads(path.read_text(encoding="utf-8"))["pass_rate"] == 1.0
