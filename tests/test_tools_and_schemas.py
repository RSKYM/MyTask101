"""Category 1 Tests: Tool & Interface Design (docstrings, naming, JSON schemas, guided errors)."""

from __future__ import annotations

import inspect

import pytest
from pydantic import ValidationError

from order_ops_agent.schemas.models import (
    OrderLookupRequest,
    RefundExecutionRequest,
    export_all_json_schemas,
)
from order_ops_agent.tools import (
    calculate_refund_breakdown,
    cancel_pending_order,
    check_shipment_tracking_status,
    create_urgent_escalation_ticket,
    evaluate_refund_eligibility,
    issue_customer_refund,
    lookup_order_details,
    retrieve_customer_preferences,
    schedule_customer_memory_consolidation,
    search_customer_order_history,
)

ALL_TOOL_FUNCTIONS = [
    lookup_order_details,
    search_customer_order_history,
    check_shipment_tracking_status,
    evaluate_refund_eligibility,
    calculate_refund_breakdown,
    issue_customer_refund,
    cancel_pending_order,
    create_urgent_escalation_ticket,
    retrieve_customer_preferences,
    schedule_customer_memory_consolidation,
]


def test_every_tool_has_comprehensive_docstring_and_descriptive_name() -> None:
    """Verify descriptive verb-noun names and complete Args/Returns docstrings."""
    vague_names = {"update", "handle", "process", "do_action", "run", "query"}
    for fn in ALL_TOOL_FUNCTIONS:
        assert fn.__name__ not in vague_names
        assert "_" in fn.__name__, f"Tool name should be descriptive snake_case: {fn.__name__}"
        doc = inspect.getdoc(fn) or ""
        assert len(doc) >= 150, f"Tool {fn.__name__} docstring too brief"
        assert "Args:" in doc, f"Tool {fn.__name__} missing Args section"
        assert "Returns:" in doc, f"Tool {fn.__name__} missing Returns section"
        sig = inspect.signature(fn)
        for param_name in sig.parameters:
            assert param_name in doc, f"Param '{param_name}' undocumented in {fn.__name__}"


def test_strict_json_schemas_export_and_reject_extra_fields() -> None:
    """Verify explicit JSON Schemas exist and forbid undeclared/malformed parameters."""
    schemas = export_all_json_schemas()
    assert len(schemas) >= 20
    assert "OrderLookupRequest" in schemas
    assert "RefundExecutionRequest" in schemas
    assert schemas["OrderLookupRequest"]["additionalProperties"] is False

    with pytest.raises(ValidationError):
        OrderLookupRequest(order_id="ORD-2026-1001", unexpected_field="nope")  # type: ignore[call-arg]

    with pytest.raises(ValidationError):
        RefundExecutionRequest(
            order_id="ORD-2026-1001",
            amount_usd=5000.0,
            reason_code="damaged_item",
            justification="Too large for schema constraint",
        )


def test_guided_error_handling_provides_recovery_instructions(isolated_store) -> None:
    """Malformed inputs return structured recovery instructions instead of crashing."""
    del isolated_store

    bad_format = lookup_order_details("BAD-999")
    assert bad_format["status"] == "error"
    assert bad_format["error_code"] == "INVALID_ORDER_ID_FORMAT"
    assert bad_format["retryable"] is True
    assert "ORD-YYYY-NNNN" in bad_format["recovery_instructions"]
    assert bad_format["suggested_next_tool"] == "search_customer_order_history"

    not_found = lookup_order_details("ORD-2026-9999")
    assert not_found["status"] == "error"
    assert not_found["error_code"] == "ORDER_NOT_FOUND"
    assert "search_customer_order_history" in not_found["recovery_instructions"]

    bad_reason = evaluate_refund_eligibility("ORD-2026-1001", "not_a_real_reason")
    assert bad_reason["status"] == "error"
    assert bad_reason["error_code"] == "INVALID_POLICY_EVALUATION_INPUT"
    assert "damaged_item" in bad_reason["recovery_instructions"]

    non_cancellable = cancel_pending_order("ORD-2026-1001", "Customer wants cancel")
    assert non_cancellable["status"] == "error"
    assert non_cancellable["error_code"] == "ORDER_NOT_CANCELLABLE"
    assert non_cancellable["suggested_next_tool"] == "evaluate_refund_eligibility"


def test_happy_path_lookup_policy_and_escalation_tools(isolated_store) -> None:
    """Verify happy-path schema contracts across read, policy, and escalation tools."""
    del isolated_store

    order = lookup_order_details("ORD-2026-1001")
    assert order["status"] == "ok"
    assert order["total_usd"] == 72.0
    assert order["customer_tier"] == "plus"

    history = search_customer_order_history("CUST-0101", limit=5)
    assert history["status"] == "ok"
    assert history["total_orders_found"] >= 2

    tracking = check_shipment_tracking_status("ORD-2026-1005")
    assert tracking["status"] == "ok"
    assert tracking["is_delayed"] is True
    assert tracking["shipment_state"] == "delayed"

    policy_ok = evaluate_refund_eligibility("ORD-2026-1001", "damaged_item")
    assert policy_ok["eligible"] is True
    assert policy_ok["recommended_refund_usd"] == 72.0
    assert policy_ok["requires_human_approval"] is False

    policy_hitl = evaluate_refund_eligibility("ORD-2026-1002", "damaged_item")
    assert policy_hitl["eligible"] is True
    assert policy_hitl["recommended_refund_usd"] == 249.0
    assert policy_hitl["requires_human_approval"] is True

    policy_denied = evaluate_refund_eligibility("ORD-2026-1003", "changed_mind")
    assert policy_denied["eligible"] is False
    assert "RULE_FINAL_SALE_EXCLUSION" in policy_denied["applied_rules"]

    breakdown = calculate_refund_breakdown("ORD-2026-1001", "damaged_item", include_shipping=True)
    assert breakdown["net_refund_usd"] == 72.0

    ticket = create_urgent_escalation_ticket(
        order_id="ORD-2026-1003",
        customer_id="CUST-0303",
        priority="high",
        summary="Customer requesting out-of-window goodwill review for clearance lamp.",
        recommended_action="Review customer tenure and decide one-time store credit exception.",
    )
    assert ticket["status"] == "ok"
    assert ticket["ticket_id"].startswith("ESC-")
    assert ticket["sla_hours"] == 4
