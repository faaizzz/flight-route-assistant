"""OpenTelemetry Telemetry adapter: one `chat_turn` span per turn, exported over OTLP.

The backend (Langfuse, Tempo, Datadog, ...) is chosen only by the standard OTEL_* environment
variables. LangChain/LangGraph spans come from the global OpenTelemetry LangChain instrumentation
and nest under the turn span through the OTel context.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from contextlib import contextmanager
from typing import Any

from opentelemetry import trace
from opentelemetry.trace import Tracer

from assistant_api.domain import TurnContext

log = logging.getLogger(__name__)
ScoreSink = Callable[[str, str, float, "str | None"], Awaitable[None]]


def setup_otlp() -> Callable[[], None]:
    """Install the SDK provider with the OTLP/HTTP exporter (configured by OTEL_* env) and the
    LangChain instrumentation. Returns the flush function."""
    from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
    from opentelemetry.instrumentation.langchain import LangchainInstrumentor
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor

    provider = TracerProvider()  # service name, resource, sampler come from OTEL_* env
    provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
    trace.set_tracer_provider(provider)
    LangchainInstrumentor().instrument()
    return lambda: bool(provider.force_flush(5000))


class _Handle:
    def __init__(self, span: trace.Span) -> None:
        self._span = span
        self.trace_id = format(span.get_span_context().trace_id, "032x")

    def end(self, output: str, usage: dict[str, Any] | None = None) -> None:
        self._span.set_attribute("langfuse.trace.output", output)
        self._span.set_attribute("output.value", output)
        for key, value in (usage or {}).items():
            self._span.set_attribute(f"gen_ai.usage.{key}", value)


class OtelTelemetry:
    def __init__(
        self,
        *,
        score_sink: ScoreSink | None = None,
        flush: Callable[[], object] | None = None,
        tracer: Tracer | None = None,
        attributes: dict[str, str] | None = None,
    ) -> None:
        self._tracer = tracer or trace.get_tracer("assistant_api")
        self._sink = score_sink
        self._flush = flush
        self._attributes = attributes or {}

    @contextmanager
    def turn(self, ctx: TurnContext, input: str):  # noqa: A002
        attrs = {
            **self._attributes,
            "session.id": ctx.session_id,
            "langfuse.session.id": ctx.session_id,
            "langfuse.trace.input": input,
            "input.value": input,
        }
        if ctx.tags:
            attrs["langfuse.trace.tags"] = list(ctx.tags)
        with self._tracer.start_as_current_span("chat_turn", attributes=attrs) as span:
            yield _Handle(span)

    async def score(
        self, trace_id: str, name: str, value: float, comment: str | None = None
    ) -> None:
        if self._sink is None:
            log.info("score %s=%s trace=%s (no score sink configured)", name, value, trace_id)
            return
        await self._sink(trace_id, name, value, comment)

    def flush(self) -> None:
        if self._flush:
            self._flush()
