"""Shared pytest fixtures for isolated SQLite operational/session/memory stores."""

from __future__ import annotations

from pathlib import Path

import pytest

from order_ops_agent.config import Settings
from order_ops_agent.data.store import OperationalStore, reset_operational_store


@pytest.fixture
def isolated_store(tmp_path: Path) -> OperationalStore:
    """Create a fresh synthetic SQLite operational DB per test."""
    return reset_operational_store(tmp_path / "novacart_ops.db")


@pytest.fixture
def isolated_settings(tmp_path: Path) -> Settings:
    """Return isolated Settings pointing all persistent stores into pytest tmp_path."""
    reset_operational_store(tmp_path / "novacart_ops.db")
    return Settings(
        app_env="test",
        app_name="order_ops_agent",
        session_backend="sqlite",
        session_db_url=f"sqlite+aiosqlite:///{tmp_path / 'sessions.db'}",
        memory_backend="sqlite",
        memory_db_path=str(tmp_path / "memory.db"),
        operational_db_path=str(tmp_path / "novacart_ops.db"),
        hitl_refund_threshold_usd=100.0,
        hitl_cancel_threshold_usd=150.0,
        max_single_refund_usd=1000.0,
        otel_exporter="none",
        enable_cloud_dlp=False,
    )
