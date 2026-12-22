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
    assert client.send_feedback("http://api", "t", 1, transport=transport()) is True
    assert client.get_health("http://api", transport())["ready"] is True


def test_feedback_payload_omits_an_empty_comment():
    seen: list = []
    client.send_feedback("http://api", "t", 0, transport=transport(seen=seen))
    client.send_feedback("http://api", "t", 0, "", transport(seen=seen))
    client.send_feedback("http://api", "t", 0, "Incomplete: no stop", transport(seen=seen))
    assert [json.loads(r.content) for r in seen] == [
        {"trace_id": "t", "value": 0},
        {"trace_id": "t", "value": 0},
        {"trace_id": "t", "value": 0, "comment": "Incomplete: no stop"},
    ]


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
        client,
        "send_feedback",
        lambda url, trace, value, comment=None: sent.append((trace, value, comment)) or True,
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
    assert replay == [("0af7651916cd43dd8448eb211c80319c", 1, None)]
    assert not at.radio and "Thanks for the feedback." in at.chat_message[1].caption[0].value


def ask_and_thumb_down(replay):
    at = AppTest.from_file(APP, default_timeout=20).run()
    at.chat_input[0].set_value("Can I fly from Berlin to Lisbon directly?").run()
    at.chat_message[1].button[1].click().run()
    return at


def test_thumbs_down_sends_at_once_then_the_form_sends_the_reason(replay):
    at = ask_and_thumb_down(replay)
    assert not at.exception
    assert replay == [("0af7651916cd43dd8448eb211c80319c", 0, None)]
    assert at.radio[0].label == "What was wrong?"
    assert at.radio[0].options == ["Wrong facts", "Incomplete", "Should have answered", "Other"]
    assert at.text_input[0].max_chars == 500
    at.radio[0].set_value("Incomplete")
    at.text_input[0].set_value("no stop shown")
    at.chat_message[1].button[0].click().run()
    assert replay[1] == ("0af7651916cd43dd8448eb211c80319c", 0, "Incomplete: no stop shown")
    assert not at.radio and "Thanks, noted." in at.chat_message[1].caption[0].value


def test_form_reason_only_and_second_chat_message_has_its_own_form(replay):
    at = ask_and_thumb_down(replay)
    at.chat_input[0].set_value("And another one?").run()
    assert len(at.radio) == 1  # only the first answer is still open; the new one has no vote
    at.radio[0].set_value("Other")
    at.chat_message[1].button[0].click().run()
    assert replay[1][2] == "Other" and not at.exception


def test_example_button_asks_the_question(replay):
    at = AppTest.from_file(APP, default_timeout=20).run()
    at.sidebar.button[0].click().run()
    assert at.chat_message[0].markdown[0].value.startswith("Can I fly from Berlin")
