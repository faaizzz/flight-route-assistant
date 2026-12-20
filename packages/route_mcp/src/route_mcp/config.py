"""route-mcp settings, read from environment variables (stdlib only)."""

from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True, slots=True)
class Settings:
    data_dir: Path
    transport: str  # "http" | "stdio"
    host: str
    port: int
    log_level: str
    log_format: str

    @classmethod
    def from_env(cls, env: dict[str, str] | None = None) -> Settings:
        env = dict(os.environ) if env is None else env
        return cls(
            data_dir=Path(env.get("OPENFLIGHTS_DATA_DIR") or "data/openflights"),
            transport=(env.get("ROUTE_MCP_TRANSPORT") or "http").lower(),
            host=env.get("ROUTE_MCP_HOST") or "0.0.0.0",  # noqa: S104 (container service)
            port=int(env.get("ROUTE_MCP_PORT") or 8000),
            log_level=(env.get("LOG_LEVEL") or "INFO").upper(),
            log_format=(env.get("LOG_FORMAT") or "json").lower(),
        )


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
