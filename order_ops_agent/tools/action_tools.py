"""High-stakes state-mutating tools with explicit Human-in-the-Loop (HITL) confirmation hooks.

Demonstrates BOTH ADK HITL mechanisms:
1. Declarative dynamic confirmation gate on `FunctionTool(issue_customer_refund,
   require_confirmation=requires_refund_human_confirmation)` for refunds >= $100
   or sensitive reason codes (`fraud_dispute`, `manual_override`).
2. Programmatic `tool_context.request_confirmation(hint=..., payload=...)` inside
   `cancel_pending_order` for high-value orders (>= $150).
"""

from __future__ import annotations

from typing import Any

from google.adk.tools import FunctionTool, ToolContext
from pydantic import ValidationError

from order_ops_agent.config import get_settings
from order_ops_agent.data.store import get_operational_store
from order_ops_agent.schemas.models import (
    CancelOrderRequest,
    CancelOrderResponse,
    EscalationPriority,
    EscalationTicketRequest,
    EscalationTicketResponse,
    OrderStatus,
    RefundExecutionRequest,
    RefundExecutionResponse,
    RefundReasonCode,
    ToolErrorResponse,
)


def requires_refund_human_confirmation(
    order_id: str,
    amount_usd: float,
    reason_code: str,
    justification: str = "",
    tool_context: ToolContext | None = None,
) -> bool:
    """Dynamic ADK HITL gate deciding whether a refund requires human approval.

    Returns True when:
    - `amount_usd` meets or exceeds `HITL_REFUND_THRESHOLD_USD` (default $100.00), OR
    - `reason_code` is `fraud_dispute` or `manual_override`.
    """
    del order_id, justification, tool_context
    settings = get_settings()
    if amount_usd >= settings.hitl_refund_threshold_usd:
        return True
    return str(reason_code) in {
        RefundReasonCode.FRAUD_DISPUTE.value,
        RefundReasonCode.MANUAL_OVERRIDE.value,
    }


def issue_customer_refund(
    order_id: str,
    amount_usd: float,
    reason_code: str,
    justification: str,
    tool_context: ToolContext | None = None,
) -> dict[str, Any]:
    """Execute a monetary refund against a verified, policy-eligible NovaCart order.

    HIGH-STAKES ACTION: Only call this tool AFTER `evaluate_refund_eligibility`
    confirms `eligible=True`. Refunds >= $100.00 or with sensitive reason codes
    (`fraud_dispute`, `manual_override`) automatically pause execution via ADK
    Human-in-the-Loop confirmation until a human operator explicitly approves.

    Args:
        order_id: Canonical order ID in format `ORD-YYYY-NNNN`.
        amount_usd: Positive USD refund amount strictly > 0 and <= $1000.00.
        reason_code: Policy reason code from `RefundReasonCode` (`damaged_item`,
            `wrong_item`, `late_delivery`, `changed_mind`, `missing_parts`,
            `fraud_dispute`, `manual_override`).
        justification: Clear 10-500 character audit rationale citing policy rules.
        tool_context: ADK runtime `ToolContext` carrying `tool_confirmation` state
            (injected automatically by ADK; never supplied by the LLM).

    Returns:
        A JSON-serializable dictionary conforming to `RefundExecutionResponse`
        (`status="ok"`, `"pending_human_approval"`, or `"rejected"`), or
        `ToolErrorResponse` with recovery guidance on schema or balance violations.
    """
    try:
        req = RefundExecutionRequest(
            order_id=order_id,
            amount_usd=amount_usd,
            reason_code=RefundReasonCode(reason_code),
            justification=justification,
        )
    except (ValidationError, ValueError) as exc:
        return ToolErrorResponse(
            error_code="INVALID_REFUND_REQUEST",
            message=f"Refund request failed strict schema validation: {exc}.",
            recovery_instructions=(
                "Ensure order_id matches ORD-YYYY-NNNN, 0 < amount_usd <= 1000, "
                "reason_code is valid, and justification is at least 10 characters. "
                "If amount exceeds $1000, escalate via `create_urgent_escalation_ticket`."
            ),
            suggested_next_tool="evaluate_refund_eligibility",
            retryable=True,
        ).model_dump()

    store = get_operational_store()
    order = store.get_order(req.order_id)
    if order is None:
        return ToolErrorResponse(
            error_code="ORDER_NOT_FOUND",
            message=f"Cannot issue refund: order '{req.order_id}' does not exist.",
            recovery_instructions=(
                "Verify the order ID via `lookup_order_details` before issuing a refund."
            ),
            suggested_next_tool="lookup_order_details",
            retryable=False,
        ).model_dump()

    remaining_balance = round(
        float(order["total_usd"]) - float(order["existing_refund_usd"]), 2
    )
    if req.amount_usd > remaining_balance:
        return ToolErrorResponse(
            error_code="REFUND_EXCEEDS_REMAINING_BALANCE",
            message=(
                f"Requested refund ${req.amount_usd:.2f} exceeds remaining order "
                f"balance of ${remaining_balance:.2f}."
            ),
            recovery_instructions=(
                "Call `calculate_refund_breakdown` to confirm the exact remaining "
                "refundable balance and re-submit with an amount <= remaining balance."
            ),
            suggested_next_tool="calculate_refund_breakdown",
            retryable=True,
        ).model_dump()

    # Defense-in-depth programmatic HITL guard when called directly or without FunctionTool wrapper
    needs_confirmation = requires_refund_human_confirmation(
        order_id=req.order_id,
        amount_usd=req.amount_usd,
        reason_code=req.reason_code.value,
        justification=req.justification,
        tool_context=tool_context,
    )
    human_approved = False
    if needs_confirmation:
        confirmation = tool_context.tool_confirmation if tool_context else None
        if confirmation is None:
            if tool_context is not None:
                tool_context.request_confirmation(
                    hint=(
                        f"Human approval required to issue ${req.amount_usd:.2f} refund "
                        f"for order {req.order_id} (reason: {req.reason_code.value})."
                    ),
                    payload={
                        "order_id": req.order_id,
                        "amount_usd": req.amount_usd,
                        "reason_code": req.reason_code.value,
                        "justification": req.justification,
                    },
                )
            return RefundExecutionResponse(
                status="pending_human_approval",
                refund_id=None,
                order_id=req.order_id,
                amount_usd=req.amount_usd,
                human_approved=False,
                message=(
                    f"Paused for Human-in-the-Loop approval: refund of ${req.amount_usd:.2f} "
                    f"for {req.order_id} requires operator sign-off before funds are disbursed."
                ),
            ).model_dump()

        if not confirmation.confirmed:
            return RefundExecutionResponse(
                status="rejected",
                refund_id=None,
                order_id=req.order_id,
                amount_usd=req.amount_usd,
                human_approved=False,
                message=(
                    f"Human operator rejected refund of ${req.amount_usd:.2f} for {req.order_id}. "
                    "Inform the customer politely and offer to open an escalation ticket if needed."
                ),
            ).model_dump()
        human_approved = True

    refund_id = store.record_refund(
        order_id=req.order_id,
        amount_usd=req.amount_usd,
        reason_code=req.reason_code.value,
        justification=req.justification,
        human_approved=human_approved,
    )

    if tool_context is not None:
        tool_context.state["last_refund_id"] = refund_id
        tool_context.state["last_refund_order_id"] = req.order_id

    return RefundExecutionResponse(
        status="ok",
        refund_id=refund_id,
        order_id=req.order_id,
        amount_usd=req.amount_usd,
        human_approved=human_approved,
        message=(
            f"Refund {refund_id} for ${req.amount_usd:.2f} on order {req.order_id} "
            f"has been recorded (human_approved={human_approved})."
        ),
    ).model_dump()


# Declarative ADK FunctionTool with dynamic HITL confirmation threshold
issue_customer_refund_tool = FunctionTool(
    func=issue_customer_refund,
    require_confirmation=requires_refund_human_confirmation,
)


def cancel_pending_order(
    order_id: str,
    cancellation_reason: str,
    tool_context: ToolContext | None = None,
) -> dict[str, Any]:
    """Cancel an unshipped NovaCart order (`pending` or `processing` status only).

    HIGH-STAKES ACTION: Orders with total >= `HITL_CANCEL_THRESHOLD_USD` (default
    $150.00) trigger a programmatic `tool_context.request_confirmation(...)` stop
    requiring explicit human confirmation before cancelling fulfillment.

    Args:
        order_id: Canonical order ID in format `ORD-YYYY-NNNN`.
        cancellation_reason: Concise 5-300 character explanation for cancellation.
        tool_context: ADK runtime `ToolContext` (injected automatically by ADK).

    Returns:
        A JSON-serializable dictionary conforming to `CancelOrderResponse`
        (`status="ok"`, `"pending_human_approval"`, or `"rejected"`), or
        `ToolErrorResponse` explaining next steps if the order already shipped.
    """
    try:
        req = CancelOrderRequest(
            order_id=order_id,
            cancellation_reason=cancellation_reason,
        )
    except ValidationError as exc:
        return ToolErrorResponse(
            error_code="INVALID_CANCEL_REQUEST",
            message=f"Order cancellation input failed validation: {exc.errors()[0]['msg']}.",
            recovery_instructions=(
                "Provide a valid ORD-YYYY-NNNN order_id and a cancellation_reason "
                "between 5 and 300 characters, then retry `cancel_pending_order`."
            ),
            suggested_next_tool="cancel_pending_order",
            retryable=True,
        ).model_dump()

    store = get_operational_store()
    order = store.get_order(req.order_id)
    if order is None:
        return ToolErrorResponse(
            error_code="ORDER_NOT_FOUND",
            message=f"Order '{req.order_id}' does not exist.",
            recovery_instructions=(
                "Use `search_customer_order_history` to verify the customer's order ID."
            ),
            suggested_next_tool="search_customer_order_history",
            retryable=False,
        ).model_dump()

    current_status = OrderStatus(order["order_status"])
    if current_status not in {OrderStatus.PENDING, OrderStatus.PROCESSING}:
        return ToolErrorResponse(
            error_code="ORDER_NOT_CANCELLABLE",
            message=(
                f"Order '{req.order_id}' is currently '{current_status.value}' and can "
                "no longer be cancelled."
            ),
            recovery_instructions=(
                "Explain to the customer that shipped/delivered orders cannot be cancelled. "
                "Offer to check refund eligibility via `evaluate_refund_eligibility` instead."
            ),
            suggested_next_tool="evaluate_refund_eligibility",
            retryable=False,
        ).model_dump()

    settings = get_settings()
    needs_hitl = float(order["total_usd"]) >= settings.hitl_cancel_threshold_usd
    human_approved = False
    if needs_hitl:
        confirmation = tool_context.tool_confirmation if tool_context else None
        if confirmation is None:
            if tool_context is not None:
                tool_context.request_confirmation(
                    hint=(
                        f"Approve cancellation of high-value order {req.order_id} "
                        f"(${order['total_usd']:.2f})? Reason: {req.cancellation_reason}"
                    ),
                    payload={
                        "order_id": req.order_id,
                        "total_usd": order["total_usd"],
                        "cancellation_reason": req.cancellation_reason,
                    },
                )
            return CancelOrderResponse(
                status="pending_human_approval",
                order_id=req.order_id,
                previous_status=current_status,
                new_status=current_status,
                human_approved=False,
                message=(
                    f"Order {req.order_id} (${order['total_usd']:.2f}) meets the high-value "
                    "cancellation threshold and is paused awaiting human operator confirmation."
                ),
            ).model_dump()

        if not confirmation.confirmed:
            return CancelOrderResponse(
                status="rejected",
                order_id=req.order_id,
                previous_status=current_status,
                new_status=current_status,
                human_approved=False,
                message=f"Human operator rejected cancellation of order {req.order_id}.",
            ).model_dump()
        human_approved = True

    prev_state, new_state = store.cancel_order(req.order_id)
    return CancelOrderResponse(
        status="ok",
        order_id=req.order_id,
        previous_status=OrderStatus(prev_state),
        new_status=OrderStatus(new_state),
        human_approved=human_approved,
        message=f"Order {req.order_id} has been cancelled prior to carrier dispatch.",
    ).model_dump()


def create_urgent_escalation_ticket(
    order_id: str,
    customer_id: str,
    priority: str,
    summary: str,
    recommended_action: str,
) -> dict[str, Any]:
    """Create a structured escalation ticket for a human Tier-2/Tier-3 specialist queue.

    Use this tool whenever a request falls outside automated policy limits (e.g.,
    refund > $1,000, suspected fraud dispute, expired return window goodwill review,
    or carrier loss investigation). Never invent ticket IDs; always return the ID
    produced by this tool.

    Args:
        order_id: Canonical order ID in format `ORD-YYYY-NNNN`.
        customer_id: Canonical customer ID in format `CUST-NNNN`.
        priority: Escalation severity level: `low`, `medium`, `high`, or `critical`.
        summary: Concise 10-400 character factual summary (must NOT include raw PII).
        recommended_action: Clear 10-400 character action proposal for the human reviewer.

    Returns:
        A JSON-serializable dictionary conforming to `EscalationTicketResponse`
        (`ticket_id`, `queue`, `sla_hours`), or `ToolErrorResponse` if arguments
        fail schema validation.
    """
    try:
        req = EscalationTicketRequest(
            order_id=order_id,
            customer_id=customer_id,
            priority=EscalationPriority(priority),
            summary=summary,
            recommended_action=recommended_action,
        )
    except (ValidationError, ValueError) as exc:
        return ToolErrorResponse(
            error_code="INVALID_ESCALATION_REQUEST",
            message=f"Escalation ticket payload failed validation: {exc}.",
            recovery_instructions=(
                "Provide valid order_id (ORD-YYYY-NNNN), customer_id (CUST-NNNN), "
                "priority in [low, medium, high, critical], and summary/recommended_action "
                "of at least 10 characters each."
            ),
            suggested_next_tool="create_urgent_escalation_ticket",
            retryable=True,
        ).model_dump()

    store = get_operational_store()
    created = store.create_escalation_ticket(
        order_id=req.order_id,
        customer_id=req.customer_id,
        priority=req.priority.value,
        summary=req.summary,
        recommended_action=req.recommended_action,
    )
    return EscalationTicketResponse(
        ticket_id=created["ticket_id"],
        order_id=req.order_id,
        priority=req.priority,
        queue=created["queue"],
        sla_hours=created["sla_hours"],
        message=(
            f"Created {req.priority.value} escalation ticket {created['ticket_id']} "
            f"in queue '{created['queue']}' (SLA: {created['sla_hours']}h)."
        ),
    ).model_dump()
