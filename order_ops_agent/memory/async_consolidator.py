"""Non-blocking background worker for asynchronous memory extraction & consolidation.

Expensive memory consolidation (PII redaction via Cloud DLP/regex, fact extraction,
and persistent vector/FTS memory storage writes) executes off the live request path
via an `asyncio.Queue` worker so user responses are never delayed.
"""

from __future__ import annotations

import asyncio
import time
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from google.adk.events import Event
from google.adk.memory import BaseMemoryService
from google.adk.memory.memory_entry import MemoryEntry
from google.adk.sessions import Session
from google.genai import types

from order_ops_agent.observability.logging import get_logger
from order_ops_agent.observability.pii_redactor import PiiRedactor, get_pii_redactor
from order_ops_agent.observability.tracing import get_tracer


@dataclass(frozen=True)
class MemoryConsolidationJob:
    """Queued asynchronous memory consolidation payload."""

    job_id: str
    app_name: str
    user_id: str
    customer_id: str
    raw_fact: str
    session: Session | None = None
    enqueued_at: str = field(default_factory=lambda: datetime.now(UTC).isoformat())
    metadata: dict[str, Any] = field(default_factory=dict)


class AsyncMemoryConsolidator:
    """Background asyncio queue processor for PII-safe long-term memory persistence."""

    def __init__(
        self,
        *,
        memory_service: BaseMemoryService | None = None,
        redactor: PiiRedactor | None = None,
        simulated_consolidation_delay_s: float = 0.0,
    ) -> None:
        self._memory_service = memory_service
        self._redactor = redactor or get_pii_redactor()
        self._simulated_delay_s = simulated_consolidation_delay_s
        self._queue: asyncio.Queue[MemoryConsolidationJob] = asyncio.Queue()
        self._worker_task: asyncio.Task[None] | None = None
        self._processed_jobs: list[dict[str, Any]] = []
        self._logger = get_logger("novacart.memory.async_consolidator")

    def bind_memory_service(self, memory_service: BaseMemoryService) -> None:
        """Attach or swap the underlying persistent ADK BaseMemoryService."""
        self._memory_service = memory_service

    @property
    def processed_jobs(self) -> list[dict[str, Any]]:
        """Read-only copy of completed background consolidation job records."""
        return list(self._processed_jobs)

    @property
    def is_running(self) -> bool:
        """True when the background worker task is active."""
        return self._worker_task is not None and not self._worker_task.done()

    def ensure_started(self) -> None:
        """Lazily spawn the background worker on the currently running event loop."""
        if self.is_running:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        self._worker_task = loop.create_task(
            self._worker_loop(), name="novacart-async-memory-worker"
        )

    def enqueue_fact(
        self,
        *,
        app_name: str,
        user_id: str,
        customer_id: str,
        raw_fact: str,
        metadata: dict[str, Any] | None = None,
    ) -> str:
        """Non-blocking enqueue of a customer preference or summary for async storage."""
        job_id = f"MEM-{uuid.uuid4().hex[:8].upper()}"
        job = MemoryConsolidationJob(
            job_id=job_id,
            app_name=app_name,
            user_id=user_id,
            customer_id=customer_id,
            raw_fact=raw_fact,
            metadata=metadata or {},
        )
        self._queue.put_nowait(job)
        self.ensure_started()
        self._logger.info(
            "async_memory_job_enqueued",
            job_id=job_id,
            customer_id=customer_id,
            queue_depth=self._queue.qsize(),
        )
        return job_id

    def enqueue_session(self, session: Session, *, customer_id: str | None = None) -> str:
        """Non-blocking enqueue of a completed session for background distillation."""
        job_id = f"MEM-{uuid.uuid4().hex[:8].upper()}"
        extracted_lines: list[str] = []
        for event in session.events[-8:]:
            content = getattr(event, "content", None)
            if not content or not getattr(content, "parts", None):
                continue
            author = getattr(event, "author", "unknown")
            for part in content.parts:
                text = getattr(part, "text", None)
                if text:
                    extracted_lines.append(f"{author}: {text.strip()}")
        condensed = " | ".join(extracted_lines)[:1000] if extracted_lines else ""
        job = MemoryConsolidationJob(
            job_id=job_id,
            app_name=session.app_name,
            user_id=session.user_id,
            customer_id=customer_id or session.user_id,
            raw_fact=condensed or f"Session {session.id} completed.",
            session=session,
            metadata={"session_id": session.id, "event_count": len(session.events)},
        )
        self._queue.put_nowait(job)
        self.ensure_started()
        self._logger.info(
            "async_session_consolidation_enqueued",
            job_id=job_id,
            session_id=session.id,
            queue_depth=self._queue.qsize(),
        )
        return job_id

    async def flush(self, timeout_s: float = 5.0) -> None:
        """Await completion of all queued background jobs (used for shutdown & tests)."""
        self.ensure_started()
        await asyncio.wait_for(self._queue.join(), timeout=timeout_s)

    async def stop(self, *, drain: bool = True, timeout_s: float = 5.0) -> None:
        """Gracefully drain queued consolidation work and stop the background task."""
        if drain and self.is_running:
            try:
                await self.flush(timeout_s=timeout_s)
            except TimeoutError:
                self._logger.warning("async_memory_flush_timeout", timeout_s=timeout_s)
        if self._worker_task is not None and not self._worker_task.done():
            self._worker_task.cancel()
            try:
                await self._worker_task
            except asyncio.CancelledError:
                pass
        self._worker_task = None

    async def _worker_loop(self) -> None:
        while True:
            job = await self._queue.get()
            try:
                await self._process_job(job)
            except Exception as exc:
                self._logger.error(
                    "async_memory_job_failed",
                    job_id=job.job_id,
                    error_type=type(exc).__name__,
                )
            finally:
                self._queue.task_done()

    async def _process_job(self, job: MemoryConsolidationJob) -> None:
        tracer = get_tracer()
        start = time.perf_counter()
        with tracer.start_as_current_span("agentops.memory.async_consolidate") as span:
            span.set_attribute("memory.job_id", job.job_id)
            span.set_attribute("memory.customer_id", job.customer_id)

            if self._simulated_delay_s > 0:
                await asyncio.sleep(self._simulated_delay_s)

            # Mandatory PII redaction BEFORE any memory persistence
            redaction = self._redactor.redact_text(job.raw_fact)
            sanitized_text = f"[{job.customer_id}] {redaction.redacted_text}"
            span.set_attribute("memory.pii_redacted", redaction.had_pii)
            span.set_attribute("memory.redaction_backend", redaction.backend_used)

            persisted = False
            if self._memory_service is not None:
                sanitized_content = types.Content(
                    role="model",
                    parts=[types.Part.from_text(text=sanitized_text)],
                )
                session_id = str(job.metadata.get("session_id") or f"async-{job.job_id}")
                event = Event(
                    invocation_id=job.job_id,
                    author="async_memory_consolidator",
                    content=sanitized_content,
                )
                try:
                    await self._memory_service.add_events_to_memory(
                        app_name=job.app_name,
                        user_id=job.user_id,
                        events=[event],
                        session_id=session_id,
                        custom_metadata={
                            "job_id": job.job_id,
                            "customer_id": job.customer_id,
                            "pii_scrubbed": True,
                        },
                    )
                    persisted = True
                except NotImplementedError:
                    entry = MemoryEntry(
                        content=sanitized_content,
                        author="async_memory_consolidator",
                        timestamp=datetime.now(UTC).isoformat(),
                        custom_metadata={
                            "job_id": job.job_id,
                            "customer_id": job.customer_id,
                            "pii_scrubbed": True,
                            **job.metadata,
                        },
                    )
                    await self._memory_service.add_memory(
                        app_name=job.app_name,
                        user_id=job.user_id,
                        memories=[entry],
                        custom_metadata={"job_id": job.job_id, "pii_scrubbed": True},
                    )
                    persisted = True

            latency_ms = round((time.perf_counter() - start) * 1000.0, 2)
            record = {
                "job_id": job.job_id,
                "customer_id": job.customer_id,
                "sanitized_text": sanitized_text,
                "pii_findings": redaction.findings,
                "persisted": persisted,
                "latency_ms": latency_ms,
            }
            self._processed_jobs.append(record)
            self._logger.info(
                "async_memory_job_completed",
                job_id=job.job_id,
                customer_id=job.customer_id,
                pii_redacted=redaction.had_pii,
                pii_findings=redaction.findings,
                persisted=persisted,
                latency_ms=latency_ms,
            )


_consolidator_instance: AsyncMemoryConsolidator | None = None


def get_memory_consolidator() -> AsyncMemoryConsolidator:
    """Return process-wide AsyncMemoryConsolidator instance."""
    global _consolidator_instance
    if _consolidator_instance is None:
        _consolidator_instance = AsyncMemoryConsolidator()
    return _consolidator_instance


def set_memory_consolidator(consolidator: AsyncMemoryConsolidator) -> None:
    """Replace the global AsyncMemoryConsolidator (for runtime wiring & tests)."""
    global _consolidator_instance
    _consolidator_instance = consolidator
