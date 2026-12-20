"""Composition root: settings -> logging -> tracing -> data -> use cases -> MCP server."""

from __future__ import annotations

import logging

from fastmcp import FastMCP

from route_mcp.adapters import mcp_server, openflights, otel
from route_mcp.config import Settings, configure_logging
from route_mcp.use_cases import RouteDiscovery

log = logging.getLogger("route_mcp")


def build(settings: Settings) -> FastMCP:
    data = openflights.load(settings.data_dir)
    version = openflights.dataset_version(settings.data_dir)
    return mcp_server.build_server(RouteDiscovery(data, version))


def main() -> None:
    settings = Settings.from_env()
    configure_logging(settings.log_level, settings.log_format)
    tracing = otel.setup_tracing()
    server = build(settings)
    log.info("route-mcp starting: transport=%s tracing=%s", settings.transport, tracing)
    if settings.transport == "stdio":
        server.run(transport="stdio", show_banner=False)
    else:
        server.run(transport="http", host=settings.host, port=settings.port, path="/mcp",
                   stateless_http=True, show_banner=False)  # fmt: skip


if __name__ == "__main__":
    main()
