"""Thin client for the assistant-api SSE v1 contract. No domain logic."""

from __future__ import annotations

import json
from collections.abc import Iterator
from typing import Any

import httpx
from httpx_sse import connect_sse

Event = tuple[
    str, dict[str, Any]
]  # ("token" | "tool_call" | "tool_result" | "final" | "error", data)


def _error(code: str, message: str, retryable: bool = True) -> Event:
    return "error", {"v": 1, "code": code, "message": message, "retryable": retryable}


def stream_chat(
    base_url: str,
    session_id: str,
    message: str,
    history: list[dict[str, str]],
    transport: httpx.BaseTransport | None = None,
) -> Iterator[Event]:
    """POST /v1/chat and yield SSE events. Transport problems become a local `error` event."""
    body = {"session_id": session_id, "message": message, "history": history}
    try:
        with (
            httpx.Client(
                base_url=base_url, timeout=httpx.Timeout(70, connect=5), transport=transport
            ) as c,
            connect_sse(c, "POST", "/v1/chat", json=body) as source,
        ):
            if source.response.status_code == 429:
                yield _error("busy", "The assistant is busy right now. Please retry in a moment.")
                return
            if source.response.status_code != 200:
                yield _error(
                    "http_error", f"The assistant API answered {source.response.status_code}."
                )
                return
            for sse in source.iter_sse():
                yield sse.event, json.loads(sse.data)
    except httpx.HTTPError as exc:
        yield _error("unreachable", f"Cannot reach the assistant API ({type(exc).__name__}).")


def send_feedback(
    base_url: str,
    trace_id: str,
    value: int,
    comment: str | None = None,
    transport: httpx.BaseTransport | None = None,
) -> bool:
    body = {"trace_id": trace_id, "value": value, **({"comment": comment} if comment else {})}
    try:
        with httpx.Client(base_url=base_url, timeout=5, transport=transport) as c:
            return c.post("/v1/feedback", json=body).status_code == 202
    except httpx.HTTPError:
        return False


def get_health(
    base_url: str, transport: httpx.BaseTransport | None = None
) -> dict[str, Any] | None:
    try:
        with httpx.Client(base_url=base_url, timeout=3, transport=transport) as c:
            return c.get("/healthz").json()
    except (httpx.HTTPError, ValueError):
        return None
