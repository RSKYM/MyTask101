"""Configuration, strategic model routing, and Google Cloud Secret Manager integration.

All secrets are resolved securely at runtime through Secret Manager (in GCP
environments) or environment variables (for local development). No credentials
or API keys are ever hardcoded in source code.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from enum import StrEnum
from functools import lru_cache
from typing import Protocol

from dotenv import load_dotenv

load_dotenv()


class ModelTier(StrEnum):
    """Strategic model tiers mapped to task complexity and latency budgets."""

    FAST = "fast"
    REASONING = "reasoning"


class TaskCategory(StrEnum):
    """Domain task types routed to appropriate LLM tiers."""

    INTENT_TRIAGE = "intent_triage"
    DATA_LOOKUP = "data_lookup"
    SHIPMENT_TRACKING = "shipment_tracking"
    RESPONSE_DRAFTING = "response_drafting"
    HISTORY_SUMMARIZATION = "history_summarization"
    POLICY_EVALUATION = "policy_evaluation"
    FINANCIAL_EXECUTION = "financial_execution"
    SELF_EVALUATION_CRITIQUE = "self_evaluation_critique"
    COMPLEX_ESCALATION = "complex_escalation"


class SecretBackend(Protocol):
    """Protocol for secret retrieval backends (supports DI and unit testing)."""

    def access_secret_version(self, secret_name: str, version: str = "latest") -> str:
        """Return the UTF-8 decoded secret payload."""


class GoogleCloudSecretManagerBackend:
    """Thin wrapper over Google Cloud Secret Manager API."""

    def __init__(self, project_id: str) -> None:
        self._project_id = project_id
        self._client = None

    def _get_client(self):
        if self._client is None:
            from google.cloud import secretmanager

            self._client = secretmanager.SecretManagerServiceClient()
        return self._client

    def access_secret_version(self, secret_name: str, version: str = "latest") -> str:
        """Fetch a secret payload from projects/{project}/secrets/{name}/versions/{version}."""
        client = self._get_client()
        resource_name = (
            f"projects/{self._project_id}/secrets/{secret_name}/versions/{version}"
        )
        response = client.access_secret_version(request={"name": resource_name})
        return response.payload.data.decode("utf-8").strip()


class SecretProvider:
    """Secure secret resolver favoring Google Cloud Secret Manager with env fallback.

    Secrets are cached in-memory per process to avoid redundant RPCs while never
    being written to disk or emitted to structured logs.
    """

    def __init__(
        self,
        *,
        project_id: str | None = None,
        secret_manager_enabled: bool = False,
        backend: SecretBackend | None = None,
    ) -> None:
        self._project_id = project_id
        self._secret_manager_enabled = secret_manager_enabled
        self._backend = backend
        self._cache: dict[str, str] = {}

    def get_secret(
        self,
        *,
        env_var: str,
        secret_name: str | None = None,
        version: str = "latest",
        required: bool = False,
    ) -> str | None:
        """Resolve a secret from Secret Manager first (when enabled), else env var."""
        cache_key = f"{env_var}:{secret_name or ''}:{version}"
        if cache_key in self._cache:
            return self._cache[cache_key]

        value: str | None = None
        if self._secret_manager_enabled and secret_name:
            backend = self._backend
            if backend is None and self._project_id:
                backend = GoogleCloudSecretManagerBackend(self._project_id)
            if backend is not None:
                try:
                    value = backend.access_secret_version(secret_name, version=version)
                except Exception as exc:
                    if required and not os.getenv(env_var):
                        raise RuntimeError(
                            f"Failed to retrieve required secret '{secret_name}' "
                            f"from Secret Manager: {type(exc).__name__}"
                        ) from exc

        if not value:
            env_val = os.getenv(env_var, "").strip()
            if env_val and not env_val.startswith("your-"):
                value = env_val

        if not value and required:
            raise RuntimeError(
                f"Required secret missing: configure Secret Manager secret "
                f"'{secret_name}' or environment variable '{env_var}'."
            )

        if value:
            self._cache[cache_key] = value
        return value


@dataclass(frozen=True)
class ModelRouter:
    """Strategic model router selecting Flash vs Pro by task complexity.

    - Fast tasks (routing, lookups, summarization, drafting) -> `fast_model` (Flash)
    - High-stakes reasoning (policy, refunds, self-eval critique) -> `reasoning_model` (Pro)
    """

    fast_model: str = "gemini-2.5-flash"
    reasoning_model: str = "gemini-2.5-pro"

    _ROUTING_TABLE: dict[TaskCategory, ModelTier] = field(
        default_factory=lambda: {
            TaskCategory.INTENT_TRIAGE: ModelTier.FAST,
            TaskCategory.DATA_LOOKUP: ModelTier.FAST,
            TaskCategory.SHIPMENT_TRACKING: ModelTier.FAST,
            TaskCategory.RESPONSE_DRAFTING: ModelTier.FAST,
            TaskCategory.HISTORY_SUMMARIZATION: ModelTier.FAST,
            TaskCategory.POLICY_EVALUATION: ModelTier.REASONING,
            TaskCategory.FINANCIAL_EXECUTION: ModelTier.REASONING,
            TaskCategory.SELF_EVALUATION_CRITIQUE: ModelTier.REASONING,
            TaskCategory.COMPLEX_ESCALATION: ModelTier.REASONING,
        },
        repr=False,
    )

    def tier_for(self, task: TaskCategory) -> ModelTier:
        """Return the configured model tier for a task category."""
        return self._ROUTING_TABLE[task]

    def model_for(self, task: TaskCategory) -> str:
        """Return the concrete Gemini model identifier for a task category."""
        tier = self.tier_for(task)
        return self.fast_model if tier == ModelTier.FAST else self.reasoning_model


def _env_bool(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class Settings:
    """Immutable application settings loaded from environment and Secret Manager."""

    app_env: str = "development"
    app_name: str = "order_ops_agent"
    log_level: str = "INFO"

    gcp_project_id: str | None = None
    gcp_location: str = "us-central1"
    use_vertex_ai: bool = False

    model_fast: str = "gemini-2.5-flash"
    model_reasoning: str = "gemini-2.5-pro"

    secret_manager_enabled: bool = False
    secret_name_gemini_api_key: str = "novacart-gemini-api-key"  # noqa: S105
    secret_name_db_url: str = "novacart-session-db-url"  # noqa: S105

    session_backend: str = "sqlite"
    session_db_url: str = "sqlite+aiosqlite:///./data/sessions.db"
    memory_backend: str = "sqlite"
    memory_db_path: str = "./data/memory.db"
    operational_db_path: str = "./data/novacart_ops.db"
    vertex_agent_engine_id: str | None = None

    compaction_interval: int = 4
    compaction_overlap_size: int = 1
    compaction_token_threshold: int = 4000
    compaction_event_retention_size: int = 2
    context_cache_min_tokens: int = 2048
    context_cache_ttl_seconds: int = 1800

    hitl_refund_threshold_usd: float = 100.0
    hitl_cancel_threshold_usd: float = 150.0
    max_single_refund_usd: float = 1000.0

    otel_service_name: str = "novacart-order-ops-agent"
    otel_exporter: str = "none"
    enable_cloud_dlp: bool = False

    @property
    def model_router(self) -> ModelRouter:
        """Return the strategic model router bound to configured model names."""
        return ModelRouter(
            fast_model=self.model_fast,
            reasoning_model=self.model_reasoning,
        )

    def build_secret_provider(
        self, backend: SecretBackend | None = None
    ) -> SecretProvider:
        """Create a SecretProvider configured from these settings."""
        return SecretProvider(
            project_id=self.gcp_project_id,
            secret_manager_enabled=self.secret_manager_enabled,
            backend=backend,
        )

    @classmethod
    def from_env(cls) -> Settings:
        """Construct Settings from process environment variables."""
        return cls(
            app_env=os.getenv("APP_ENV", "development"),
            app_name=os.getenv("APP_NAME", "order_ops_agent"),
            log_level=os.getenv("LOG_LEVEL", "INFO"),
            gcp_project_id=os.getenv("GOOGLE_CLOUD_PROJECT") or None,
            gcp_location=os.getenv("GOOGLE_CLOUD_LOCATION", "us-central1"),
            use_vertex_ai=_env_bool("GOOGLE_GENAI_USE_VERTEXAI", False),
            model_fast=os.getenv("MODEL_FAST", "gemini-2.5-flash"),
            model_reasoning=os.getenv("MODEL_REASONING", "gemini-2.5-pro"),
            secret_manager_enabled=_env_bool("SECRET_MANAGER_ENABLED", False),
            secret_name_gemini_api_key=os.getenv(
                "SECRET_NAME_GEMINI_API_KEY", "novacart-gemini-api-key"
            ),
            secret_name_db_url=os.getenv(
                "SECRET_NAME_DB_URL", "novacart-session-db-url"
            ),
            session_backend=os.getenv("SESSION_BACKEND", "sqlite"),
            session_db_url=os.getenv(
                "SESSION_DB_URL", "sqlite+aiosqlite:///./data/sessions.db"
            ),
            memory_backend=os.getenv("MEMORY_BACKEND", "sqlite"),
            memory_db_path=os.getenv("MEMORY_DB_PATH", "./data/memory.db"),
            operational_db_path=os.getenv(
                "OPERATIONAL_DB_PATH", "./data/novacart_ops.db"
            ),
            vertex_agent_engine_id=os.getenv("VERTEX_AGENT_ENGINE_ID") or None,
            compaction_interval=int(os.getenv("COMPACTION_INTERVAL", "4")),
            compaction_overlap_size=int(os.getenv("COMPACTION_OVERLAP_SIZE", "1")),
            compaction_token_threshold=int(
                os.getenv("COMPACTION_TOKEN_THRESHOLD", "4000")
            ),
            compaction_event_retention_size=int(
                os.getenv("COMPACTION_EVENT_RETENTION_SIZE", "2")
            ),
            context_cache_min_tokens=int(
                os.getenv("CONTEXT_CACHE_MIN_TOKENS", "2048")
            ),
            context_cache_ttl_seconds=int(
                os.getenv("CONTEXT_CACHE_TTL_SECONDS", "1800")
            ),
            hitl_refund_threshold_usd=float(
                os.getenv("HITL_REFUND_THRESHOLD_USD", "100.0")
            ),
            hitl_cancel_threshold_usd=float(
                os.getenv("HITL_CANCEL_THRESHOLD_USD", "150.0")
            ),
            max_single_refund_usd=float(os.getenv("MAX_SINGLE_REFUND_USD", "1000.0")),
            otel_service_name=os.getenv(
                "OTEL_SERVICE_NAME", "novacart-order-ops-agent"
            ),
            otel_exporter=os.getenv("OTEL_EXPORTER", "none"),
            enable_cloud_dlp=_env_bool("ENABLE_CLOUD_DLP", False),
        )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached process settings."""
    return Settings.from_env()
