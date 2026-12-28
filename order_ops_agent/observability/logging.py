"""Structured JSON logging with Cloud Logging severity, trace correlation, and PII scrubbing.

Includes explicit `log_agent_intent` and `log_agent_outcome` helpers so every
agent decision records both its planned intent (pre-execution) and actual result
(post-execution) under a shared correlation_id.
"""

from __future__ import annotations

import io
import logging
import sys
from typing import Any

import structlog

from order_ops_agent.observability.pii_redactor import PiiRedactor, get_pii_redactor
from order_ops_agent.observability.tracing import get_current_trace_context

_CLOUD_SEVERITY_MAP = {
    "debug": "DEBUG",
    "info": "INFO",
    "warning": "WARNING",
    "warn": "WARNING",
    "error": "ERROR",
    "critical": "CRITICAL",
}


def _add_cloud_logging_severity(
    _logger: Any, method_name: str, event_dict: dict[str, Any]
) -> dict[str, Any]:
    event_dict["severity"] = _CLOUD_SEVERITY_MAP.get(method_name.lower(), "INFO")
    return event_dict


def _inject_trace_context(
    _logger: Any, _method_name: str, event_dict: dict[str, Any]
) -> dict[str, Any]:
    trace_ctx = get_current_trace_context()
    if trace_ctx:
        event_dict.setdefault("trace_id", trace_ctx["trace_id"])
        event_dict.setdefault("span_id", trace_ctx["span_id"])
    return event_dict


def _build_pii_processor(redactor: PiiRedactor):
    def _scrub_pii(
        _logger: Any, _method_name: str, event_dict: dict[str, Any]
    ) -> dict[str, Any]:
        return redactor.redact_payload(event_dict)

    return _scrub_pii


def configure_logging(
    *,
    log_level: str = "INFO",
    stream: io.TextIOBase | None = None,
    redactor: PiiRedactor | None = None,
) -> None:
    """Configure structlog to emit PII-scrubbed, trace-correlated structured JSON logs."""
    active_redactor = redactor or get_pii_redactor()
    target_stream = stream if stream is not None else sys.stdout
    numeric_level = getattr(logging, log_level.upper(), logging.INFO)

    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.processors.TimeStamper(fmt="iso", utc=True),
            _add_cloud_logging_severity,
            _inject_trace_context,
            _build_pii_processor(active_redactor),
            structlog.processors.StackInfoRenderer(),
            structlog.processors.format_exc_info,
            structlog.processors.JSONRenderer(sort_keys=True),
        ],
        wrapper_class=structlog.make_filtering_bound_logger(numeric_level),
        context_class=dict,
        logger_factory=structlog.PrintLoggerFactory(file=target_stream),
        cache_logger_on_first_use=False,
    )


def get_logger(name: str = "novacart.order_ops_agent") -> structlog.BoundLogger:
    """Return a structured JSON logger bound with component metadata."""
    if not structlog.is_configured():
        configure_logging()
    return structlog.get_logger(name).bind(component=name)


def log_agent_intent(
    logger: structlog.BoundLogger,
    *,
    correlation_id: str,
    agent_name: str,
    action_type: str,
    intended_action: str,
    planned_args: dict[str, Any] | None = None,
    session_id: str | None = None,
    invocation_id: str | None = None,
) -> None:
    """Emit structured pre-execution log capturing the agent's intended action."""
    logger.info(
        "agent_intent_recorded",
        event_type="agent_intent",
        correlation_id=correlation_id,
        agent_name=agent_name,
        action_type=action_type,
        intended_action=intended_action,
        planned_args=planned_args or {},
        session_id=session_id,
        invocation_id=invocation_id,
    )


def log_agent_outcome(
    logger: structlog.BoundLogger,
    *,
    correlation_id: str,
    agent_name: str,
    action_type: str,
    intended_action: str,
    outcome_status: str,
    intent_matched: bool,
    latency_ms: float,
    outcome_summary: dict[str, Any] | None = None,
    error_code: str | None = None,
    session_id: str | None = None,
    invocation_id: str | None = None,
) -> None:
    """Emit structured post-execution log capturing actual outcome vs. intent."""
    log_fn = logger.error if outcome_status == "error" else logger.info
    log_fn(
        "agent_outcome_recorded",
        event_type="agent_outcome",
        correlation_id=correlation_id,
        agent_name=agent_name,
        action_type=action_type,
        intended_action=intended_action,
        outcome_status=outcome_status,
        intent_matched=intent_matched,
        latency_ms=round(latency_ms, 2),
        outcome_summary=outcome_summary or {},
        error_code=error_code,
        session_id=session_id,
        invocation_id=invocation_id,
    )
