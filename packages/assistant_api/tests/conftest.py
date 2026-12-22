import pytest
from assistant_api import bootstrap


@pytest.fixture(autouse=True)
def prompt_sync(monkeypatch):
    """The prompt sync never reaches a real Langfuse: calls are recorded, the result is 0."""
    calls: list[tuple] = []

    def fake(*args):
        calls.append(args)
        return 0

    monkeypatch.setattr(bootstrap.langfuse_prompts, "sync_prompt", fake)
    return calls
