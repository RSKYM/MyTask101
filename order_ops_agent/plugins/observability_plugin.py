"""ADK BasePlugin for OTEL tracing, Intent-vs-Outcome logging, and async memory."""

from __future__ import annotations

import time
import uuid
from typing import Any

from google.adk.agents.base_agent import BaseAgent
from google.adk.agents.callback_context import CallbackContext
from google.adk.agents.invocation_context import InvocationContext
from google.adk.models.llm_request import LlmRequest
from google.adk.models.llm_response import LlmResponse
from google.adk.plugins import BasePlugin
from google.adk.tools import BaseTool, ToolContext
from google.genai import types
from opentelemetry import context as otel_context
from opentelemetry.trace import Span, Status, StatusCode

from order_ops_agent.memory.async_consolidator import (
    AsyncMemoryConsolidator,
    get_memory_consolidator,
)
from order_ops_agent.observability.logging import (
    get_logger,
    log_agent_intent,
    log_agent_outcome,
)
from order_ops_agent.observability.tracing import get_tracer


class AgentOpsObservabilityPlugin(BasePlugin):
    """Unified observability plugin implementing:

    1. End-to-end OpenTelemetry distributed tracing (request -> agent -> model -> tool spans)
    2. Paired Intent vs. Outcome structured JSON logging (`event_type='agent_intent'` before
       execution, `event_type='agent_outcome'` after execution with `intent_matched` flag)
    3. Non-blocking background memory consolidation triggered on `after_run_callback`
    """

    def __init__(
        self,
        *,
        name: str = "agentops_observability_plugin",
        consolidator: AsyncMemoryConsolidator | None = None,
        auto_consolidate_sessions: bool = True,
    ) -> None:
        super().__init__(name=name)
        self._consolidator = consolidator
        self._auto_consolidate_sessions = auto_consolidate_sessions
        self._logger = get_logger("novacart.plugins.observability")
        # Track active spans and intent timing keyed by invocation/call ID
        self._run_spans: dict[str, tuple[Span, object, float]] = {}
        self._agent_spans: dict[str, tuple[Span, object, float]] = {}
        self._model_intents: dict[str, tuple[str, Span, object, float, str]] = {}
        self._tool_intents: dict[str, tuple[str, Span, object, float]] = {}

    def _get_consolidator(self) -> AsyncMemoryConsolidator:
        return self._consolidator or get_memory_consolidator()

    async def before_run_callback(
        self, *, invocation_context: InvocationContext
    ) -> types.Content | None:
        """Start root distributed trace span for the user request."""
        tracer = get_tracer()
        span = tracer.start_span("agentops.request")
        span.set_attribute("adk.invocation_id", invocation_context.invocation_id)
        span.set_attribute("adk.session_id", invocation_context.session.id)
        span.set_attribute("adk.user_id", invocation_context.session.user_id)
        token = otel_context.attach(otel_context.set_value("current_span", span))
        # Properly bind span in OpenTelemetry context so child spans inherit trace_id
        from opentelemetry import trace as otel_trace

        otel_context.detach(token)
        token = otel_context.attach(otel_trace.set_span_in_context(span))
        self._run_spans[invocation_context.invocation_id] = (
            span,
            token,
            time.perf_counter(),
        )
        self._logger.info(
            "agentops_run_started",
            invocation_id=invocation_context.invocation_id,
            session_id=invocation_context.session.id,
        )
        return None

    async def after_run_callback(
        self, *, invocation_context: InvocationContext
    ) -> None:
        """Close root trace span and trigger non-blocking background memory consolidation."""
        inv_id = invocation_context.invocation_id
        entry = self._run_spans.pop(inv_id, None)
        latency_ms = 0.0
        if entry is not None:
            span, token, started = entry
            latency_ms = round((time.perf_counter() - started) * 1000.0, 2)
            span.set_attribute("agentops.latency_ms", latency_ms)
            span.set_status(Status(StatusCode.OK))
            span.end()
            otel_context.detach(token)

        if self._auto_consolidate_sessions and invocation_context.session.events:
            consolidator = self._get_consolidator()
            consolidator.enqueue_session(invocation_context.session)

        self._logger.info(
            "agentops_run_completed",
            invocation_id=inv_id,
            session_id=invocation_context.session.id,
            latency_ms=latency_ms,
        )

    async def before_agent_callback(
        self, *, agent: BaseAgent, callback_context: CallbackContext
    ) -> types.Content | None:
        """Start child OpenTelemetry span for specialist agent execution."""
        from opentelemetry import trace as otel_trace

        tracer = get_tracer()
        key = f"{callback_context.invocation_id}:{agent.name}"
        span = tracer.start_span(f"agentops.agent.{agent.name}")
        span.set_attribute("adk.agent_name", agent.name)
        span.set_attribute("adk.invocation_id", callback_context.invocation_id)
        token = otel_context.attach(otel_trace.set_span_in_context(span))
        self._agent_spans[key] = (span, token, time.perf_counter())
        return None

    async def after_agent_callback(
        self, *, agent: BaseAgent, callback_context: CallbackContext
    ) -> types.Content | None:
        """End child OpenTelemetry span for specialist agent execution."""
        key = f"{callback_context.invocation_id}:{agent.name}"
        entry = self._agent_spans.pop(key, None)
        if entry is not None:
            span, token, started = entry
            span.set_attribute(
                "agentops.latency_ms", round((time.perf_counter() - started) * 1000.0, 2)
            )
            span.set_status(Status(StatusCode.OK))
            span.end()
            otel_context.detach(token)
        return None

    async def before_model_callback(
        self,
        *,
        callback_context: CallbackContext,
        llm_request: LlmRequest,
    ) -> LlmResponse | None:
        """Record model invocation Intent and start model span."""
        from opentelemetry import trace as otel_trace

        correlation_id = f"llm-{uuid.uuid4().hex[:10]}"
        model_name = llm_request.model or "unspecified"
        key = f"{callback_context.invocation_id}:{callback_context.agent_name}"

        tracer = get_tracer()
        span = tracer.start_span("agentops.model.call")
        span.set_attribute("gen_ai.request.model", model_name)
        span.set_attribute("adk.agent_name", callback_context.agent_name)
        span.set_attribute("agentops.correlation_id", correlation_id)
        token = otel_context.attach(otel_trace.set_span_in_context(span))
        self._model_intents[key] = (
            correlation_id,
            span,
            token,
            time.perf_counter(),
            model_name,
        )

        log_agent_intent(
            self._logger,
            correlation_id=correlation_id,
            agent_name=callback_context.agent_name,
            action_type="llm_generation",
            intended_action=f"invoke_model:{model_name}",
            planned_args={
                "model": model_name,
                "message_count": len(llm_request.contents or []),
                "available_tools": sorted((llm_request.tools_dict or {}).keys()),
            },
            session_id=callback_context.session.id,
            invocation_id=callback_context.invocation_id,
        )
        return None

    async def after_model_callback(
        self,
        *,
        callback_context: CallbackContext,
        llm_response: LlmResponse,
    ) -> LlmResponse | None:
        """Record model Outcome paired with the earlier Intent and end span."""
        key = f"{callback_context.invocation_id}:{callback_context.agent_name}"
        entry = self._model_intents.pop(key, None)
        correlation_id = f"llm-{uuid.uuid4().hex[:10]}"
        latency_ms = 0.0
        model_name = llm_response.model_version or "unspecified"

        tool_calls: list[str] = []
        if llm_response.content and llm_response.content.parts:
            for part in llm_response.content.parts:
                fc = getattr(part, "function_call", None)
                if fc and getattr(fc, "name", None):
                    tool_calls.append(fc.name)

        has_error = bool(llm_response.error_code)
        if entry is not None:
            correlation_id, span, token, started, model_name = entry
            latency_ms = (time.perf_counter() - started) * 1000.0
            span.set_attribute("agentops.latency_ms", round(latency_ms, 2))
            span.set_attribute("agentops.tool_calls_emitted", ",".join(tool_calls))
            span.set_status(
                Status(StatusCode.ERROR if has_error else StatusCode.OK)
            )
            span.end()
            otel_context.detach(token)

        log_agent_outcome(
            self._logger,
            correlation_id=correlation_id,
            agent_name=callback_context.agent_name,
            action_type="llm_generation",
            intended_action=f"invoke_model:{model_name}",
            outcome_status="error" if has_error else "ok",
            intent_matched=not has_error,
            latency_ms=latency_ms,
            outcome_summary={
                "model": model_name,
                "emitted_tool_calls": tool_calls,
                "has_text": bool(
                    llm_response.content
                    and any(
                        getattr(p, "text", None)
                        for p in (llm_response.content.parts or [])
                    )
                ),
            },
            error_code=llm_response.error_code,
            session_id=callback_context.session.id,
            invocation_id=callback_context.invocation_id,
        )
        return None

    async def before_tool_callback(
        self,
        *,
        tool: BaseTool,
        tool_args: dict[str, Any],
        tool_context: ToolContext,
    ) -> dict[str, Any] | None:
        """Capture explicit Intent BEFORE tool execution and open child tool span."""
        from opentelemetry import trace as otel_trace

        call_key = tool_context.function_call_id or f"{tool.name}:{uuid.uuid4().hex[:8]}"
        correlation_id = f"tool-{uuid.uuid4().hex[:10]}"

        tracer = get_tracer()
        span = tracer.start_span(f"agentops.tool.{tool.name}")
        span.set_attribute("adk.tool_name", tool.name)
        span.set_attribute("adk.agent_name", tool_context.agent_name)
        span.set_attribute("agentops.correlation_id", correlation_id)
        token = otel_context.attach(otel_trace.set_span_in_context(span))
        self._tool_intents[call_key] = (
            correlation_id,
            span,
            token,
            time.perf_counter(),
        )

        log_agent_intent(
            self._logger,
            correlation_id=correlation_id,
            agent_name=tool_context.agent_name,
            action_type="tool_execution",
            intended_action=tool.name,
            planned_args=dict(tool_args),
            session_id=tool_context.session.id,
            invocation_id=tool_context.invocation_id,
        )
        return None

    async def after_tool_callback(
        self,
        *,
        tool: BaseTool,
        tool_args: dict[str, Any],
        tool_context: ToolContext,
        result: dict[str, Any],
    ) -> dict[str, Any] | None:
        """Capture actual Outcome AFTER tool execution and compare with Intent."""
        del tool_args
        call_key = tool_context.function_call_id or ""
        entry = self._tool_intents.pop(call_key, None)
        correlation_id = f"tool-{uuid.uuid4().hex[:10]}"
        latency_ms = 0.0

        outcome_status = (
            str(result.get("status", "ok"))
            if isinstance(result, dict)
            else "ok"
        )
        error_code = (
            str(result.get("error_code"))
            if isinstance(result, dict) and result.get("error_code")
            else None
        )
        intent_matched = outcome_status in {"ok", "queued"}

        if entry is not None:
            correlation_id, span, token, started = entry
            latency_ms = (time.perf_counter() - started) * 1000.0
            span.set_attribute("agentops.outcome_status", outcome_status)
            span.set_attribute("agentops.intent_matched", intent_matched)
            span.set_attribute("agentops.latency_ms", round(latency_ms, 2))
            if error_code:
                span.set_attribute("agentops.error_code", error_code)
            span.set_status(
                Status(StatusCode.ERROR if outcome_status == "error" else StatusCode.OK)
            )
            span.end()
            otel_context.detach(token)

        log_agent_outcome(
            self._logger,
            correlation_id=correlation_id,
            agent_name=tool_context.agent_name,
            action_type="tool_execution",
            intended_action=tool.name,
            outcome_status=outcome_status,
            intent_matched=intent_matched,
            latency_ms=latency_ms,
            outcome_summary=result if isinstance(result, dict) else {"value": str(result)},
            error_code=error_code,
            session_id=tool_context.session.id,
            invocation_id=tool_context.invocation_id,
        )
        return None

    async def on_tool_error_callback(
        self,
        *,
        tool: BaseTool,
        tool_args: dict[str, Any],
        tool_context: ToolContext,
        error: Exception,
    ) -> dict[str, Any] | None:
        """Log failed tool outcome cleanly and return guided recovery payload to the LLM."""
        del tool_args
        call_key = tool_context.function_call_id or ""
        entry = self._tool_intents.pop(call_key, None)
        correlation_id = f"tool-{uuid.uuid4().hex[:10]}"
        latency_ms = 0.0
        if entry is not None:
            correlation_id, span, token, started = entry
            latency_ms = (time.perf_counter() - started) * 1000.0
            span.record_exception(error)
            span.set_status(Status(StatusCode.ERROR, str(error)))
            span.end()
            otel_context.detach(token)

        log_agent_outcome(
            self._logger,
            correlation_id=correlation_id,
            agent_name=tool_context.agent_name,
            action_type="tool_execution",
            intended_action=tool.name,
            outcome_status="error",
            intent_matched=False,
            latency_ms=latency_ms,
            outcome_summary={"exception": type(error).__name__},
            error_code="UNHANDLED_TOOL_EXCEPTION",
            session_id=tool_context.session.id,
            invocation_id=tool_context.invocation_id,
        )
        return {
            "status": "error",
            "error_code": "UNHANDLED_TOOL_EXCEPTION",
            "message": (
                f"Tool '{tool.name}' encountered an unexpected error "
                f"({type(error).__name__})."
            ),
            "recovery_instructions": (
                "Do not retry blindly with identical arguments. Verify inputs with a read-only "
                "lookup tool or create an escalation ticket via `create_urgent_escalation_ticket`."
            ),
            "suggested_next_tool": "create_urgent_escalation_ticket",
            "retryable": False,
        }
