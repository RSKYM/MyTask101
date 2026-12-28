"""Read-only order lookup, customer history, and shipment telemetry tools.

Every tool validates inputs and outputs with strict Pydantic JSON schemas and
returns actionable recovery instructions on validation or lookup failures.
"""

from __future__ import annotations

from typing import Any

from pydantic import ValidationError

from order_ops_agent.data.store import get_operational_store
from order_ops_agent.schemas.models import (
    CustomerHistoryRequest,
    CustomerHistoryResponse,
    CustomerOrderSummary,
    OrderDetailsResponse,
    OrderItem,
    OrderLookupRequest,
    OrderStatus,
    ShipmentStatusRequest,
    ShipmentStatusResponse,
    ToolErrorResponse,
)


def lookup_order_details(order_id: str) -> dict[str, Any]:
    """Retrieve complete order metadata, line items, and refund balance for a single order.

    Use this tool whenever a customer references an order identifier and you need
    authoritative item prices, delivery timestamps, final-sale flags, customer tier,
    or existing refund amounts before answering questions or evaluating refund policy.

    Args:
        order_id: Canonical NovaCart order ID matching `ORD-YYYY-NNNN`
            (for example, `ORD-2026-1001`). Must not be empty or contain spaces.

    Returns:
        A JSON-serializable dictionary conforming to `OrderDetailsResponse` on success
        (`status="ok"` with items, totals, customer_tier, and order_status), or
        `ToolErrorResponse` (`status="error"`) with `recovery_instructions` and a
        `suggested_next_tool` if the ID format is invalid or the order does not exist.
    """
    try:
        req = OrderLookupRequest(order_id=order_id)
    except ValidationError as exc:
        return ToolErrorResponse(
            error_code="INVALID_ORDER_ID_FORMAT",
            message=f"Order ID '{order_id}' failed schema validation: {exc.errors()[0]['msg']}.",
            recovery_instructions=(
                "Confirm the exact order ID in format ORD-YYYY-NNNN (e.g., ORD-2026-1001). "
                "If the customer only shared their customer ID (CUST-NNNN), call "
                "`search_customer_order_history` first to locate valid order IDs."
            ),
            suggested_next_tool="search_customer_order_history",
            retryable=True,
        ).model_dump()

    store = get_operational_store()
    record = store.get_order(req.order_id)
    if record is None:
        return ToolErrorResponse(
            error_code="ORDER_NOT_FOUND",
            message=f"No order matching '{req.order_id}' exists in the operational database.",
            recovery_instructions=(
                "Do not fabricate order details. Ask the customer to double-check their "
                "order number or request their customer ID (CUST-NNNN) so you can call "
                "`search_customer_order_history`."
            ),
            suggested_next_tool="search_customer_order_history",
            retryable=False,
        ).model_dump()

    response = OrderDetailsResponse(
        order_id=record["order_id"],
        customer_id=record["customer_id"],
        customer_tier=record["customer_tier"],
        order_status=OrderStatus(record["order_status"]),
        placed_date=record["placed_date"],
        delivered_date=record["delivered_date"],
        days_since_delivery=record["days_since_delivery"],
        subtotal_usd=record["subtotal_usd"],
        shipping_usd=record["shipping_usd"],
        total_usd=record["total_usd"],
        payment_method_masked=record["payment_method_masked"],
        tracking_number=record["tracking_number"],
        items=[OrderItem(**item) for item in record["items"]],
        existing_refund_usd=record["existing_refund_usd"],
    )
    return response.model_dump()


def search_customer_order_history(customer_id: str, limit: int = 5) -> dict[str, Any]:
    """List recent orders and membership tier for a given synthetic customer account.

    Use this tool when a user does not know their order ID, wants an overview of
    recent purchases, or when `lookup_order_details` returned `ORDER_NOT_FOUND` and
    you need to discover valid order IDs belonging to the customer.

    Args:
        customer_id: Canonical NovaCart customer ID matching `CUST-NNNN`
            (for example, `CUST-0101`).
        limit: Maximum number of recent orders to return, between 1 and 20 inclusive.
            Defaults to 5.

    Returns:
        A JSON-serializable dictionary conforming to `CustomerHistoryResponse` on
        success (`status="ok"` with `customer_tier` and `orders`), or
        `ToolErrorResponse` (`status="error"`) with explicit recovery steps when the
        customer ID is malformed or unrecognized.
    """
    try:
        req = CustomerHistoryRequest(customer_id=customer_id, limit=limit)
    except ValidationError as exc:
        return ToolErrorResponse(
            error_code="INVALID_CUSTOMER_HISTORY_INPUT",
            message=f"Invalid arguments for customer history search: {exc.errors()[0]['msg']}.",
            recovery_instructions=(
                "Provide `customer_id` in format CUST-NNNN (e.g., CUST-0101) and keep "
                "`limit` between 1 and 20, then retry `search_customer_order_history`."
            ),
            suggested_next_tool="search_customer_order_history",
            retryable=True,
        ).model_dump()

    store = get_operational_store()
    tier, orders = store.list_customer_orders(req.customer_id, limit=req.limit)
    if tier is None:
        return ToolErrorResponse(
            error_code="CUSTOMER_NOT_FOUND",
            message=f"Customer '{req.customer_id}' was not found.",
            recovery_instructions=(
                "Politely ask the user to verify their customer ID (CUST-NNNN) or provide "
                "a specific order number (ORD-YYYY-NNNN) for direct lookup."
            ),
            suggested_next_tool="lookup_order_details",
            retryable=False,
        ).model_dump()

    response = CustomerHistoryResponse(
        customer_id=req.customer_id,
        customer_tier=tier,  # type: ignore[arg-type]
        total_orders_found=len(orders),
        orders=[
            CustomerOrderSummary(
                order_id=o["order_id"],
                order_status=OrderStatus(o["order_status"]),
                placed_date=o["placed_date"],
                total_usd=o["total_usd"],
                item_count=o["item_count"],
            )
            for o in orders
        ],
    )
    return response.model_dump()


def check_shipment_tracking_status(order_id: str) -> dict[str, Any]:
    """Fetch carrier tracking status, latest scan checkpoint, and delay flags for an order.

    Use this tool when checking whether a package is still unshipped (eligible for
    cancellation), in transit, delayed by carrier exceptions, or already delivered.

    Args:
        order_id: Canonical NovaCart order ID matching `ORD-YYYY-NNNN`
            (for example, `ORD-2026-1005`).

    Returns:
        A JSON-serializable dictionary conforming to `ShipmentStatusResponse` on
        success (`status="ok"` with `carrier`, `shipment_state`, `last_checkpoint`,
        and `is_delayed`), or `ToolErrorResponse` (`status="error"`) guiding the agent
        on how to verify the order ID or handle orders without tracking labels.
    """
    try:
        req = ShipmentStatusRequest(order_id=order_id)
    except ValidationError as exc:
        return ToolErrorResponse(
            error_code="INVALID_ORDER_ID_FORMAT",
            message=f"Order ID '{order_id}' failed schema validation: {exc.errors()[0]['msg']}.",
            recovery_instructions=(
                "Reformat the order ID as ORD-YYYY-NNNN (e.g., ORD-2026-1005) and retry "
                "`check_shipment_tracking_status`, or look up the customer's orders first."
            ),
            suggested_next_tool="search_customer_order_history",
            retryable=True,
        ).model_dump()

    store = get_operational_store()
    record = store.get_order(req.order_id)
    if record is None:
        return ToolErrorResponse(
            error_code="ORDER_NOT_FOUND",
            message=(
                f"Cannot retrieve shipment tracking because order "
                f"'{req.order_id}' does not exist."
            ),
            recovery_instructions=(
                "Verify the order number with the user or call `search_customer_order_history` "
                "to confirm which order they want tracked."
            ),
            suggested_next_tool="search_customer_order_history",
            retryable=False,
        ).model_dump()

    if not record.get("tracking_number"):
        return ToolErrorResponse(
            error_code="TRACKING_NOT_ASSIGNED",
            message=f"Order '{req.order_id}' does not have a carrier tracking number yet.",
            recovery_instructions=(
                "Inform the customer that fulfillment has not generated a shipping label yet "
                "and check `lookup_order_details` to confirm whether cancellation is available."
            ),
            suggested_next_tool="lookup_order_details",
            retryable=False,
        ).model_dump()

    response = ShipmentStatusResponse(
        order_id=record["order_id"],
        tracking_number=record["tracking_number"],
        carrier=record["carrier"],
        shipment_state=record["shipment_state"],
        estimated_delivery_date=record["estimated_delivery_date"],
        last_checkpoint=record["last_checkpoint"],
        is_delayed=record["is_delayed"],
    )
    return response.model_dump()
