import json

import httpx
import pytest
from assistant_api.adapters.langfuse_prompts import PROMPT_NAME, sync_prompt

TEXT = "You are the assistant.\n"


class Langfuse:
    """A mock Langfuse prompt API: `versions` maps (label) -> prompt record, 404 when absent."""

    def __init__(self, by_label=None, post_version=5, status=None):
        self.by_label, self.post_version, self.status = by_label or {}, post_version, status
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.status:
            return httpx.Response(self.status)
        if request.method == "GET":
            record = self.by_label.get(request.url.params["label"])
            return httpx.Response(200, json=record) if record else httpx.Response(404)
        if request.method == "PATCH":
            return httpx.Response(200, json={})
        return httpx.Response(200, json={"version": self.post_version})

    def sync(self, text=TEXT, name=PROMPT_NAME, label="local"):
        return sync_prompt(
            "https://lf.example/", "pk", "sk", name, text, label, "v2", httpx.MockTransport(self)
        )

    @property
    def writes(self):
        return [r for r in self.requests if r.method != "GET"]


def test_the_labelled_version_with_the_same_text_is_reused_without_a_write():
    lf = Langfuse({"local": {"prompt": TEXT, "version": 3}})
    assert lf.sync() == 3
    assert lf.writes == [] and len(lf.requests) == 1
    request = lf.requests[0]
    assert request.url.path == "/api/public/v2/prompts/route-assistant-system"
    assert request.url.params["label"] == "local"
    assert request.headers["authorization"].startswith("Basic ")


def test_the_latest_version_with_the_same_text_only_gets_the_label():
    lf = Langfuse(
        {"local": {"prompt": "older", "version": 2}, "latest": {"prompt": TEXT, "version": 4}}
    )
    assert lf.sync() == 4
    (patch,) = lf.writes
    assert patch.method == "PATCH"
    assert patch.url.path == "/api/public/v2/prompts/route-assistant-system/versions/4"
    assert json.loads(patch.content) == {"newLabels": ["local"]}


def test_a_changed_text_creates_a_new_version():
    lf = Langfuse(
        {"local": {"prompt": "old", "version": 2}, "latest": {"prompt": "old", "version": 2}},
        post_version=3,
    )
    assert lf.sync() == 3
    (post,) = lf.writes
    assert post.method == "POST" and post.url.path == "/api/public/v2/prompts"
    assert json.loads(post.content) == {
        "type": "text",
        "name": "route-assistant-system",
        "prompt": TEXT,
        "labels": ["local"],
        "config": {"file_version": "v2"},
        "commitMessage": "Synced from system_v2.md",
    }


def test_a_missing_prompt_is_created():
    lf = Langfuse(post_version=1)  # 404 for the label and for latest
    assert lf.sync() == 1
    assert [r.method for r in lf.requests] == ["GET", "GET", "POST"]


def test_the_text_is_compared_exactly_and_the_name_is_quoted():
    lf = Langfuse({"local": {"prompt": TEXT.strip(), "version": 2}}, post_version=3)
    assert lf.sync(name="a b/c") == 3  # trailing newline differs: not the same prompt
    assert lf.requests[0].url.raw_path.startswith(b"/api/public/v2/prompts/a%20b%2Fc?")


@pytest.mark.parametrize("status", [401, 500])
def test_a_server_error_returns_zero_without_writing(status, caplog):
    lf = Langfuse(status=status)
    assert lf.sync() == 0
    assert len(lf.requests) == 1 and "prompt not synced" in caplog.text


def test_a_failing_write_returns_zero(caplog):
    def handler(request):
        return httpx.Response(404 if request.method == "GET" else 500)

    got = sync_prompt(
        "https://lf", "pk", "sk", "n", TEXT, "local", "v2", httpx.MockTransport(handler)
    )
    assert got == 0 and "prompt not synced" in caplog.text


def test_a_network_error_or_a_garbled_reply_returns_zero():
    def down(request):
        raise httpx.ConnectError("down")

    def garbled(request):
        return httpx.Response(200, text="not json")

    for handler in (down, garbled, lambda r: httpx.Response(200, json={"no": "version"})):
        got = sync_prompt(
            "https://lf", "pk", "sk", "n", TEXT, "local", "v2", httpx.MockTransport(handler)
        )
        assert got == 0
