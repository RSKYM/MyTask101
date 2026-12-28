"""Policy compliance evaluation and deterministic refund calculation tools."""

from __future__ import annotations

from typing import Any

from pydantic import ValidationError

from order_ops_agent.config import get_settings
from order_ops_agent.data.store import get_operational_store
from order_ops_agent.schemas.models import (
    PolicyEvaluationRequest,
    PolicyEvaluationResponse,
    RefundBreakdownRequest,
    RefundBreakdownResponse,
    RefundReasonCode,
    ToolErrorResponse,
)

# Synthetic NovaCart return windows by customer membership tier (days after delivery)
_RETURN_WINDOW_DAYS: dict[str, int] = {
    "standard": 30,
    "plus": 45,
    "enterprise": 60,
}

_MERCHANT_FAULT_REASONS = {
    RefundReasonCode.DAMAGED_ITEM,
    RefundReasonCode.WRONG_ITEM,
    RefundReasonCode.LATE_DELIVERY,
    RefundReasonCode.MISSING_PARTS,
}


def evaluate_refund_eligibility(
    order_id: str,
    reason_code: str,
    requested_amount_usd: float | None = None,
) -> dict[str, Any]:
    """Evaluate whether an order qualifies for a refund under NovaCart policy rules.

    Checks order lifecycle state, return window by customer tier (Standard 30d,
    Plus 45d, Enterprise 60d), final-sale exclusions, remaining refundable balance,
    restocking fees, and whether Human-in-the-Loop (HITL) approval is mandatory.
    Always invoke this tool BEFORE attempting `issue_customer_refund`.

    Args:
        order_id: Canonical order ID in format `ORD-YYYY-NNNN`.
        reason_code: Policy reason code. Must be one of `damaged_item`, `wrong_item`,
            `late_delivery`, `changed_mind`, `missing_parts`, `fraud_dispute`, or
            `manual_override`.
        requested_amount_usd: Optional partial refund amount in USD (> 0). Omit or
            pass `None` to evaluate the maximum policy-eligible refund amount.

    Returns:
        A JSON-serializable dictionary conforming to `PolicyEvaluationResponse`
        (`eligible`, `recommended_refund_usd`, `requires_human_approval`,
        `applied_rules`, `denial_reason`), or `ToolErrorResponse` with concrete
        recovery guidance if inputs are invalid or the order cannot be located.
    """
    try:
        req = PolicyEvaluationRequest(
            order_id=order_id,
            reason_code=RefundReasonCode(reason_code),
            requested_amount_usd=requested_amount_usd,
        )
    except (ValidationError, ValueError) as exc:
        valid_reasons = ", ".join(r.value for r in RefundReasonCode)
        return ToolErrorResponse(
            error_code="INVALID_POLICY_EVALUATION_INPUT",
            message=f"Policy evaluation inputs failed validation: {exc}.",
            recovery_instructions=(
                f"Use order_id format ORD-YYYY-NNNN and a valid reason_code from: "
                f"[{valid_reasons}]. If specifying requested_amount_usd, ensure it is > 0."
            ),
            suggested_next_tool="evaluate_refund_eligibility",
            retryable=True,
        ).model_dump()

    store = get_operational_store()
    order = store.get_order(req.order_id)
    if order is None:
        return ToolErrorResponse(
            error_code="ORDER_NOT_FOUND",
            message=f"Order '{req.order_id}' was not found for policy evaluation.",
            recovery_instructions=(
                "Verify the order ID with `lookup_order_details` or "
                "`search_customer_order_history` before evaluating refund eligibility."
            ),
            suggested_next_tool="lookup_order_details",
            retryable=False,
        ).model_dump()

    settings = get_settings()
    applied_rules: list[str] = []
    status = order["order_status"]
    tier = order["customer_tier"]
    window_days = _RETURN_WINDOW_DAYS.get(tier, 30)

    if status in {"cancelled", "refunded"}:
        return PolicyEvaluationResponse(
            order_id=req.order_id,
            eligible=False,
            recommended_refund_usd=0.0,
            restocking_fee_usd=0.0,
            requires_human_approval=False,
            applied_rules=["RULE_TERMINAL_ORDER_STATE"],
            denial_reason=(
                f"Order is already in terminal state '{status}' and cannot be refunded again."
            ),
        ).model_dump()

    if status == "pending":
        return PolicyEvaluationResponse(
            order_id=req.order_id,
            eligible=False,
            recommended_refund_usd=0.0,
            restocking_fee_usd=0.0,
            requires_human_approval=False,
            applied_rules=["RULE_CANCEL_BEFORE_REFUND"],
            denial_reason=(
                "Order has not shipped yet. Use `cancel_pending_order` instead of issuing a refund."
            ),
        ).model_dump()

    # Calculate breakdown
    all_final_sale = all(item.get("final_sale", False) for item in order["items"])
    if all_final_sale and req.reason_code not in _MERCHANT_FAULT_REASONS:
        applied_rules.append("RULE_FINAL_SALE_EXCLUSION")
        return PolicyEvaluationResponse(
            order_id=req.order_id,
            eligible=False,
            recommended_refund_usd=0.0,
            restocking_fee_usd=0.0,
            requires_human_approval=False,
            applied_rules=applied_rules,
            denial_reason=(
                "All items in this order are Final Sale clearance items and are only "
                "refundable for merchant-fault reasons (damaged, wrong, or missing parts)."
            ),
        ).model_dump()

    days_since = order.get("days_since_delivery")
    if days_since is not None and days_since > window_days:
        applied_rules.append(f"RULE_RETURN_WINDOW_EXCEEDED_{window_days}D")
        if req.reason_code != RefundReasonCode.MANUAL_OVERRIDE:
            return PolicyEvaluationResponse(
                order_id=req.order_id,
                eligible=False,
                recommended_refund_usd=0.0,
                restocking_fee_usd=0.0,
                requires_human_approval=True,
                approval_reason=(
                    "Out-of-window goodwill exceptions require Tier-2 human escalation."
                ),
                applied_rules=applied_rules,
                denial_reason=(
                    f"Order was delivered {days_since} days ago, exceeding the "
                    f"{window_days}-day return window for '{tier}' tier customers."
                ),
            ).model_dump()
        applied_rules.append("RULE_MANUAL_OVERRIDE_REQUESTED")
    else:
        applied_rules.append(f"RULE_WITHIN_RETURN_WINDOW_{window_days}D")

    # Compute eligible dollar amount
    refundable_items = sum(
        item["unit_price_usd"] * item["quantity"]
        for item in order["items"]
        if (not item.get("final_sale", False))
        or req.reason_code in _MERCHANT_FAULT_REASONS
    )
    shipping_refund = (
        float(order["shipping_usd"])
        if req.reason_code in _MERCHANT_FAULT_REASONS
        else 0.0
    )
    restocking_fee = (
        round(refundable_items * 0.10, 2)
        if req.reason_code == RefundReasonCode.CHANGED_MIND and tier == "standard"
        else 0.0
    )
    if restocking_fee > 0:
        applied_rules.append("RULE_STANDARD_RESTOCKING_FEE_10PCT")
    else:
        applied_rules.append("RULE_RESTOCKING_FEE_WAIVED")

    max_eligible = max(
        0.0,
        round(
            refundable_items
            + shipping_refund
            - restocking_fee
            - float(order["existing_refund_usd"]),
            2,
        ),
    )

    if req.requested_amount_usd is not None:
        if req.requested_amount_usd > max_eligible:
            applied_rules.append("RULE_REQUESTED_AMOUNT_EXCEEDS_BALANCE")
            return PolicyEvaluationResponse(
                order_id=req.order_id,
                eligible=False,
                recommended_refund_usd=max_eligible,
                restocking_fee_usd=restocking_fee,
                requires_human_approval=False,
                applied_rules=applied_rules,
                denial_reason=(
                    f"Requested refund ${req.requested_amount_usd:.2f} exceeds maximum "
                    f"policy-eligible balance of ${max_eligible:.2f}."
                ),
            ).model_dump()
        recommended = round(req.requested_amount_usd, 2)
    else:
        recommended = max_eligible

    if recommended > settings.max_single_refund_usd:
        applied_rules.append("RULE_EXCEEDS_SINGLE_REFUND_CEILING")
        return PolicyEvaluationResponse(
            order_id=req.order_id,
            eligible=False,
            recommended_refund_usd=recommended,
            restocking_fee_usd=restocking_fee,
            requires_human_approval=True,
            approval_reason=(
                f"Refund exceeds automated ceiling (${settings.max_single_refund_usd:.2f}); "
                "escalate via `create_urgent_escalation_ticket`."
            ),
            applied_rules=applied_rules,
            denial_reason=(
                f"Amount ${recommended:.2f} exceeds maximum single-refund tool ceiling "
                f"of ${settings.max_single_refund_usd:.2f}."
            ),
        ).model_dump()

    needs_hitl = (
        recommended >= settings.hitl_refund_threshold_usd
        or req.reason_code
        in {RefundReasonCode.FRAUD_DISPUTE, RefundReasonCode.MANUAL_OVERRIDE}
    )
    approval_reason = None
    if needs_hitl:
        applied_rules.append("RULE_HITL_APPROVAL_REQUIRED")
        approval_reason = (
            f"Refund of ${recommended:.2f} (reason={req.reason_code.value}) triggers "
            f"Human-in-the-Loop confirmation (threshold >= "
            f"${settings.hitl_refund_threshold_usd:.2f} or sensitive reason code)."
        )
    else:
        applied_rules.append("RULE_AUTO_APPROVAL_ELIGIBLE")

    return PolicyEvaluationResponse(
        order_id=req.order_id,
        eligible=recommended > 0.0,
        recommended_refund_usd=recommended,
        restocking_fee_usd=restocking_fee,
        requires_human_approval=needs_hitl,
        approval_reason=approval_reason,
        applied_rules=applied_rules,
        denial_reason=None,
    ).model_dump()


def calculate_refund_breakdown(
    order_id: str,
    reason_code: str,
    include_shipping: bool = False,
) -> dict[str, Any]:
    """Compute an itemized USD breakdown of refundable subtotal, shipping, and fees.

    Use this tool to show the customer an exact, transparent line-by-line calculation
    (items, shipping, restocking fee, previously refunded amount, net payout) before
    or alongside refund execution.

    Args:
        order_id: Canonical order ID in format `ORD-YYYY-NNNN`.
        reason_code: Policy reason code from `RefundReasonCode`
            (`damaged_item`, `wrong_item`, `late_delivery`, `changed_mind`,
            `missing_parts`, `fraud_dispute`, `manual_override`).
        include_shipping: Set to `True` to include shipping charges when eligible
            under merchant-fault or enterprise tier policies. Defaults to `False`.

    Returns:
        A JSON-serializable dictionary conforming to `RefundBreakdownResponse`
        (`status="ok"` with exact USD fields), or `ToolErrorResponse` on invalid
        arguments or missing order.
    """
    try:
        req = RefundBreakdownRequest(
            order_id=order_id,
            reason_code=RefundReasonCode(reason_code),
            include_shipping=include_shipping,
        )
    except (ValidationError, ValueError) as exc:
        return ToolErrorResponse(
            error_code="INVALID_BREAKDOWN_INPUT",
            message=f"Invalid inputs for refund breakdown calculation: {exc}.",
            recovery_instructions=(
                "Pass a valid ORD-YYYY-NNNN order_id, an enumerated reason_code, "
                "and boolean include_shipping, then retry `calculate_refund_breakdown`."
            ),
            suggested_next_tool="calculate_refund_breakdown",
            retryable=True,
        ).model_dump()

    store = get_operational_store()
    order = store.get_order(req.order_id)
    if order is None:
        return ToolErrorResponse(
            error_code="ORDER_NOT_FOUND",
            message=f"Order '{req.order_id}' was not found.",
            recovery_instructions=(
                "Call `search_customer_order_history` to confirm the order ID before "
                "calculating a refund breakdown."
            ),
            suggested_next_tool="search_customer_order_history",
            retryable=False,
        ).model_dump()

    tier = order["customer_tier"]
    refundable_items = round(
        sum(
            item["unit_price_usd"] * item["quantity"]
            for item in order["items"]
            if (not item.get("final_sale", False))
            or req.reason_code in _MERCHANT_FAULT_REASONS
        ),
        2,
    )
    shipping_refund = (
        round(float(order["shipping_usd"]), 2)
        if (
            req.include_shipping
            and (
                req.reason_code in _MERCHANT_FAULT_REASONS
                or tier == "enterprise"
            )
        )
        else 0.0
    )
    restocking_fee = (
        round(refundable_items * 0.10, 2)
        if req.reason_code == RefundReasonCode.CHANGED_MIND and tier == "standard"
        else 0.0
    )
    already_refunded = round(float(order["existing_refund_usd"]), 2)
    net_refund = max(
        0.0,
        round(
            refundable_items + shipping_refund - restocking_fee - already_refunded, 2
        ),
    )

    return RefundBreakdownResponse(
        order_id=req.order_id,
        refundable_items_usd=refundable_items,
        shipping_refund_usd=shipping_refund,
        restocking_fee_usd=restocking_fee,
        already_refunded_usd=already_refunded,
        net_refund_usd=net_refund,
    ).model_dump()
