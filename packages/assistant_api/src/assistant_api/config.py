"""assistant-api settings from environment variables (stdlib only).

Plain settings and secrets are separate: secrets go through load_secrets(), so a secrets manager
can replace the environment later (SECRETS_SOURCE) without touching anything else.
"""

from __future__ import annotations

import json
import logging
import os
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


def _bool(value: str) -> bool:
    return value.strip().lower() in ("1", "true", "yes", "on")


@dataclass(frozen=True, slots=True)
class Secrets:
    api_key: str = field(default="", repr=False)
    langfuse_public_key: str = field(default="", repr=False)
    langfuse_secret_key: str = field(default="", repr=False)


def load_secrets(env: dict[str, str], source: str = "env") -> Secrets:
    if source != "env":
        raise NotImplementedError(
            f"SECRETS_SOURCE={source!r}: only 'env' is implemented (see docs)"
        )
    return Secrets(
        api_key=env.get("API_KEY", ""),
        langfuse_public_key=env.get("LANGFUSE_PUBLIC_KEY", ""),
        langfuse_secret_key=env.get("LANGFUSE_SECRET_KEY", ""),
    )


def _environment(value: str) -> str:
    """deployment.environment from OTEL_RESOURCE_ATTRIBUTES ("k=v,k=v"); the .name key wins."""
    pairs = (part.split("=", 1) for part in value.split(",") if "=" in part)
    attrs = {k.strip(): v.strip() for k, v in pairs}
    return (
        attrs.get("deployment.environment.name") or attrs.get("deployment.environment") or "default"
    )


def _models(value: str) -> tuple[str, ...]:
    return tuple(m.strip() for m in value.split(",") if m.strip())


# (Settings field, environment variable, converter): the one place that maps env to settings
_ENV: list[tuple[str, str, Callable[[str], Any]]] = [
    ("llm_base_url", "LLM_BASE_URL", str), ("llm_model", "LLM_MODEL", str),
    ("llm_temperature", "LLM_TEMPERATURE", float), ("llm_max_tokens", "LLM_MAX_TOKENS", int),
    ("llm_timeout_seconds", "LLM_TIMEOUT_SECONDS", float),
    ("llm_fallback_models", "LLM_FALLBACK_MODELS", _models),
    ("llm_parallel_tool_calls", "LLM_PARALLEL_TOOL_CALLS", _bool),
    ("llm_stream_usage", "LLM_STREAM_USAGE", _bool),
    ("llm_http_referer", "LLM_HTTP_REFERER", str), ("llm_app_title", "LLM_APP_TITLE", str),
    ("mcp_url", "MCP_URL", str),
    ("tool_timeout_seconds", "ASSISTANT_TOOL_TIMEOUT_SECONDS", float),
    ("max_model_calls", "ASSISTANT_MAX_MODEL_CALLS", int),
    ("max_tool_calls", "ASSISTANT_MAX_TOOL_CALLS", int),
    ("turn_timeout_seconds", "ASSISTANT_TURN_TIMEOUT_SECONDS", float),
    ("max_history_messages", "ASSISTANT_MAX_HISTORY_MESSAGES", int),
    ("max_concurrent_turns", "ASSISTANT_MAX_CONCURRENT_TURNS", int),
    ("prompt_version", "ASSISTANT_PROMPT_VERSION", str),
    ("sse_ping_seconds", "ASSISTANT_SSE_PING_SECONDS", float),
    ("otlp_endpoint", "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT", str.strip),
    ("langfuse_base_url", "LANGFUSE_BASE_URL", lambda v: v.rstrip("/")),
    ("log_level", "LOG_LEVEL", str.upper), ("log_format", "LOG_FORMAT", str.lower),
    ("eval_min_pass_rate", "EVAL_MIN_PASS_RATE", float), ("eval_trials", "EVAL_TRIALS", int),
    ("environment", "OTEL_RESOURCE_ATTRIBUTES", _environment),
]  # fmt: skip


@dataclass(frozen=True, slots=True)
class Settings:
    # LLM (any OpenAI-v1-compatible endpoint)
    llm_base_url: str = "https://openrouter.ai/api/v1"
    llm_model: str = "deepseek/deepseek-v4.1-flash-1214"
    llm_temperature: float = 0.0
    llm_max_tokens: int = 4096
    llm_timeout_seconds: float = 60.0
    llm_fallback_models: tuple[str, ...] = ()
    llm_parallel_tool_calls: bool = True
    llm_stream_usage: bool = True
    llm_http_referer: str = "http://localhost:8501"
    llm_app_title: str = "Flight Route Discovery Assistant"
    # MCP client and limits
    mcp_url: str = "http://route-mcp:8000/mcp"
    tool_timeout_seconds: float = 5.0
    max_model_calls: int = 6
    max_tool_calls: int = 10
    # service
    turn_timeout_seconds: float = 60.0
    max_history_messages: int = 40
    max_concurrent_turns: int = 20
    prompt_version: str = "v3"
    sse_ping_seconds: float = 15.0
    # observability
    otlp_endpoint: str = ""
    langfuse_base_url: str = "https://cloud.langfuse.com"
    log_level: str = "INFO"
    log_format: str = "json"
    eval_min_pass_rate: float = 0.9
    eval_trials: int = 3
    environment: str = "default"  # deployment.environment, the Langfuse environment of scores
    secrets_source: str = "env"
    secrets: Secrets = field(default_factory=Secrets, repr=False)

    @property
    def tracing(self) -> str:
        return "otlp" if self.otlp_endpoint else "off"

    @property
    def scores(self) -> str:
        s = self.secrets  # scores attach to traces, so they need tracing on as well
        keys = s.langfuse_public_key and s.langfuse_secret_key
        return "langfuse" if keys and self.otlp_endpoint else "off"

    @classmethod
    def from_env(cls, env: dict[str, str] | None = None) -> Settings:
        e = dict(os.environ) if env is None else env
        source = e.get("SECRETS_SOURCE") or "env"
        values = {f: conv(e[key]) for f, key, conv in _ENV if e.get(key)}
        return cls(**values, secrets_source=source, secrets=load_secrets(e, source))

    def prompt_text(self) -> str:
        """The system prompt for ASSISTANT_PROMPT_VERSION, read as UTF-8 from the package."""
        path = Path(__file__).parent / "prompts" / f"system_{self.prompt_version}.md"
        return path.read_text(encoding="utf-8")


class _JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        out = {"ts": self.formatTime(record), "level": record.levelname, "logger": record.name,
               "msg": record.getMessage()}  # fmt: skip
        if record.exc_info:
            out["exc"] = self.formatException(record.exc_info)
        return json.dumps(out, ensure_ascii=False)


def configure_logging(level: str, fmt: str) -> None:
    handler = logging.StreamHandler()
    if fmt == "json":
        handler.setFormatter(_JsonFormatter())
    logging.basicConfig(level=level, handlers=[handler], force=True)
