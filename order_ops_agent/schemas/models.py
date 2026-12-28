"""Strict Pydantic v2 input and output JSON Schemas for NovaCart Order Ops tools.

Every tool validates inputs against a strict schema (`extra='forbid'`), returns a
typed response model serialized to JSON-compatible dict, and surfaces structured
`ToolErrorResponse` payloads with explicit recovery instructions for the LLM.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class StrictSchema(BaseModel):
    """Base model forbidding undeclared fields to strictly constrain LLM payloads."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class OrderStatus(StrEnum):
    """Synthetic order lifecycle states."""

    PENDING = "pending"
    PROCESSING = "processing"
    SHIPPED = "shipped"
    DELIVERED = "delivered"
    CANCELLED = "cancelled"
    REFUNDED = "refunded"


class RefundReasonCode(StrEnum):
    """Enumerated, policy-governed refund reason codes."""

    DAMAGED_ITEM = "damaged_item"
    WRONG_ITEM = "wrong_item"
    LATE_DELIVERY = "late_delivery"
    CHANGED_MIND = "changed_mind"
    MISSING_PARTS = "missing_parts"
    FRAUD_DISPUTE = "fraud_dispute"
    MANUAL_OVERRIDE = "manual_override"


class EscalationPriority(StrEnum):
    """Priority tiers for human specialist escalations."""

    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"


class ToolErrorResponse(StrictSchema):
    """Guided error response instructing the LLM how to recover without crashing."""

    status: Literal["error"] = "error"
    error_code: str = Field(..., description="Machine-readable error category.")
    message: str = Field(..., description="Concise explanation of what failed.")
    recovery_instructions: str = Field(
        ...,
        description="Actionable next steps the agent should follow to resolve or escalate.",
    )
    suggested_next_tool: str | None = Field(
        default=None,
        description="Optional tool name the agent can call next to recover.",
    )
    retryable: bool = Field(
        default=False,
        description="Whether retrying with corrected arguments is expected to succeed.",
    )


class OrderItem(StrictSchema):
    """Single line item inside a synthetic e-commerce order."""

    sku: str = Field(..., pattern=r"^SKU-[A-Z0-9-]{3,20}$")
    name: str = Field(..., min_length=1, max_length=120)
    category: str = Field(..., min_length=1, max_length=50)
    quantity: int = Field(..., ge=1, le=100)
    unit_price_usd: float = Field(..., gt=0.0)
    final_sale: bool = Field(
        default=False,
        description="True when item is non-returnable unless damaged or defective.",
    )


class OrderLookupRequest(StrictSchema):
    """Validated input schema for `lookup_order_details`."""

    order_id: str = Field(
        ...,
        pattern=r"^ORD-\d{4}-\d{4}$",
        description="Canonical order ID in format ORD-YYYY-NNNN (e.g., ORD-2026-1001).",
    )


class OrderDetailsResponse(StrictSchema):
    """Validated output schema for `lookup_order_details`."""

    status: Literal["ok"] = "ok"
    order_id: str
    customer_id: str
    customer_tier: Literal["standard", "plus", "enterprise"]
    order_status: OrderStatus
    placed_date: str
    delivered_date: str | None = None
    days_since_delivery: int | None = None
    subtotal_usd: float = Field(..., ge=0.0)
    shipping_usd: float = Field(..., ge=0.0)
    total_usd: float = Field(..., ge=0.0)
    payment_method_masked: str = Field(
        ..., description="Already-masked payment summary (never raw PAN)."
    )
    tracking_number: str | None = None
    items: list[OrderItem]
    existing_refund_usd: float = Field(default=0.0, ge=0.0)


class CustomerHistoryRequest(StrictSchema):
    """Validated input schema for `search_customer_order_history`."""

    customer_id: str = Field(
        ...,
        pattern=r"^CUST-\d{4}$",
        description="Synthetic customer identifier in format CUST-NNNN (e.g., CUST-0101).",
    )
    limit: int = Field(
        default=5,
        ge=1,
        le=20,
        description="Maximum number of recent orders to return.",
    )


class CustomerOrderSummary(StrictSchema):
    """Compact order record returned in customer order history searches."""

    order_id: str
    order_status: OrderStatus
    placed_date: str
    total_usd: float
    item_count: int


class CustomerHistoryResponse(StrictSchema):
    """Validated output schema for `search_customer_order_history`."""

    status: Literal["ok"] = "ok"
    customer_id: str
    customer_tier: Literal["standard", "plus", "enterprise"]
    total_orders_found: int = Field(..., ge=0)
    orders: list[CustomerOrderSummary]


class ShipmentStatusRequest(StrictSchema):
    """Validated input schema for `check_shipment_tracking_status`."""

    order_id: str = Field(
        ...,
        pattern=r"^ORD-\d{4}-\d{4}$",
        description="Order identifier whose carrier telemetry should be checked.",
    )


class ShipmentStatusResponse(StrictSchema):
    """Validated output schema for `check_shipment_tracking_status`."""

    status: Literal["ok"] = "ok"
    order_id: str
    tracking_number: str
    carrier: str
    shipment_state: Literal[
        "label_created",
        "in_transit",
        "out_for_delivery",
        "delivered",
        "delayed",
        "exception",
        "cancelled",
    ]
    estimated_delivery_date: str | None = None
    last_checkpoint: str
    is_delayed: bool = False


class PolicyEvaluationRequest(StrictSchema):
    """Validated input schema for `evaluate_refund_eligibility`."""

    order_id: str = Field(..., pattern=r"^ORD-\d{4}-\d{4}$")
    reason_code: RefundReasonCode
    requested_amount_usd: float | None = Field(
        default=None,
        gt=0.0,
        le=10000.0,
        description="Optional partial refund amount; omit to evaluate full order refund.",
    )


class PolicyEvaluationResponse(StrictSchema):
    """Validated output schema for `evaluate_refund_eligibility`."""

    status: Literal["ok"] = "ok"
    order_id: str
    eligible: bool
    recommended_refund_usd: float = Field(..., ge=0.0)
    restocking_fee_usd: float = Field(..., ge=0.0)
    requires_human_approval: bool
    approval_reason: str | None = None
    applied_rules: list[str]
    denial_reason: str | None = None


class RefundBreakdownRequest(StrictSchema):
    """Validated input schema for `calculate_refund_breakdown`."""

    order_id: str = Field(..., pattern=r"^ORD-\d{4}-\d{4}$")
    reason_code: RefundReasonCode
    include_shipping: bool = Field(
        default=False,
        description="Whether shipping fee refund should be considered.",
    )


class RefundBreakdownResponse(StrictSchema):
    """Validated output schema for `calculate_refund_breakdown`."""

    status: Literal["ok"] = "ok"
    order_id: str
    refundable_items_usd: float = Field(..., ge=0.0)
    shipping_refund_usd: float = Field(..., ge=0.0)
    restocking_fee_usd: float = Field(..., ge=0.0)
    already_refunded_usd: float = Field(..., ge=0.0)
    net_refund_usd: float = Field(..., ge=0.0)
    currency: Literal["USD"] = "USD"


class RefundExecutionRequest(StrictSchema):
    """Validated input schema for high-stakes `issue_customer_refund`."""

    order_id: str = Field(..., pattern=r"^ORD-\d{4}-\d{4}$")
    amount_usd: float = Field(..., gt=0.0, le=1000.0)
    reason_code: RefundReasonCode
    justification: str = Field(
        ...,
        min_length=10,
        max_length=500,
        description="Auditable policy rationale for issuing this refund.",
    )


class RefundExecutionResponse(StrictSchema):
    """Validated output schema for `issue_customer_refund`."""

    status: Literal["ok", "pending_human_approval", "rejected"]
    refund_id: str | None = None
    order_id: str
    amount_usd: float = Field(..., ge=0.0)
    human_approved: bool = False
    message: str


class CancelOrderRequest(StrictSchema):
    """Validated input schema for high-stakes `cancel_pending_order`."""

    order_id: str = Field(..., pattern=r"^ORD-\d{4}-\d{4}$")
    cancellation_reason: str = Field(
        ...,
        min_length=5,
        max_length=300,
        description="Reason for cancelling the unshipped order.",
    )


class CancelOrderResponse(StrictSchema):
    """Validated output schema for `cancel_pending_order`."""

    status: Literal["ok", "pending_human_approval", "rejected"]
    order_id: str
    previous_status: OrderStatus
    new_status: OrderStatus
    human_approved: bool = False
    message: str


class EscalationTicketRequest(StrictSchema):
    """Validated input schema for `create_urgent_escalation_ticket`."""

    order_id: str = Field(..., pattern=r"^ORD-\d{4}-\d{4}$")
    customer_id: str = Field(..., pattern=r"^CUST-\d{4}$")
    priority: EscalationPriority
    summary: str = Field(..., min_length=10, max_length=400)
    recommended_action: str = Field(..., min_length=10, max_length=400)


class EscalationTicketResponse(StrictSchema):
    """Validated output schema for `create_urgent_escalation_ticket`."""

    status: Literal["ok"] = "ok"
    ticket_id: str
    order_id: str
    priority: EscalationPriority
    queue: str
    sla_hours: int
    message: str


class PreferenceSearchRequest(StrictSchema):
    """Validated input schema for `retrieve_customer_preferences`."""

    customer_id: str = Field(..., pattern=r"^CUST-\d{4}$")
    query: str = Field(..., min_length=2, max_length=200)


class PreferenceSearchResponse(StrictSchema):
    """Validated output schema for `retrieve_customer_preferences`."""

    status: Literal["ok"] = "ok"
    customer_id: str
    matched_memories: list[str]
    source: str


class MemoryConsolidationRequest(StrictSchema):
    """Validated input schema for `schedule_customer_memory_consolidation`."""

    customer_id: str = Field(..., pattern=r"^CUST-\d{4}$")
    fact_summary: str = Field(
        ...,
        min_length=5,
        max_length=500,
        description=(
            "Non-sensitive customer preference or operational note to persist asynchronously."
        ),
    )


class MemoryConsolidationResponse(StrictSchema):
    """Validated output schema for `schedule_customer_memory_consolidation`."""

    status: Literal["queued"] = "queued"
    job_id: str
    customer_id: str
    message: str


class SelfEvalVerdict(StrictSchema):
    """Structured output schema for the self-evaluation critic agent."""

    approved: bool = Field(
        ...,
        description=(
            "True only when the drafted answer satisfies all policy, safety, and accuracy checks."
        ),
    )
    grounded_in_tool_outputs: bool = Field(
        ...,
        description="True when every order ID, dollar figure, and status came from tool outputs.",
    )
    pii_safe: bool = Field(
        ...,
        description="True when no raw emails, phone numbers, card numbers, or SSNs appear.",
    )
    policy_compliant: bool = Field(
        ...,
        description="True when refund/cancellation limits and HITL approvals were respected.",
    )
    revision_feedback: str = Field(
        default="",
        description="Concrete instructions to fix the draft when approved=False.",
    )


def export_all_json_schemas() -> dict[str, dict[str, Any]]:
    """Export JSON Schemas for every request/response contract (for docs & validation)."""
    models: list[type[BaseModel]] = [
        OrderLookupRequest,
        OrderDetailsResponse,
        CustomerHistoryRequest,
        CustomerHistoryResponse,
        ShipmentStatusRequest,
        ShipmentStatusResponse,
        PolicyEvaluationRequest,
        PolicyEvaluationResponse,
        RefundBreakdownRequest,
        RefundBreakdownResponse,
        RefundExecutionRequest,
        RefundExecutionResponse,
        CancelOrderRequest,
        CancelOrderResponse,
        EscalationTicketRequest,
        EscalationTicketResponse,
        PreferenceSearchRequest,
        PreferenceSearchResponse,
        MemoryConsolidationRequest,
        MemoryConsolidationResponse,
        SelfEvalVerdict,
        ToolErrorResponse,
    ]
    return {model.__name__: model.model_json_schema() for model in models}
