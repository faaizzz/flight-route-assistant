"""A ~25-line stand-in for the OpenAI-compatible endpoint: replays recorded .sse streams in order.

Works whatever HTTP client the OpenAI SDK uses (httpx or httpx2), because it is a real local server.
"""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path

import uvicorn
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import Response, StreamingResponse
from starlette.routing import Route

RESEARCH = Path(__file__).resolve().parents[3] / "research"
ROUND1 = RESEARCH / "openrouter-deepseek-v4.1-flash-tool-stream.sse"
ROUND2 = RESEARCH / "openrouter-deepseek-v4.1-flash-round2-answer.sse"


class StubLLM:
    """Context manager: `with StubLLM([ROUND1, ROUND2]) as stub:` then use `stub.url`."""

    def __init__(self, replies: list[Path | bytes | int]) -> None:
        self.replies = list(replies)  # a Path/bytes is an SSE body, an int is an HTTP error status
        self.requests: list[dict] = []

        async def completions(request: Request) -> Response:
            self.requests.append(json.loads(await request.body()))
            reply = self.replies.pop(0) if self.replies else self.requests and ROUND2
            if isinstance(reply, int):
                return Response('{"error": {"message": "stub failure"}}', status_code=reply)
            body = reply.read_bytes() if isinstance(reply, Path) else reply

            async def chunks():
                for block in body.split(b"\n\n"):  # one SSE event at a time, like a real stream
                    if block.strip():
                        yield block + b"\n\n"

            return StreamingResponse(chunks(), media_type="text/event-stream")

        app = Starlette(routes=[Route("/chat/completions", completions, methods=["POST"])])
        self._server = uvicorn.Server(uvicorn.Config(app, port=0, log_level="error"))
        self.url = ""

    def __enter__(self) -> StubLLM:
        threading.Thread(target=self._server.run, daemon=True).start()
        for _ in range(100):
            if self._server.started and self._server.servers:
                port = self._server.servers[0].sockets[0].getsockname()[1]
                self.url = f"http://127.0.0.1:{port}"
                return self
            time.sleep(0.05)
        raise RuntimeError("stub LLM did not start")

    def __exit__(self, *exc: object) -> None:
        self._server.should_exit = True
