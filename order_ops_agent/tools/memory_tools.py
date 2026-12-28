"""Long-term customer preference retrieval and async memory consolidation tools."""

from __future__ import annotations

from typing import Any

from google.adk.tools import ToolContext
from pydantic import ValidationError

from order_ops_agent.memory.async_consolidator import get_memory_consolidator
from order_ops_agent.schemas.models import (
    MemoryConsolidationRequest,
    MemoryConsolidationResponse,
    PreferenceSearchRequest,
    PreferenceSearchResponse,
    ToolErrorResponse,
)


async def retrieve_customer_preferences(
    customer_id: str,
    query: str,
    tool_context: ToolContext | None = None,
) -> dict[str, Any]:
    """Query persistent long-term memory for a customer's preferences and past context.

    Use this tool to personalize support responses with durable preferences (such
    as preferred refund method, delivery instructions, or prior case summaries)
    stored in ADK's persistent `SqliteMemoryService` or `VertexAiMemoryBankService`.

    Args:
        customer_id: Canonical NovaCart customer ID in format `CUST-NNNN`.
        query: Short natural-language search query (2-200 characters), such as
            `"refund preference"` or `"delivery instructions"`.
        tool_context: ADK runtime `ToolContext` providing `search_memory` access
            (injected automatically by ADK).

    Returns:
        A JSON-serializable dictionary conforming to `PreferenceSearchResponse`
        containing matched memory snippets, or `ToolErrorResponse` if input
        validation fails.
    """
    try:
        req = PreferenceSearchRequest(customer_id=customer_id, query=query)
    except ValidationError as exc:
        return ToolErrorResponse(
            error_code="INVALID_PREFERENCE_QUERY",
            message=f"Preference search arguments failed validation: {exc.errors()[0]['msg']}.",
            recovery_instructions=(
                "Pass a valid customer_id (CUST-NNNN) and a query of at least 2 characters, "
                "then retry `retrieve_customer_preferences`."
            ),
            suggested_next_tool="retrieve_customer_preferences",
            retryable=True,
        ).model_dump()

    matched: list[str] = []
    source = "memory_service_unavailable"
    if tool_context is not None:
        try:
            search_response = await tool_context.search_memory(
                f"{req.customer_id} {req.query}"
            )
            source = "adk_persistent_memory"
            for entry in getattr(search_response, "memories", []) or []:
                content = getattr(entry, "content", None)
                if content and getattr(content, "parts", None):
                    text_parts = [
                        part.text
                        for part in content.parts
                        if getattr(part, "text", None)
                    ]
                    if text_parts:
                        matched.append(" ".join(text_parts))
        except Exception as exc:
            return ToolErrorResponse(
                error_code="MEMORY_SEARCH_FAILED",
                message=f"Persistent memory search encountered an error: {type(exc).__name__}.",
                recovery_instructions=(
                    "Proceed without historical preferences and rely on current "
                    "session context and `lookup_order_details`."
                ),
                suggested_next_tool="lookup_order_details",
                retryable=False,
            ).model_dump()

    return PreferenceSearchResponse(
        customer_id=req.customer_id,
        matched_memories=matched,
        source=source,
    ).model_dump()


async def schedule_customer_memory_consolidation(
    customer_id: str,
    fact_summary: str,
    tool_context: ToolContext | None = None,
) -> dict[str, Any]:
    """Enqueue a non-blocking background job to redact and persist durable customer memory.

    Use this tool when a customer states a durable preference (e.g., prefers store
    credit or portal notifications) or when a complex resolution should be remembered
    across future sessions. Consolidation runs asynchronously in a background worker
    with mandatory PII scrubbing so the live conversation turn never blocks.

    Args:
        customer_id: Canonical NovaCart customer ID in format `CUST-NNNN`.
        fact_summary: Concise 5-500 character summary of the durable operational
            preference or outcome to store (raw PII is automatically redacted).
        tool_context: ADK runtime `ToolContext` (injected automatically by ADK).

    Returns:
        A JSON-serializable dictionary conforming to `MemoryConsolidationResponse`
        (`status="queued"` with background `job_id`), or `ToolErrorResponse` if
        arguments fail schema validation.
    """
    try:
        req = MemoryConsolidationRequest(
            customer_id=customer_id,
            fact_summary=fact_summary,
        )
    except ValidationError as exc:
        return ToolErrorResponse(
            error_code="INVALID_MEMORY_JOB",
            message=f"Memory consolidation input failed validation: {exc.errors()[0]['msg']}.",
            recovery_instructions=(
                "Provide customer_id in CUST-NNNN format and a fact_summary between "
                "5 and 500 characters, then retry `schedule_customer_memory_consolidation`."
            ),
            suggested_next_tool="schedule_customer_memory_consolidation",
            retryable=True,
        ).model_dump()

    consolidator = get_memory_consolidator()
    user_id = req.customer_id
    app_name = "order_ops_agent"
    if tool_context is not None:
        inv = tool_context.get_invocation_context()
        if inv and inv.session:
            user_id = inv.session.user_id or req.customer_id
            app_name = inv.session.app_name or app_name

    job_id = consolidator.enqueue_fact(
        app_name=app_name,
        user_id=user_id,
        customer_id=req.customer_id,
        raw_fact=req.fact_summary,
    )
    return MemoryConsolidationResponse(
        job_id=job_id,
        customer_id=req.customer_id,
        message=(
            f"Queued non-blocking async memory consolidation job {job_id} "
            "(PII redaction runs before persistence)."
        ),
    ).model_dump()
