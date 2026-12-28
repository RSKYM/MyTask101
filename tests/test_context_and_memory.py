"""Category 2 Tests: Context & Memory (constitution, compaction, persistent DB, async memory)."""

from __future__ import annotations

import time

from google.adk.apps.app import EventsCompactionConfig
from google.adk.apps.llm_event_summarizer import LlmEventSummarizer
from google.adk.sessions import DatabaseSessionService

from order_ops_agent.agent import build_app
from order_ops_agent.memory.async_consolidator import AsyncMemoryConsolidator
from order_ops_agent.memory.session_factory import (
    create_memory_service,
    create_session_service,
)
from order_ops_agent.observability.pii_redactor import PiiRedactor
from order_ops_agent.prompts import COORDINATOR_INSTRUCTION, GLOBAL_CONSTITUTION


def test_constitutional_system_instructions_and_compaction_config(isolated_settings) -> None:
    """Verify robust constitutional prompts, ADK EventsCompactionConfig, and ContextCacheConfig."""
    assert "Truthfulness & Grounding" in GLOBAL_CONSTITUTION
    assert "Human-in-the-Loop" in GLOBAL_CONSTITUTION
    assert "PII Protection" in GLOBAL_CONSTITUTION
    assert "parallel_order_research_agent" in COORDINATOR_INSTRUCTION

    adk_app = build_app(settings=isolated_settings)
    assert isinstance(adk_app.events_compaction_config, EventsCompactionConfig)
    assert isinstance(adk_app.events_compaction_config.summarizer, LlmEventSummarizer)
    assert adk_app.events_compaction_config.compaction_interval == 4
    assert adk_app.events_compaction_config.token_threshold == 4000
    assert adk_app.context_cache_config is not None
    assert adk_app.context_cache_config.min_tokens == 2048


async def test_persistent_database_session_survives_service_restart(isolated_settings) -> None:
    """Verify DatabaseSessionService persists session state across fresh service instances."""
    svc_first = create_session_service(isolated_settings)
    assert isinstance(svc_first, DatabaseSessionService)

    created = await svc_first.create_session(
        app_name=isolated_settings.app_name,
        user_id="CUST-0101",
        session_id="persist-sess-01",
        state={"active_order_id": "ORD-2026-1001", "customer_tier": "plus"},
    )
    assert created.id == "persist-sess-01"
    await svc_first.close()

    # Simulate process restart with a brand-new DatabaseSessionService instance
    svc_restarted = create_session_service(isolated_settings)
    reloaded = await svc_restarted.get_session(
        app_name=isolated_settings.app_name,
        user_id="CUST-0101",
        session_id="persist-sess-01",
    )
    await svc_restarted.close()

    assert reloaded is not None
    assert reloaded.state["active_order_id"] == "ORD-2026-1001"
    assert reloaded.state["customer_tier"] == "plus"


async def test_async_memory_consolidator_is_non_blocking_and_redacts_pii(isolated_settings) -> None:
    """Verify enqueue returns immediately (non-blocking) and scrubs PII before SQLite storage."""
    memory_service = create_memory_service(isolated_settings)
    consolidator = AsyncMemoryConsolidator(
        memory_service=memory_service,
        redactor=PiiRedactor(enable_cloud_dlp=False),
        simulated_consolidation_delay_s=0.15,
    )

    t0 = time.perf_counter()
    job_id = consolidator.enqueue_fact(
        app_name=isolated_settings.app_name,
        user_id="CUST-0101",
        customer_id="CUST-0101",
        raw_fact=(
            "Customer prefers store credit notifications; never store alice.rivera@example.com "
            "or phone 555-234-5678."
        ),
    )
    enqueue_elapsed_s = time.perf_counter() - t0
    assert job_id.startswith("MEM-")
    # Enqueue must return immediately without waiting for the 150ms background consolidation
    assert enqueue_elapsed_s < 0.05

    await consolidator.flush(timeout_s=5.0)
    await consolidator.stop(drain=False)

    assert len(consolidator.processed_jobs) == 1
    job_record = consolidator.processed_jobs[0]
    assert job_record["persisted"] is True
    assert "alice.rivera@example.com" not in job_record["sanitized_text"]
    assert "555-234-5678" not in job_record["sanitized_text"]
    assert "[REDACTED_EMAIL]" in job_record["sanitized_text"]
    assert "[REDACTED_PHONE]" in job_record["sanitized_text"]

    # Confirm persisted & searchable in persistent SqliteMemoryService
    search_resp = await memory_service.search_memory(
        app_name=isolated_settings.app_name,
        user_id="CUST-0101",
        query="store credit",
    )
    assert len(search_resp.memories) >= 1
    stored_text = search_resp.memories[0].content.parts[0].text
    assert "store credit" in stored_text
    assert "alice.rivera@example.com" not in stored_text
