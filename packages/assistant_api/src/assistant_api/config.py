"""assistant-api settings from environment variables (stdlib only).

Plain settings and secrets are separate: secrets go through load_secrets(), so a secrets manager
can replace the environment later (SECRETS_SOURCE) without touching anything else.
"""

from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass, field
from pathlib import Path


def _bool(value: str | None, default: bool) -> bool:
    return default if value in (None, "") else value.strip().lower() in ("1", "true", "yes", "on")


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
    prompt_version: str = "v1"
    sse_ping_seconds: float = 15.0
    # observability
    otlp_endpoint: str = ""
    langfuse_base_url: str = "https://cloud.langfuse.com"
    log_level: str = "INFO"
    log_format: str = "json"
    eval_min_pass_rate: float = 0.9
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
        d = cls()

        def get(key: str, default: str) -> str:
            return e.get(key) or default

        source = get("SECRETS_SOURCE", d.secrets_source)
        return cls(
            llm_base_url=get("LLM_BASE_URL", d.llm_base_url),
            llm_model=get("LLM_MODEL", d.llm_model),
            llm_temperature=float(get("LLM_TEMPERATURE", str(d.llm_temperature))),
            llm_max_tokens=int(get("LLM_MAX_TOKENS", str(d.llm_max_tokens))),
            llm_timeout_seconds=float(get("LLM_TIMEOUT_SECONDS", str(d.llm_timeout_seconds))),
            llm_fallback_models=tuple(
                m.strip() for m in e.get("LLM_FALLBACK_MODELS", "").split(",") if m.strip()
            ),
            llm_parallel_tool_calls=_bool(
                e.get("LLM_PARALLEL_TOOL_CALLS"), d.llm_parallel_tool_calls
            ),
            llm_stream_usage=_bool(e.get("LLM_STREAM_USAGE"), d.llm_stream_usage),
            llm_http_referer=get("LLM_HTTP_REFERER", d.llm_http_referer),
            llm_app_title=get("LLM_APP_TITLE", d.llm_app_title),
            mcp_url=get("MCP_URL", d.mcp_url),
            tool_timeout_seconds=float(
                get("ASSISTANT_TOOL_TIMEOUT_SECONDS", str(d.tool_timeout_seconds))
            ),
            max_model_calls=int(get("ASSISTANT_MAX_MODEL_CALLS", str(d.max_model_calls))),
            max_tool_calls=int(get("ASSISTANT_MAX_TOOL_CALLS", str(d.max_tool_calls))),
            turn_timeout_seconds=float(
                get("ASSISTANT_TURN_TIMEOUT_SECONDS", str(d.turn_timeout_seconds))
            ),
            max_history_messages=int(
                get("ASSISTANT_MAX_HISTORY_MESSAGES", str(d.max_history_messages))
            ),
            max_concurrent_turns=int(
                get("ASSISTANT_MAX_CONCURRENT_TURNS", str(d.max_concurrent_turns))
            ),
            prompt_version=get("ASSISTANT_PROMPT_VERSION", d.prompt_version),
            sse_ping_seconds=float(get("ASSISTANT_SSE_PING_SECONDS", str(d.sse_ping_seconds))),
            otlp_endpoint=e.get("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT", "").strip(),
            langfuse_base_url=get("LANGFUSE_BASE_URL", d.langfuse_base_url).rstrip("/"),
            log_level=get("LOG_LEVEL", d.log_level).upper(),
            log_format=get("LOG_FORMAT", d.log_format).lower(),
            eval_min_pass_rate=float(get("EVAL_MIN_PASS_RATE", str(d.eval_min_pass_rate))),
            secrets_source=source,
            secrets=load_secrets(e, source),
        )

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
