"""OpenTelemetry tracing for agent services (Phase 7). Off unless OTEL_EXPORTER_OTLP_ENDPOINT is set.

Incoming A2A requests continue the worker's trace; calls to OpenRouter and push callbacks are client spans.

Each service (api, worker) exports spans over OTLP/HTTP. Outgoing httpx calls (A2A to agents, GitHub,
OpenProject, the MCP gateway) carry the W3C `traceparent` header, and the agents and gateway continue the
trace, so one trace follows a workflow step from the worker through the agent and its tool calls. Spans carry
IDs and names only: never prompts, tokens or request bodies.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from opentelemetry import trace
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor, SpanExporter

_configured = False


def configure_tracing(service: str, endpoint: str, *, exporter: SpanExporter | None = None) -> bool:
    """Install the tracer provider and httpx instrumentation once. Returns False when tracing is off."""
    global _configured
    if _configured:
        return True
    if not endpoint and exporter is None:
        return False
    if exporter is None:
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter

        exporter = OTLPSpanExporter(endpoint=endpoint.rstrip("/") + "/v1/traces")
    provider = TracerProvider(
        resource=Resource.create({"service.name": service, "service.namespace": "aiep"})
    )
    provider.add_span_processor(BatchSpanProcessor(exporter))
    trace.set_tracer_provider(provider)
    from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor

    HTTPXClientInstrumentor().instrument()
    _configured = True
    return True


def instrument_app(app: Any) -> None:
    """Server spans for incoming requests (continues an incoming traceparent)."""
    from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor

    FastAPIInstrumentor.instrument_app(app, excluded_urls="health,metrics")


@contextmanager
def span(name: str, **attributes: Any) -> Iterator[Any]:
    """A span around background work (workflow runs, jobs). A no-op when tracing is off."""
    with trace.get_tracer("aiep").start_as_current_span(name) as s:
        for k, v in attributes.items():
            if v is not None:
                s.set_attribute(k, str(v))
        yield s
