"""Factories for persistent ADK SessionService and MemoryService backends.

Supports:
- Local persistent SQLite (`DatabaseSessionService` + `SqliteMemoryService` FTS)
- Production Cloud SQL PostgreSQL (`DatabaseSessionService` with Secret Manager URL)
- Managed Vertex AI Agent Engine (`VertexAiSessionService` + `VertexAiMemoryBankService`)
"""

from __future__ import annotations

from pathlib import Path

from google.adk.memory import (
    BaseMemoryService,
    SqliteMemoryService,
    VertexAiMemoryBankService,
)
from google.adk.sessions import (
    BaseSessionService,
    DatabaseSessionService,
    VertexAiSessionService,
)

from order_ops_agent.config import SecretProvider, Settings, get_settings


def _ensure_sqlite_parent_dir(db_url: str) -> None:
    """Create parent directory if db_url points to a file-backed SQLite database."""
    for prefix in ("sqlite+aiosqlite:///", "sqlite:///"):
        if db_url.startswith(prefix):
            raw_path = db_url[len(prefix) :]
            if raw_path and raw_path != ":memory:":
                Path(raw_path).parent.mkdir(parents=True, exist_ok=True)


def create_session_service(
    settings: Settings | None = None,
    secret_provider: SecretProvider | None = None,
) -> BaseSessionService:
    """Instantiate a persistent ADK session service backed by DB or Vertex AI."""
    cfg = settings or get_settings()
    backend = cfg.session_backend.lower()

    if backend == "vertex":
        if not cfg.gcp_project_id or not cfg.vertex_agent_engine_id:
            raise ValueError(
                "SESSION_BACKEND='vertex' requires GOOGLE_CLOUD_PROJECT and "
                "VERTEX_AGENT_ENGINE_ID to be configured."
            )
        return VertexAiSessionService(
            project=cfg.gcp_project_id,
            location=cfg.gcp_location,
            agent_engine_id=cfg.vertex_agent_engine_id,
        )

    db_url = cfg.session_db_url
    if backend == "postgres":
        provider = secret_provider or cfg.build_secret_provider()
        resolved_url = provider.get_secret(
            env_var="SESSION_DB_URL",
            secret_name=cfg.secret_name_db_url,
            required=True,
        )
        assert resolved_url is not None
        db_url = resolved_url

    _ensure_sqlite_parent_dir(db_url)
    return DatabaseSessionService(db_url=db_url)


def create_memory_service(settings: Settings | None = None) -> BaseMemoryService:
    """Instantiate a persistent ADK long-term memory service (SQLite FTS or Memory Bank)."""
    cfg = settings or get_settings()
    backend = cfg.memory_backend.lower()

    if backend == "vertex_memory_bank":
        if not cfg.gcp_project_id or not cfg.vertex_agent_engine_id:
            raise ValueError(
                "MEMORY_BACKEND='vertex_memory_bank' requires GOOGLE_CLOUD_PROJECT "
                "and VERTEX_AGENT_ENGINE_ID to be configured."
            )
        return VertexAiMemoryBankService(
            project=cfg.gcp_project_id,
            location=cfg.gcp_location,
            agent_engine_id=cfg.vertex_agent_engine_id,
        )

    db_path = Path(cfg.memory_db_path)
    if str(db_path) != ":memory:":
        db_path.parent.mkdir(parents=True, exist_ok=True)
    return SqliteMemoryService(db_path=db_path, fts="auto")
