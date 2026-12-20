"""LangChain v1 agent behind the AgentRuntime port.

The ONLY module that knows LangChain, LangGraph or the MCP client. Tracing is not done here:
the global OpenTelemetry instrumentation nests LangChain spans under the current turn span.
"""

from __future__ import annotations

import logging
import time
import warnings
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from typing import Any

from fastmcp import Client
from langchain.agents import create_agent
from langchain.agents.middleware import ModelCallLimitMiddleware, ToolCallLimitMiddleware
from langchain.agents.middleware.model_call_limit import ModelCallLimitExceededError
from langchain_core._api import LangChainBetaWarning
from langchain_core.messages import AIMessageChunk
from langchain_openai import ChatOpenAI

from assistant_api.config import Settings
from assistant_api.domain import (
    Completed,
    Failed,
    Message,
    Token,
    ToolFinished,
    ToolStarted,
    TurnContext,
    TurnEvent,
)

with warnings.catch_warnings():  # langchain.mcp is beta; pinned exactly in pyproject
    warnings.simplefilter("ignore", LangChainBetaWarning)
    from langchain.mcp import MCPAdapter

log = logging.getLogger(__name__)


def _text(content: Any) -> str:
    """Visible text of a message chunk: plain string, or the text blocks of a block list."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(
            b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text"
        )
    return ""


class _TurnState:
    """What the stream mapper remembers within one turn."""

    def __init__(self) -> None:
        self.started: dict[str, tuple[str, float]] = {}
        self.usage: dict[str, int] = {}


def map_chunk(mode: str, chunk: Any, state: _TurnState) -> list[TurnEvent]:
    """Map one LangGraph stream chunk (modes 'messages' and 'tools') to turn events."""
    if mode == "messages":
        message, meta = chunk
        if not isinstance(message, AIMessageChunk) or meta.get("langgraph_node") != "model":
            return []  # ToolMessages, middleware messages and reasoning are never answer text
        for key, value in (message.usage_metadata or {}).items():
            if isinstance(value, int):
                state.usage[key] = state.usage.get(key, 0) + value
        text = _text(message.content)
        return [Token(text)] if text else []
    if mode == "tools":
        event, call_id = chunk.get("event"), chunk.get("tool_call_id", "")
        if event == "tool-started":
            name = chunk.get("tool_name", "")
            state.started[call_id] = (name, time.monotonic())
            return [ToolStarted(call_id, name, dict(chunk.get("input") or {}))]
        if event in ("tool-finished", "tool-error"):
            name, t0 = state.started.pop(call_id, (chunk.get("tool_name", ""), time.monotonic()))
            ms = round((time.monotonic() - t0) * 1000)
            output = chunk.get("output")
            ok = event == "tool-finished" and getattr(output, "status", "success") != "error"
            data = (
                (getattr(output, "artifact", None) or {}).get("structured_content") if ok else None
            )
            if data:
                summary = f"{data.get('status', 'ok')}: {data.get('result_count', 0)} result(s)"
            else:
                summary = "ok" if ok else "tool error"
            return [ToolFinished(call_id, name, ok, summary, ms, data)]
    return []


class LangChainAgentRuntime:
    def __init__(self, settings: Settings, system_prompt: str, mcp_target: Any = None) -> None:
        s = settings
        self._model = ChatOpenAI(
            base_url=s.llm_base_url,
            api_key=s.secrets.api_key or "unset",
            model=s.llm_model,
            temperature=s.llm_temperature,
            max_tokens=s.llm_max_tokens,
            timeout=s.llm_timeout_seconds,
            max_retries=2,
            stream_usage=s.llm_stream_usage,
            default_headers={"HTTP-Referer": s.llm_http_referer, "X-Title": s.llm_app_title},
            extra_body={"models": [s.llm_model, *s.llm_fallback_models]}
            if s.llm_fallback_models
            else None,
            model_kwargs={"parallel_tool_calls": s.llm_parallel_tool_calls},
        )
        # our own client, because MCPAdapter(url) would apply a 300 s timeout
        self._adapter = MCPAdapter(Client(mcp_target or s.mcp_url, timeout=s.tool_timeout_seconds))
        self._system_prompt = system_prompt
        self._middleware = [
            ModelCallLimitMiddleware(run_limit=s.max_model_calls, exit_behavior="error"),
            ToolCallLimitMiddleware(run_limit=s.max_tool_calls),
        ]
        self._agent: Any = None

    @asynccontextmanager
    async def lifespan(self):
        """Open the MCP session once, load the tools once, keep both for the process lifetime."""
        async with self._adapter:
            tools = await self._adapter.list_tools()
            self._agent = create_agent(
                self._model, tools, system_prompt=self._system_prompt, middleware=self._middleware
            )
            log.info("agent ready with %d tools", len(tools))
            try:
                yield self
            finally:
                self._agent = None

    def ready(self) -> bool:
        return self._agent is not None

    async def stream(
        self, history: Sequence[Message], message: str, ctx: TurnContext
    ) -> AsyncIterator[TurnEvent]:
        state = _TurnState()
        messages = [(m.role, m.content) for m in history] + [("user", message)]
        try:
            async for mode, chunk in self._agent.astream(
                {"messages": messages}, stream_mode=["messages", "tools"]
            ):
                for event in map_chunk(mode, chunk, state):
                    yield event
        except ModelCallLimitExceededError:
            yield Failed("limit_exceeded", "The assistant needed too many steps for this question.")
            return
        yield Completed(usage=state.usage or None)
