"""The UI client against the documented SSE v1 transcript, and the Streamlit app via AppTest."""

import json
from pathlib import Path

import httpx
import pytest
from streamlit.testing.v1 import AppTest
from ui import client

TRANSCRIPT = Path(__file__).resolve().parents[3] / "docs" / "sse-v1-transcript.jsonl"
LINES = [json.loads(x) for x in TRANSCRIPT.read_text(encoding="utf-8").splitlines() if x.strip()]
APP = str(Path(__file__).resolve().parents[1] / "src" / "ui" / "app.py")


def sse_body(lines=LINES) -> bytes:
    return "".join(
        f"event: {x['event']}\ndata: {json.dumps(x['data'])}\n\n" for x in lines
    ).encode()


def transport(status=200, body: bytes | None = None, seen: list | None = None):
    def handler(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(request)
        if request.url.path == "/healthz":
            return httpx.Response(
                200, json={"ready": True, "model": "m", "tracing": "off", "scores": "off"}
            )
        if request.url.path == "/v1/feedback":
            return httpx.Response(202, json={"status": "accepted"})
        return httpx.Response(
            status,
            content=sse_body() if body is None else body,
            headers={"content-type": "text/event-stream"},
        )

    return httpx.MockTransport(handler)


def test_stream_chat_yields_the_transcript_events():
    seen: list = []
    events = list(client.stream_chat("http://api", "s1", "q", [], transport(seen=seen)))
    assert [e for e, _ in events] == [x["event"] for x in LINES]
    assert events[-1][1]["trace_id"]
    assert json.loads(seen[0].content) == {"session_id": "s1", "message": "q", "history": []}


def test_busy_and_http_errors_become_error_events():
    ((event, data),) = client.stream_chat("http://api", "s", "q", [], transport(429, b""))
    assert event == "error" and data["code"] == "busy" and data["retryable"]
    ((event, data),) = client.stream_chat("http://api", "s", "q", [], transport(500, b""))
    assert data["code"] == "http_error"


def test_unreachable_api_is_an_error_event():
    def boom(request):
        raise httpx.ConnectError("no route")

    ((event, data),) = client.stream_chat("http://api", "s", "q", [], httpx.MockTransport(boom))
    assert event == "error" and data["code"] == "unreachable"
    assert client.get_health("http://api", httpx.MockTransport(boom)) is None


def test_feedback_and_health():
    assert client.send_feedback("http://api", "t", 1, transport()) is True
    assert client.get_health("http://api", transport())["ready"] is True


@pytest.fixture
def replay(monkeypatch):
    monkeypatch.setattr(
        client,
        "get_health",
        lambda url: {"ready": True, "model": "m", "tracing": "off", "scores": "off"},
    )
    monkeypatch.setattr(
        client, "stream_chat", lambda *a, **k: iter((x["event"], x["data"]) for x in LINES)
    )
    sent = []
    monkeypatch.setattr(
        client, "send_feedback", lambda url, trace, value: sent.append((trace, value)) or True
    )
    return sent


def test_app_renders_notice_tool_box_answer_and_feedback(replay):
    at = AppTest.from_file(APP, default_timeout=20).run()
    assert not at.exception
    assert "Historical data" in at.warning[0].value
    at.chat_input[0].set_value("Can I fly from Berlin to Lisbon directly?").run()
    assert not at.exception
    roles = [m.name for m in at.chat_message]
    assert roles == ["user", "assistant"]
    assistant = at.chat_message[1]
    assert "SXF" in " ".join(m.value for m in assistant.markdown)
    assert "Data notice" in " ".join(m.value for m in assistant.markdown)
    assert [b.label for b in assistant.button] == ["👍", "👎"]
    assistant.button[0].click().run()
    assert replay == [("0af7651916cd43dd8448eb211c80319c", 1)]


def test_example_button_asks_the_question(replay):
    at = AppTest.from_file(APP, default_timeout=20).run()
    at.sidebar.button[0].click().run()
    assert at.chat_message[0].markdown[0].value.startswith("Can I fly from Berlin")
