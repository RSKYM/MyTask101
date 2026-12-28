"""Production & CLI runtime wiring persistent sessions, memory, telemetry, secrets, and HITL."""

from __future__ import annotations

import argparse
import asyncio
import io
import os
import uuid
from dataclasses import dataclass
from typing import Any

from google.adk.apps import App
from google.adk.memory import BaseMemoryService
from google.adk.runners import Runner
from google.adk.sessions import BaseSessionService
from google.genai import types
from opentelemetry.sdk.trace.export import SpanExporter

from order_ops_agent.agent import build_app
from order_ops_agent.config import SecretProvider, Settings, get_settings
from order_ops_agent.memory.async_consolidator import (
    AsyncMemoryConsolidator,
    set_memory_consolidator,
)
from order_ops_agent.memory.session_factory import (
    create_memory_service,
    create_session_service,
)
from order_ops_agent.observability.logging import configure_logging, get_logger
from order_ops_agent.observability.tracing import configure_tracing


@dataclass
class AgentRuntime:
    """Bundled runtime holding configured ADK Runner, persistent services, and async worker."""

    app: App
    runner: Runner
    session_service: BaseSessionService
    memory_service: BaseMemoryService
    consolidator: AsyncMemoryConsolidator
    settings: Settings

    async def send_message(
        self,
        *,
        user_id: str,
        session_id: str,
        text: str,
    ) -> dict[str, Any]:
        """Run one user turn and return final text plus any pending HITL confirmation calls."""
        session = await self.session_service.get_session(
            app_name=self.app.name,
            user_id=user_id,
            session_id=session_id,
        )
        if session is None:
            await self.session_service.create_session(
                app_name=self.app.name,
                user_id=user_id,
                session_id=session_id,
            )

        message = types.Content(
            role="user",
            parts=[types.Part.from_text(text=text)],
        )
        final_texts: list[str] = []
        pending_confirmations: list[dict[str, Any]] = []
        invocation_id: str | None = None

        async for event in self.runner.run_async(
            user_id=user_id,
            session_id=session_id,
            new_message=message,
        ):
            invocation_id = event.invocation_id
            if event.content and event.content.parts:
                for part in event.content.parts:
                    fc = getattr(part, "function_call", None)
                    if fc and fc.name == "adk_request_confirmation":
                        pending_confirmations.append(
                            {
                                "confirmation_call_id": fc.id,
                                "args": dict(fc.args or {}),
                                "invocation_id": event.invocation_id,
                            }
                        )
                    elif getattr(part, "text", None) and event.is_final_response():
                        final_texts.append(part.text)

        return {
            "session_id": session_id,
            "invocation_id": invocation_id,
            "response_text": "\n".join(final_texts).strip(),
            "pending_confirmations": pending_confirmations,
        }

    async def resume_confirmation(
        self,
        *,
        user_id: str,
        session_id: str,
        invocation_id: str,
        confirmation_call_id: str,
        confirmed: bool,
        payload: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Resume a paused HITL invocation with explicit human approve/reject decision."""
        confirmation_part = types.Part(
            function_response=types.FunctionResponse(
                id=confirmation_call_id,
                name="adk_request_confirmation",
                response={
                    "confirmed": confirmed,
                    "payload": payload or {},
                },
            )
        )
        resume_content = types.Content(role="user", parts=[confirmation_part])
        final_texts: list[str] = []

        async for event in self.runner.run_async(
            user_id=user_id,
            session_id=session_id,
            invocation_id=invocation_id,
            new_message=resume_content,
        ):
            if event.content and event.content.parts:
                for part in event.content.parts:
                    if getattr(part, "text", None) and event.is_final_response():
                        final_texts.append(part.text)

        return {
            "session_id": session_id,
            "invocation_id": invocation_id,
            "confirmed": confirmed,
            "response_text": "\n".join(final_texts).strip(),
        }

    async def close(self) -> None:
        """Gracefully drain background memory jobs and close ADK plugins."""
        await self.consolidator.stop(drain=True)
        await self.runner.close()


def bootstrap_runtime(
    *,
    settings: Settings | None = None,
    secret_provider: SecretProvider | None = None,
    fast_llm: Any = None,
    reasoning_llm: Any = None,
    summarizer_llm: Any = None,
    log_stream: io.TextIOBase | None = None,
    trace_exporter: SpanExporter | None = None,
) -> AgentRuntime:
    """Initialize logging, tracing, Secret Manager keys, persistent storage, and ADK Runner."""
    cfg = settings or get_settings()
    configure_logging(log_level=cfg.log_level, stream=log_stream)
    configure_tracing(
        service_name=cfg.otel_service_name,
        exporter_mode=cfg.otel_exporter,
        custom_exporter=trace_exporter,
    )
    logger = get_logger("novacart.runtime")

    provider = secret_provider or cfg.build_secret_provider()
    if not cfg.use_vertex_ai and not os.getenv("GOOGLE_API_KEY"):
        api_key = provider.get_secret(
            env_var="GOOGLE_API_KEY",
            secret_name=cfg.secret_name_gemini_api_key,
            required=False,
        )
        if api_key:
            os.environ["GOOGLE_API_KEY"] = api_key

    session_service = create_session_service(cfg, secret_provider=provider)
    memory_service = create_memory_service(cfg)

    consolidator = AsyncMemoryConsolidator(memory_service=memory_service)
    set_memory_consolidator(consolidator)

    adk_app = build_app(
        settings=cfg,
        fast_llm=fast_llm,
        reasoning_llm=reasoning_llm,
        summarizer_llm=summarizer_llm,
        consolidator=consolidator,
    )
    runner = Runner(
        app=adk_app,
        session_service=session_service,
        memory_service=memory_service,
        auto_create_session=True,
    )
    logger.info(
        "runtime_bootstrapped",
        app_name=adk_app.name,
        session_backend=cfg.session_backend,
        memory_backend=cfg.memory_backend,
        fast_model=cfg.model_fast,
        reasoning_model=cfg.model_reasoning,
    )
    return AgentRuntime(
        app=adk_app,
        runner=runner,
        session_service=session_service,
        memory_service=memory_service,
        consolidator=consolidator,
        settings=cfg,
    )


async def _run_interactive_cli(user_id: str, session_id: str, prompt: str | None) -> None:
    runtime = bootstrap_runtime()
    logger = get_logger("novacart.cli")
    try:
        if prompt:
            result = await runtime.send_message(
                user_id=user_id,
                session_id=session_id,
                text=prompt,
            )
            logger.info("cli_single_turn_complete", session_id=session_id)
            if result["response_text"]:
                import sys

                sys.stdout.write(result["response_text"] + "\n")
            if result["pending_confirmations"]:
                import sys

                sys.stdout.write(
                    "[HITL PAUSED] Pending confirmation: "
                    f"{result['pending_confirmations']}\n"
                )
            return

        import sys

        sys.stdout.write(
            f"NovaCart Order Ops Agent ready (session={session_id}). Type 'exit' to quit.\n"
        )
        while True:
            sys.stdout.write("\nYou> ")
            sys.stdout.flush()
            line = sys.stdin.readline()
            if not line or line.strip().lower() in {"exit", "quit"}:
                break
            result = await runtime.send_message(
                user_id=user_id,
                session_id=session_id,
                text=line.strip(),
            )
            if result["response_text"]:
                sys.stdout.write(f"Agent> {result['response_text']}\n")
            for conf in result["pending_confirmations"]:
                sys.stdout.write(
                    f"\n[HITL APPROVAL REQUIRED] {conf['args']}\nApprove? [y/N]: "
                )
                sys.stdout.flush()
                answer = sys.stdin.readline().strip().lower()
                resumed = await runtime.resume_confirmation(
                    user_id=user_id,
                    session_id=session_id,
                    invocation_id=conf["invocation_id"],
                    confirmation_call_id=conf["confirmation_call_id"],
                    confirmed=answer in {"y", "yes"},
                )
                sys.stdout.write(f"Agent> {resumed['response_text']}\n")
    finally:
        await runtime.close()


def main() -> None:
    """CLI entrypoint for interactive or single-turn agent execution."""
    parser = argparse.ArgumentParser(
        description="Run the NovaCart Order & Refund Operations ADK Agent."
    )
    parser.add_argument("--user-id", default="CUST-0101", help="Synthetic user ID.")
    parser.add_argument(
        "--session-id",
        default=f"sess-{uuid.uuid4().hex[:8]}",
        help="Persistent session identifier.",
    )
    parser.add_argument(
        "--prompt",
        default=None,
        help="Optional single prompt to execute non-interactively.",
    )
    args = parser.parse_args()
    asyncio.run(_run_interactive_cli(args.user_id, args.session_id, args.prompt))


if __name__ == "__main__":
    main()
