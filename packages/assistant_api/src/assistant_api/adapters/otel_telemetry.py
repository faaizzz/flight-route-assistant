"""OpenTelemetry Telemetry adapter: one `chat_turn` span per turn, exported over OTLP.

The backend (Langfuse, Tempo, Datadog, ...) is chosen only by the standard OTEL_* environment
variables. LangChain/LangGraph spans come from the global OpenTelemetry LangChain instrumentation
and nest under the turn span through the OTel context.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable, Sequence
from contextlib import contextmanager
from typing import Any

from opentelemetry import baggage, context, trace
from opentelemetry.sdk.trace import SpanProcessor
from opentelemetry.trace import Tracer

from assistant_api.domain import Experiment, Score, TurnContext

log = logging.getLogger(__name__)
ScoreSink = Callable[[str, Sequence[Score], str], Awaitable[None]]
EXPERIMENT = "langfuse.experiment."
PROMPT_NAME_KEY = "langfuse.observation.prompt.name"
PROMPT_VERSION_KEY = "langfuse.observation.prompt.version"
LEVELS = {"failed": "ERROR", "cancelled": "WARNING"}


class BaggageAttributes(SpanProcessor):
    """Copies the experiment and prompt-link baggage onto every span that starts, so Langfuse files
    the LangChain and tool spans under the experiment run and links the LLM spans to the prompt."""

    def on_start(self, span: Any, parent_context: Any = None) -> None:
        for key, value in baggage.get_all(parent_context).items():
            if key.startswith(EXPERIMENT) or key == PROMPT_NAME_KEY:
                span.set_attribute(key, str(value))
            elif key == PROMPT_VERSION_KEY:
                span.set_attribute(key, int(value))  # Langfuse wants an integer here


class DropMiddlewareSpans(SpanProcessor):
    """SpanProcessor wrapper: drops the ~20 per-turn 'execute_task <X>Middleware.<hook>' spans that
    the LangChain instrumentation emits for the limit middlewares, so traces stay readable."""

    def __init__(self, inner: Any) -> None:
        self._inner = inner

    def on_start(self, span: Any, parent_context: Any = None) -> None:
        self._inner.on_start(span, parent_context)

    def _on_ending(self, span: Any) -> None:
        self._inner._on_ending(span)

    def on_end(self, span: Any) -> None:
        if "Middleware." not in span.name:
            self._inner.on_end(span)

    def shutdown(self) -> None:
        self._inner.shutdown()

    def force_flush(self, timeout_millis: int = 30000) -> bool:
        return self._inner.force_flush(timeout_millis)


def setup_otlp() -> Callable[[], None]:
    """Install the SDK provider with the OTLP/HTTP exporter (configured by OTEL_* env) and the
    LangChain instrumentation. Returns the flush function."""
    from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
    from opentelemetry.instrumentation.langchain import LangchainInstrumentor
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor

    provider = TracerProvider()  # service name, resource, sampler come from OTEL_* env
    provider.add_span_processor(BaggageAttributes())
    provider.add_span_processor(DropMiddlewareSpans(BatchSpanProcessor(OTLPSpanExporter())))
    trace.set_tracer_provider(provider)
    LangchainInstrumentor().instrument()
    return lambda: bool(provider.force_flush(5000))


class _Handle:
    def __init__(self, span: trace.Span, also: trace.Span) -> None:
        self._span = span
        self._spans = [span, also]  # `also`: the HTTP request span, the trace root in Langfuse
        self.trace_id = format(span.get_span_context().trace_id, "032x")
        self.observation_id = format(span.get_span_context().span_id, "016x")

    def end(self, output: str, usage: dict[str, Any] | None = None, outcome: str = "") -> None:
        for span in self._spans:
            span.set_attribute("langfuse.observation.output", output)
            span.set_attribute("output.value", output)
        # not gen_ai.usage.*: Langfuse would count the turn's tokens on top of the LLM spans'
        for key, value in (usage or {}).items():
            self._span.set_attribute(f"turn.usage.{key}", value)
        if outcome:
            self._span.set_attribute("turn.outcome", outcome)
        if outcome in LEVELS:
            self._span.set_attribute("langfuse.observation.level", LEVELS[outcome])


def _experiment_attributes(exp: Experiment) -> dict[str, str]:
    """What every span of the turn carries: not the root observation id (known only once the
    turn span exists) and not the expected output (it can be long)."""
    attrs = {
        f"{EXPERIMENT}id": exp.id,
        f"{EXPERIMENT}name": exp.name,
        f"{EXPERIMENT}item.id": exp.item_id,
    }
    if exp.dataset_id:
        attrs[f"{EXPERIMENT}dataset.id"] = exp.dataset_id
    for key, value in exp.metadata.items():
        attrs[f"{EXPERIMENT}metadata.{key}"] = value
    return attrs


def _with_baggage(entries: dict[str, str]) -> context.Context:
    ctx = context.get_current()
    for key, value in entries.items():
        ctx = baggage.set_baggage(key, value, ctx)
    return ctx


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
        self._prompt: dict[str, str] = {}

    def link_prompt(self, name: str, version: int) -> None:
        """From now on every turn links its LLM spans to this Langfuse prompt version."""
        self._prompt = {PROMPT_NAME_KEY: name, PROMPT_VERSION_KEY: str(version)} if version else {}

    @contextmanager
    def turn(self, ctx: TurnContext, input: str):  # noqa: A002
        attrs = {
            **self._attributes,
            "session.id": ctx.session_id,  # attribute names as in the Langfuse SDK 5.x constants
            "langfuse.trace.name": "chat_turn",
            "langfuse.observation.input": input,
            "input.value": input,
        }
        if ctx.tags:
            attrs["langfuse.trace.tags"] = list(ctx.tags)
        root = trace.get_current_span()  # the HTTP span when there is one, else a no-op span
        root.set_attributes({k: v for k, v in attrs.items() if k != "langfuse.trace.tags"})
        exp = ctx.experiment
        shared = _experiment_attributes(exp) if exp else {}  # also baggage, for the child spans
        with self._tracer.start_as_current_span(
            "chat_turn", attributes={**attrs, **shared}
        ) as span:
            handle = _Handle(span, root)
            token = None
            entries = {**shared, **self._prompt}
            if exp:
                entries[f"{EXPERIMENT}item.root_observation_id"] = handle.observation_id
                span.set_attribute(f"{EXPERIMENT}item.root_observation_id", handle.observation_id)
                span.set_attribute(f"{EXPERIMENT}item.expected_output", exp.expected_output)
            if entries:
                token = context.attach(_with_baggage(entries))
            try:
                yield handle
            finally:
                if token:
                    context.detach(token)

    async def score(self, trace_id: str, scores: Sequence[Score], observation_id: str = "") -> None:
        if self._sink is None:
            log.info(
                "scores %s trace=%s (no score sink configured)", [s.name for s in scores], trace_id
            )
            return
        await self._sink(trace_id, scores, observation_id)

    def flush(self) -> None:
        if self._flush:
            self._flush()
