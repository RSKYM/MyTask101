"""OpenTelemetry distributed tracing setup for end-to-end request observability.

Links parent-child spans from initial user request -> coordinator -> specialist
sub-agents -> LLM model calls -> tool execution -> asynchronous memory writes.
Supports Google Cloud Trace in GCP and Console / InMemory exporters locally.
"""

from __future__ import annotations

from opentelemetry import trace
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import (
    BatchSpanProcessor,
    ConsoleSpanExporter,
    SimpleSpanProcessor,
    SpanExporter,
)

from order_ops_agent.config import get_settings

_TRACER_NAME = "novacart.order_ops_agent"
_active_provider: TracerProvider | None = None


def configure_tracing(
    *,
    service_name: str | None = None,
    exporter_mode: str | None = None,
    custom_exporter: SpanExporter | None = None,
) -> TracerProvider:
    """Configure OpenTelemetry TracerProvider with Cloud Trace, Console, or custom exporter."""
    global _active_provider
    settings = get_settings()
    resolved_service = service_name or settings.otel_service_name
    resolved_mode = (exporter_mode or settings.otel_exporter).lower()

    resource = Resource.create(
        {
            "service.name": resolved_service,
            "service.version": "1.0.0",
            "deployment.environment": settings.app_env,
        }
    )
    provider = TracerProvider(resource=resource)

    if custom_exporter is not None:
        provider.add_span_processor(SimpleSpanProcessor(custom_exporter))
    elif resolved_mode == "cloud_trace" and settings.gcp_project_id:
        from opentelemetry.exporter.cloud_trace import CloudTraceSpanExporter

        cloud_exporter = CloudTraceSpanExporter(project_id=settings.gcp_project_id)
        provider.add_span_processor(BatchSpanProcessor(cloud_exporter))
    elif resolved_mode == "console":
        provider.add_span_processor(SimpleSpanProcessor(ConsoleSpanExporter()))

    _active_provider = provider
    # Set global provider if not already overridden, or force our managed tracer reference.
    trace.set_tracer_provider(provider)
    return provider


def get_tracer(name: str = _TRACER_NAME) -> trace.Tracer:
    """Return an OpenTelemetry Tracer bound to the active provider."""
    if _active_provider is not None:
        return _active_provider.get_tracer(name)
    return trace.get_tracer(name)


def get_current_trace_context() -> dict[str, str]:
    """Return current active OpenTelemetry trace_id and span_id for log correlation."""
    span = trace.get_current_span()
    span_ctx = span.get_span_context() if span is not None else None
    if span_ctx is None or not span_ctx.is_valid:
        return {}
    return {
        "trace_id": format(span_ctx.trace_id, "032x"),
        "span_id": format(span_ctx.span_id, "016x"),
    }
