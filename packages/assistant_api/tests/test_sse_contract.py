"""The documented SSE v1 transcript must validate against the wire models."""

import json
from pathlib import Path

import pytest
from assistant_api.adapters.http_api import (
    ErrorEvent,
    FinalEvent,
    TokenEvent,
    ToolCallEvent,
    ToolResultEvent,
)

MODELS = {
    "token": TokenEvent,
    "tool_call": ToolCallEvent,
    "tool_result": ToolResultEvent,
    "final": FinalEvent,
    "error": ErrorEvent,
}
TRANSCRIPT = Path(__file__).resolve().parents[3] / "docs" / "sse-v1-transcript.jsonl"


def _lines():
    return [
        json.loads(line)
        for line in TRANSCRIPT.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


@pytest.mark.parametrize("line", _lines(), ids=lambda line: line["event"])
def test_transcript_line_matches_model(line):
    model = MODELS[line["event"]].model_validate(line["data"])
    assert model.v == 1


def test_transcript_ends_with_final():
    assert _lines()[-1]["event"] == "final"
