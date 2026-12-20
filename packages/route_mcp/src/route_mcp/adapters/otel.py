"""OpenTelemetry setup for route-mcp: export OTLP only when an endpoint is configured.

fastmcp emits its own server spans and continues the caller's trace from the traceparent in the MCP
request _meta, so spans from this service join the assistant's trace.
"""

from __future__ import annotations

import os


def setup_tracing() -> bool:
    if not os.environ.get("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT"):
        return False  # no provider installed: the OTel API's no-op tracer makes spans free
    from opentelemetry import trace
    from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor

    provider = TracerProvider()  # resource, sampler: OTEL_SERVICE_NAME / OTEL_TRACES_SAMPLER*
    provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
    trace.set_tracer_provider(provider)
    return True
