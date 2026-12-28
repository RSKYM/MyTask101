"""Category 4 Tests: Structured JSON logging, Intent vs Outcome, OTEL tracing, PII redaction."""

from __future__ import annotations

import io
import json

from google.adk.models.llm_response import LlmResponse
from google.genai import types
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from evals.run_evals import ScriptedEvalLlm
from order_ops_agent.observability.pii_redactor import PiiRedactor
from order_ops_agent.runtime import bootstrap_runtime


class _MockCloudDlpBackend:
    """Fake Cloud DLP client verifying integration path without external network calls."""

    def __init__(self) -> None:
        self.calls: list[str] = []

    def deidentify_text(self, text: str) -> tuple[str, list[str]]:
        self.calls.append(text)
        replaced = text.replace("742 Evergreen Terrace", "[STREET_ADDRESS]")
        findings = ["STREET_ADDRESS"] if replaced != text else []
        return replaced, findings


def test_pii_redactor_scrubs_with_cloud_dlp_and_regex() -> None:
    """Verify Cloud DLP + regex defense redacts addresses, emails, phones, SSNs, and cards."""
    mock_dlp = _MockCloudDlpBackend()
    redactor = PiiRedactor(
        project_id="sandbox-project",
        enable_cloud_dlp=True,
        dlp_backend=mock_dlp,
    )
    sample = (
        "Ship to 742 Evergreen Terrace, email alice@example.com, "
        "phone (415) 555-0199, card 4111-1111-1111-4242, ssn 123-45-6789."
    )
    result = redactor.redact_text(sample)
    assert result.had_pii is True
    assert result.backend_used == "cloud_dlp+regex"
    assert len(mock_dlp.calls) == 1
    assert "742 Evergreen Terrace" not in result.redacted_text
    assert "alice@example.com" not in result.redacted_text
    assert "555-0199" not in result.redacted_text
    assert "4111-1111-1111-4242" not in result.redacted_text
    assert "123-45-6789" not in result.redacted_text
    assert "[STREET_ADDRESS]" in result.redacted_text
    assert "[REDACTED_EMAIL]" in result.redacted_text
    assert "[REDACTED_PHONE]" in result.redacted_text
    assert "[REDACTED_CARD]" in result.redacted_text
    assert "[REDACTED_SSN]" in result.redacted_text


async def test_structured_json_logs_intent_outcome_and_otel_trace_linkage(
    isolated_settings,
) -> None:
    """Verify end-to-end JSON logs pair Intent & Outcome and share an OpenTelemetry trace_id."""
    log_buffer = io.StringIO()
    exporter = InMemorySpanExporter()

    fast_llm = ScriptedEvalLlm(
        [
            LlmResponse(
                content=types.Content(
                    role="model",
                    parts=[
                        types.Part(
                            function_call=types.FunctionCall(
                                id="fc-obs-1",
                                name="transfer_to_agent",
                                args={"agent_name": "parallel_order_research_agent"},
                            )
                        )
                    ],
                )
            ),
            LlmResponse(
                content=types.Content(
                    role="model",
                    parts=[
                        types.Part(
                            function_call=types.FunctionCall(
                                id="fc-obs-2",
                                name="lookup_order_details",
                                args={"order_id": "ORD-2026-1001"},
                            )
                        )
                    ],
                )
            ),
            LlmResponse(
                content=types.Content(
                    role="model",
                    parts=[
                        types.Part(
                            function_call=types.FunctionCall(
                                id="fc-obs-3",
                                name="check_shipment_tracking_status",
                                args={"order_id": "ORD-2026-1001"},
                            )
                        )
                    ],
                )
            ),
            LlmResponse(
                content=types.Content(
                    role="model",
                    parts=[types.Part.from_text(text="Order ORD-2026-1001 is delivered.")],
                )
            ),
            LlmResponse(
                content=types.Content(
                    role="model",
                    parts=[types.Part.from_text(text="Tracking NC-TRK-88001 delivered.")],
                )
            ),
        ]
    )

    rt = bootstrap_runtime(
        settings=isolated_settings,
        fast_llm=fast_llm,
        reasoning_llm=fast_llm,
        summarizer_llm=fast_llm,
        log_stream=log_buffer,
        trace_exporter=exporter,
    )

    try:
        await rt.send_message(
            user_id="CUST-0101",
            session_id="obs-sess-01",
            text="Check order ORD-2026-1001 for alice.rivera@example.com",
        )
    finally:
        await rt.close()

    # 1. Verify every log line is valid structured JSON and PII-free
    raw_lines = [line for line in log_buffer.getvalue().splitlines() if line.strip()]
    assert len(raw_lines) > 0
    parsed = [json.loads(line) for line in raw_lines]
    for record in parsed:
        assert "timestamp" in record
        assert "severity" in record
        assert "alice.rivera@example.com" not in json.dumps(record)

    # 2. Verify Intent vs. Outcome paired capture with matching correlation_id
    intents = [r for r in parsed if r.get("event_type") == "agent_intent"]
    outcomes = [r for r in parsed if r.get("event_type") == "agent_outcome"]
    assert len(intents) >= 2
    assert len(outcomes) >= 2

    tool_intents = {
        r["correlation_id"]: r
        for r in intents
        if r.get("action_type") == "tool_execution"
    }
    tool_outcomes = {
        r["correlation_id"]: r
        for r in outcomes
        if r.get("action_type") == "tool_execution"
    }
    shared_ids = set(tool_intents) & set(tool_outcomes)
    assert len(shared_ids) >= 2
    for cid in shared_ids:
        assert tool_outcomes[cid]["intent_matched"] is True
        assert tool_outcomes[cid]["latency_ms"] >= 0.0
        assert "trace_id" in tool_intents[cid]
        assert tool_intents[cid]["trace_id"] == tool_outcomes[cid]["trace_id"]

    # 3. Verify OpenTelemetry distributed spans share one trace from request to tool
    spans = exporter.get_finished_spans()
    span_names = {s.name for s in spans}
    assert "agentops.request" in span_names
    assert "agentops.tool.lookup_order_details" in span_names
    req_span = next(s for s in spans if s.name == "agentops.request")
    tool_span = next(s for s in spans if s.name == "agentops.tool.lookup_order_details")
    assert tool_span.context.trace_id == req_span.context.trace_id
    assert tool_span.parent is not None
