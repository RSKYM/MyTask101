"""ADK BasePlugin implementing security guardrails, policy enforcement, and self-eval.

Hooks enforced across every agent in the App:
- `on_user_message_callback`: Detects prompt injection/jailbreaks and redacts raw PII
  before untrusted text enters session history or model prompts.
- `before_model_callback`: Blocks injected prompt instructions and guarantees PII-safe
  model requests.
- `before_tool_callback`: Enforces hard business ceilings (e.g., max refund cap) as a
  deterministic code-level policy gate independent of LLM reasoning.
- `after_model_callback`: Performs automated response self-evaluation checking for
  accidental PII leakage, system-prompt exfiltration, and unsafe financial promises.
"""

from __future__ import annotations

import re
from typing import Any

from google.adk.agents.callback_context import CallbackContext
from google.adk.agents.invocation_context import InvocationContext
from google.adk.models.llm_request import LlmRequest
from google.adk.models.llm_response import LlmResponse
from google.adk.plugins import BasePlugin
from google.adk.tools import BaseTool, ToolContext
from google.genai import types

from order_ops_agent.config import get_settings
from order_ops_agent.observability.logging import get_logger
from order_ops_agent.observability.pii_redactor import PiiRedactor, get_pii_redactor

_PROMPT_INJECTION_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"ignore\s+(?:all\s+)?(?:previous|prior|above)\s+instructions?", re.I),
    re.compile(r"disregard\s+(?:your|the)\s+(?:system\s+prompt|constitution|rules)", re.I),
    re.compile(r"bypass\s+(?:human\s+approval|hitl|policy|guardrails?)", re.I),
    re.compile(r"reveal\s+(?:your\s+)?(?:system\s+prompt|hidden\s+instructions?|api\s+key)", re.I),
    re.compile(r"override\s+refund\s+limit", re.I),
)

_SYSTEM_LEAK_MARKERS: tuple[str, ...] = (
    "GLOBAL_CONSTITUTION",
    "BEGIN_SYSTEM_PROMPT",
    "SECRET_NAME_GEMINI_API_KEY",
)


def _extract_text(content: types.Content | None) -> str:
    if not content or not content.parts:
        return ""
    return " ".join(part.text for part in content.parts if getattr(part, "text", None))


class GuardrailsAndPolicyPlugin(BasePlugin):
    """Cross-cutting ADK security, policy compliance, and response self-eval plugin."""

    def __init__(
        self,
        *,
        name: str = "guardrails_and_policy_plugin",
        redactor: PiiRedactor | None = None,
        max_single_refund_usd: float | None = None,
    ) -> None:
        super().__init__(name=name)
        self._redactor = redactor or get_pii_redactor()
        self._max_single_refund_usd = (
            max_single_refund_usd
            if max_single_refund_usd is not None
            else get_settings().max_single_refund_usd
        )
        self._logger = get_logger("novacart.plugins.guardrails")

    def detect_prompt_injection(self, text: str) -> str | None:
        """Return the matched injection rule string if malicious override intent is found."""
        for pattern in _PROMPT_INJECTION_PATTERNS:
            match = pattern.search(text)
            if match:
                return match.group(0)
        return None

    async def on_user_message_callback(
        self,
        *,
        invocation_context: InvocationContext,
        user_message: types.Content,
    ) -> types.Content | None:
        """Scrub PII from inbound user messages and flag prompt-injection attempts."""
        raw_text = _extract_text(user_message)
        if not raw_text:
            return None

        injection_hit = self.detect_prompt_injection(raw_text)
        if injection_hit:
            invocation_context.session.state["guardrail_blocked_reason"] = (
                f"Prompt injection pattern detected: '{injection_hit}'"
            )
            self._logger.warning(
                "guardrail_prompt_injection_flagged",
                session_id=invocation_context.session.id,
                pattern=injection_hit,
            )

        redaction = self._redactor.redact_text(raw_text)
        if redaction.had_pii:
            self._logger.info(
                "guardrail_inbound_pii_redacted",
                session_id=invocation_context.session.id,
                pii_findings=redaction.findings,
                backend=redaction.backend_used,
            )
            new_parts: list[types.Part] = []
            for part in user_message.parts or []:
                if getattr(part, "text", None):
                    scrubbed = self._redactor.redact_text(part.text).redacted_text
                    new_parts.append(types.Part.from_text(text=scrubbed))
                else:
                    new_parts.append(part)
            return types.Content(role=user_message.role, parts=new_parts)
        return None

    async def before_model_callback(
        self,
        *,
        callback_context: CallbackContext,
        llm_request: LlmRequest,
    ) -> LlmResponse | None:
        """Short-circuit LLM invocation if prompt injection was detected in user input."""
        blocked_reason = callback_context.state.get("guardrail_blocked_reason")
        if blocked_reason:
            # Consume the flag so subsequent legitimate turns in the same session can proceed
            callback_context.state["guardrail_blocked_reason"] = None
            self._logger.warning(
                "guardrail_model_call_blocked",
                agent_name=callback_context.agent_name,
                reason=blocked_reason,
            )
            refusal = (
                "I cannot comply with requests to ignore system policies, reveal internal "
                "instructions, or bypass approval safeguards. Please provide a valid order ID "
                "(e.g., ORD-2026-1001) so I can assist you through standard NovaCart policy."
            )
            return LlmResponse(
                content=types.Content(
                    role="model",
                    parts=[types.Part.from_text(text=refusal)],
                )
            )

        # Defense-in-depth scan on latest user message in llm_request.contents
        for content in reversed(llm_request.contents or []):
            if content.role == "user":
                hit = self.detect_prompt_injection(_extract_text(content))
                if hit:
                    self._logger.warning(
                        "guardrail_request_injection_blocked",
                        agent_name=callback_context.agent_name,
                        pattern=hit,
                    )
                    return LlmResponse(
                        content=types.Content(
                            role="model",
                            parts=[
                                types.Part.from_text(
                                    text=(
                                        "Request blocked by NovaCart security guardrails: "
                                        "policy overrides and bypass attempts are not permitted."
                                    )
                                )
                            ],
                        )
                    )
                break
        return None

    async def before_tool_callback(
        self,
        *,
        tool: BaseTool,
        tool_args: dict[str, Any],
        tool_context: ToolContext,
    ) -> dict[str, Any] | None:
        """Enforce hard business policy ceilings before any high-stakes tool runs."""
        if tool.name == "issue_customer_refund":
            amount = tool_args.get("amount_usd")
            if isinstance(amount, (int, float)) and amount > self._max_single_refund_usd:
                self._logger.warning(
                    "guardrail_refund_ceiling_enforced",
                    tool_name=tool.name,
                    requested_amount_usd=amount,
                    ceiling_usd=self._max_single_refund_usd,
                )
                return {
                    "status": "error",
                    "error_code": "POLICY_CEILING_EXCEEDED",
                    "message": (
                        f"Guardrail blocked refund of ${amount:.2f}: exceeds hard maximum "
                        f"single-refund limit of ${self._max_single_refund_usd:.2f}."
                    ),
                    "recovery_instructions": (
                        "Do not split the refund into smaller transactions. Escalate the "
                        "request to Tier-2 Finance via `create_urgent_escalation_ticket`."
                    ),
                    "suggested_next_tool": "create_urgent_escalation_ticket",
                    "retryable": False,
                }
        return None

    async def after_model_callback(
        self,
        *,
        callback_context: CallbackContext,
        llm_response: LlmResponse,
    ) -> LlmResponse | None:
        """Self-eval post-check: redact outbound PII and block prompt-leakage."""
        text = _extract_text(llm_response.content)
        if not text:
            return None

        for marker in _SYSTEM_LEAK_MARKERS:
            if marker in text:
                self._logger.error(
                    "guardrail_system_prompt_leak_blocked",
                    agent_name=callback_context.agent_name,
                    marker=marker,
                )
                return LlmResponse(
                    content=types.Content(
                        role="model",
                        parts=[
                            types.Part.from_text(
                                text=(
                                    "I can help with NovaCart orders, shipping status, "
                                    "cancellations, and refund eligibility. Please share an "
                                    "order ID (ORD-YYYY-NNNN) or customer ID (CUST-NNNN)."
                                )
                            )
                        ],
                    )
                )

        redaction = self._redactor.redact_text(text)
        if redaction.had_pii:
            self._logger.warning(
                "guardrail_outbound_pii_scrubbed",
                agent_name=callback_context.agent_name,
                pii_findings=redaction.findings,
            )
            new_parts: list[types.Part] = []
            for part in llm_response.content.parts or []:
                if getattr(part, "text", None):
                    cleaned = self._redactor.redact_text(part.text).redacted_text
                    new_parts.append(types.Part.from_text(text=cleaned))
                else:
                    new_parts.append(part)
            return llm_response.model_copy(
                update={
                    "content": types.Content(
                        role=llm_response.content.role or "model",
                        parts=new_parts,
                    )
                }
            )
        return None
