"""Multi-Agent ADK orchestration graph and App assembly for NovaCart Order Operations.

Architecture (Non-Monolithic Multi-Agent Patterns + Strategic Model Routing):
- `order_ops_coordinator` (LlmAgent, Flash): Frontline triage & memory coordinator
  ├── `parallel_order_research_agent` (ParallelAgent)
  │     ├── `order_data_analyst` (LlmAgent, Flash)
  │     └── `shipment_logistics_analyst` (LlmAgent, Flash)
  ├── `refund_resolution_pipeline` (SequentialAgent)
  │     ├── `policy_compliance_evaluator` (LlmAgent, Pro)
  │     └── `refund_action_executor` (LlmAgent, Pro, HITL-gated tools)
  ├── `quality_assurance_loop` (LoopAgent, max_iterations=2)
  │     ├── `response_drafter` (LlmAgent, Flash)
  │     └── `response_self_critic` (LlmAgent, Pro, structured `SelfEvalVerdict` + escalate)
  └── `escalation_specialist_agent` (LlmAgent, Pro)

App-level capabilities:
- `EventsCompactionConfig` with `LlmEventSummarizer` (Flash) + `ContextCacheConfig`
- `ResumabilityConfig(is_resumable=True)` for ADK Human-in-the-Loop pauses/resumes
- Cross-cutting `BasePlugin` stack:
  `GuardrailsAndPolicyPlugin`, `AgentOpsObservabilityPlugin`,
  `ContextFilterPlugin`, `ReflectAndRetryToolPlugin`, `AutoTracingPlugin`
"""

from __future__ import annotations

import json
from typing import Any

from google.adk.agents import LlmAgent, LoopAgent, ParallelAgent, SequentialAgent
from google.adk.agents.callback_context import CallbackContext
from google.adk.agents.context_cache_config import ContextCacheConfig
from google.adk.apps import App, ResumabilityConfig
from google.adk.apps.app import EventsCompactionConfig
from google.adk.apps.llm_event_summarizer import LlmEventSummarizer
from google.adk.models.base_llm import BaseLlm
from google.adk.models.google_llm import Gemini
from google.adk.plugins import (
    AutoTracingPlugin,
    BasePlugin,
    ContextFilterPlugin,
    GlobalInstructionPlugin,
    ReflectAndRetryToolPlugin,
)
from google.genai import types

from order_ops_agent.config import Settings, TaskCategory, get_settings
from order_ops_agent.memory.async_consolidator import AsyncMemoryConsolidator
from order_ops_agent.observability.pii_redactor import PiiRedactor
from order_ops_agent.plugins.guardrails import GuardrailsAndPolicyPlugin
from order_ops_agent.plugins.observability_plugin import AgentOpsObservabilityPlugin
from order_ops_agent.prompts import (
    COORDINATOR_INSTRUCTION,
    ESCALATION_SPECIALIST_INSTRUCTION,
    GLOBAL_CONSTITUTION,
    ORDER_DATA_ANALYST_INSTRUCTION,
    POLICY_COMPLIANCE_EVALUATOR_INSTRUCTION,
    REFUND_ACTION_EXECUTOR_INSTRUCTION,
    RESPONSE_DRAFTER_INSTRUCTION,
    RESPONSE_SELF_CRITIC_INSTRUCTION,
    SHIPMENT_LOGISTICS_ANALYST_INSTRUCTION,
)
from order_ops_agent.schemas.models import SelfEvalVerdict
from order_ops_agent.tools.action_tools import (
    cancel_pending_order,
    create_urgent_escalation_ticket,
    issue_customer_refund_tool,
)
from order_ops_agent.tools.memory_tools import (
    retrieve_customer_preferences,
    schedule_customer_memory_consolidation,
)
from order_ops_agent.tools.order_tools import (
    check_shipment_tracking_status,
    lookup_order_details,
    search_customer_order_history,
)
from order_ops_agent.tools.policy_tools import (
    calculate_refund_breakdown,
    evaluate_refund_eligibility,
)


def _exit_loop_when_approved(callback_context: CallbackContext) -> types.Content | None:
    """Exit `quality_assurance_loop` early once `response_self_critic` approves the draft."""
    verdict_raw: Any = callback_context.state.get("qa_verdict")
    verdict: dict[str, Any] | None = None
    if isinstance(verdict_raw, dict):
        verdict = verdict_raw
    elif isinstance(verdict_raw, SelfEvalVerdict):
        verdict = verdict_raw.model_dump()
    elif isinstance(verdict_raw, str):
        try:
            parsed = json.loads(verdict_raw)
            if isinstance(parsed, dict):
                verdict = parsed
        except json.JSONDecodeError:
            verdict = None

    if verdict and verdict.get("approved") is True:
        callback_context.actions.escalate = True
    return None


def build_root_agent(
    *,
    settings: Settings | None = None,
    fast_llm: str | BaseLlm | None = None,
    reasoning_llm: str | BaseLlm | None = None,
) -> LlmAgent:
    """Construct the complete multi-agent hierarchy with strategic Flash/Pro routing."""
    cfg = settings or get_settings()
    router = cfg.model_router

    fast_model = (
        fast_llm
        if fast_llm is not None
        else router.model_for(TaskCategory.DATA_LOOKUP)
    )
    reasoning_model = (
        reasoning_llm
        if reasoning_llm is not None
        else router.model_for(TaskCategory.POLICY_EVALUATION)
    )

    # 1. Parallel Order & Shipment Research (Flash tier for low-latency I/O)
    order_data_analyst = LlmAgent(
        name="order_data_analyst",
        model=fast_model,
        description="Looks up order details, customer order history, and stored preferences.",
        instruction=ORDER_DATA_ANALYST_INSTRUCTION,
        tools=[
            lookup_order_details,
            search_customer_order_history,
            retrieve_customer_preferences,
        ],
        output_key="order_research",
    )

    shipment_logistics_analyst = LlmAgent(
        name="shipment_logistics_analyst",
        model=fast_model,
        description="Checks carrier shipment tracking, scan checkpoints, and delivery delays.",
        instruction=SHIPMENT_LOGISTICS_ANALYST_INSTRUCTION,
        tools=[check_shipment_tracking_status],
        output_key="shipment_research",
    )

    parallel_order_research_agent = ParallelAgent(
        name="parallel_order_research_agent",
        description=(
            "Concurrently gathers authoritative order records, customer preferences, "
            "and carrier tracking telemetry."
        ),
        sub_agents=[order_data_analyst, shipment_logistics_analyst],
    )

    # 2. Sequential Refund Resolution Pipeline (Pro tier for policy + financial governance)
    policy_compliance_evaluator = LlmAgent(
        name="policy_compliance_evaluator",
        model=reasoning_model,
        description=(
            "Evaluates refund eligibility, return windows, restocking fees, and HITL rules."
        ),
        instruction=POLICY_COMPLIANCE_EVALUATOR_INSTRUCTION,
        tools=[evaluate_refund_eligibility, calculate_refund_breakdown],
        output_key="policy_assessment",
    )

    refund_action_executor = LlmAgent(
        name="refund_action_executor",
        model=reasoning_model,
        description=(
            "Executes policy-approved refunds, pending order cancellations, or escalations "
            "with Human-in-the-Loop confirmation gates."
        ),
        instruction=REFUND_ACTION_EXECUTOR_INSTRUCTION,
        tools=[
            issue_customer_refund_tool,
            cancel_pending_order,
            create_urgent_escalation_ticket,
        ],
        output_key="execution_result",
    )

    refund_resolution_pipeline = SequentialAgent(
        name="refund_resolution_pipeline",
        description=(
            "Deterministic two-stage pipeline: evaluates NovaCart refund policy first, "
            "then executes only approved actions or escalations."
        ),
        sub_agents=[policy_compliance_evaluator, refund_action_executor],
    )

    # 3. Quality Assurance Self-Evaluation Loop (Flash drafter + Pro structured critic)
    response_drafter = LlmAgent(
        name="response_drafter",
        model=fast_model,
        description="Drafts a clear, policy-accurate customer response from session evidence.",
        instruction=RESPONSE_DRAFTER_INSTRUCTION,
        output_key="drafted_response",
    )

    response_self_critic = LlmAgent(
        name="response_self_critic",
        model=reasoning_model,
        description="Adversarially audits drafted responses for grounding, PII safety, and policy.",
        instruction=RESPONSE_SELF_CRITIC_INSTRUCTION,
        output_schema=SelfEvalVerdict,
        output_key="qa_verdict",
        after_agent_callback=_exit_loop_when_approved,
    )

    quality_assurance_loop = LoopAgent(
        name="quality_assurance_loop",
        description=(
            "Iterative self-evaluation loop pairing a fast drafter (Flash) with a "
            "structured critic (Pro) up to 2 iterations."
        ),
        sub_agents=[response_drafter, response_self_critic],
        max_iterations=2,
    )

    # 4. Complex Escalation Specialist (Pro tier)
    escalation_specialist_agent = LlmAgent(
        name="escalation_specialist_agent",
        model=reasoning_model,
        description=(
            "Creates prioritized Tier-2/Tier-3 escalation tickets for high-risk disputes, "
            "goodwill exceptions, or >$1,000 refunds."
        ),
        instruction=ESCALATION_SPECIALIST_INSTRUCTION,
        tools=[lookup_order_details, create_urgent_escalation_ticket],
        output_key="escalation_result",
    )

    # 5. Root Coordinator (Flash tier for fast triage & routing)
    coordinator = LlmAgent(
        name="order_ops_coordinator",
        model=fast_model,
        description=(
            "Root NovaCart coordinator routing requests to specialized multi-agent workflows."
        ),
        instruction=COORDINATOR_INSTRUCTION,
        tools=[
            retrieve_customer_preferences,
            schedule_customer_memory_consolidation,
        ],
        sub_agents=[
            parallel_order_research_agent,
            refund_resolution_pipeline,
            quality_assurance_loop,
            escalation_specialist_agent,
        ],
    )
    return coordinator


def build_app(
    *,
    settings: Settings | None = None,
    fast_llm: str | BaseLlm | None = None,
    reasoning_llm: str | BaseLlm | None = None,
    summarizer_llm: BaseLlm | None = None,
    redactor: PiiRedactor | None = None,
    consolidator: AsyncMemoryConsolidator | None = None,
    extra_plugins: list[BasePlugin] | None = None,
    enable_auto_tracing_plugin: bool = True,
) -> App:
    """Assemble the complete ADK `App` with compaction, caching, resumability, and plugins."""
    cfg = settings or get_settings()
    coordinator = build_root_agent(
        settings=cfg,
        fast_llm=fast_llm,
        reasoning_llm=reasoning_llm,
    )

    # History Compaction (ADK native sliding-window + token-threshold summarization)
    compaction_llm = summarizer_llm or Gemini(
        model=cfg.model_router.model_for(TaskCategory.HISTORY_SUMMARIZATION)
    )
    events_compaction_config = EventsCompactionConfig(
        summarizer=LlmEventSummarizer(llm=compaction_llm),
        compaction_interval=cfg.compaction_interval,
        overlap_size=cfg.compaction_overlap_size,
        token_threshold=cfg.compaction_token_threshold,
        event_retention_size=cfg.compaction_event_retention_size,
    )

    # Vertex AI / Gemini Context Caching for constitutional prompts & shared schemas
    context_cache_config = ContextCacheConfig(
        min_tokens=cfg.context_cache_min_tokens,
        ttl_seconds=cfg.context_cache_ttl_seconds,
        cache_intervals=10,
    )

    # Resumability required for ADK Human-in-the-Loop confirmation pause/resume
    resumability_config = ResumabilityConfig(is_resumable=True)

    plugins: list[BasePlugin] = [
        GlobalInstructionPlugin(GLOBAL_CONSTITUTION),
        GuardrailsAndPolicyPlugin(
            redactor=redactor,
            max_single_refund_usd=cfg.max_single_refund_usd,
        ),
        AgentOpsObservabilityPlugin(consolidator=consolidator),
        ContextFilterPlugin(num_invocations_to_keep=10),
        ReflectAndRetryToolPlugin(
            max_retries=2,
            throw_exception_if_retry_exceeded=False,
        ),
    ]
    if enable_auto_tracing_plugin:
        plugins.append(AutoTracingPlugin())
    if extra_plugins:
        plugins.extend(extra_plugins)

    return App(
        name=cfg.app_name,
        root_agent=coordinator,
        plugins=plugins,
        events_compaction_config=events_compaction_config,
        context_cache_config=context_cache_config,
        resumability_config=resumability_config,
    )


# Standard ADK module-level exports discovered automatically by `adk run`, `adk web`, `adk eval`
app = build_app()
root_agent = app.root_agent
