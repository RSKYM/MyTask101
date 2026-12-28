"""Category 5 Tests: Automated evaluation suite, Secret Manager, and Terraform IaC."""

from __future__ import annotations

import re
from pathlib import Path

from evals.run_evals import (
    run_deterministic_eval_suite,
    validate_golden_dataset_schemas,
)
from order_ops_agent.config import SecretProvider

REPO_ROOT = Path(__file__).resolve().parents[1]


class _FakeSecretManagerBackend:
    """In-memory Google Cloud Secret Manager stand-in for testing secure injection."""

    def __init__(self, secrets: dict[str, str]) -> None:
        self._secrets = secrets
        self.requested: list[tuple[str, str]] = []

    def access_secret_version(self, secret_name: str, version: str = "latest") -> str:
        self.requested.append((secret_name, version))
        if secret_name not in self._secrets:
            raise KeyError(secret_name)
        return self._secrets[secret_name]


def test_secret_provider_prefers_secret_manager_and_caches() -> None:
    """Verify SecretProvider fetches from Secret Manager without hardcoding credentials."""
    fake_sm = _FakeSecretManagerBackend({"novacart-gemini-api-key": "sm-injected-value"})
    provider = SecretProvider(
        project_id="sandbox-project",
        secret_manager_enabled=True,
        backend=fake_sm,
    )
    first = provider.get_secret(
        env_var="NON_EXISTENT_TEST_ENV_KEY",
        secret_name="novacart-gemini-api-key",
        required=True,
    )
    second = provider.get_secret(
        env_var="NON_EXISTENT_TEST_ENV_KEY",
        secret_name="novacart-gemini-api-key",
        required=True,
    )
    assert first == "sm-injected-value"
    assert second == "sm-injected-value"
    # Second read served from in-memory cache (1 RPC total)
    assert len(fake_sm.requested) == 1


def test_repository_contains_zero_hardcoded_secrets_or_private_keys() -> None:
    """Static security gate: ensure zero hardcoded API keys, tokens, or private keys."""
    secret_patterns = [
        re.compile(r"AIza[0-9A-Za-z_-]{35}"),
        re.compile(r"sk-[A-Za-z0-9]{20,}"),
        re.compile(r"ya29\.[0-9A-Za-z_-]+"),
        re.compile(r"-----BEGIN (?:RSA |EC )?PRIVATE KEY-----"),
    ]
    checked_files = 0
    for ext in ("*.py", "*.tf", "*.yml", "*.yaml", "*.json", "*.md", "Dockerfile"):
        for path in REPO_ROOT.rglob(ext):
            if ".venv" in path.parts or ".git" in path.parts:
                continue
            if path.name == "test_eval_and_infra.py" or path.name == "pii_redactor.py":
                continue
            text = path.read_text(encoding="utf-8", errors="ignore")
            checked_files += 1
            for pattern in secret_patterns:
                assert not pattern.search(text), f"Forbidden pattern {pattern.pattern} in {path}"
    assert checked_files >= 15


def test_terraform_iac_and_ci_artifacts_exist_and_define_core_resources() -> None:
    """Verify Terraform IaC provisions Cloud Run, Secret Manager, Cloud SQL, and IAM SA."""
    main_tf = (REPO_ROOT / "terraform" / "main.tf").read_text(encoding="utf-8")
    assert 'resource "google_cloud_run_v2_service"' in main_tf
    assert 'resource "google_secret_manager_secret"' in main_tf
    assert 'resource "google_sql_database_instance"' in main_tf
    assert 'resource "google_service_account"' in main_tf
    assert "secret_key_ref" in main_tf
    assert "dlp.googleapis.com" in main_tf
    assert "cloudtrace.googleapis.com" in main_tf

    ci_yml = (REPO_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert "pytest" in ci_yml
    assert "evals.run_evals" in ci_yml
    assert "terraform validate" in ci_yml


async def test_golden_eval_dataset_schema_and_deterministic_regression_suite() -> None:
    """Verify ADK EvalSet/EvalConfig validate cleanly and all 6 golden eval cases pass."""
    eval_set, eval_config = validate_golden_dataset_schemas()
    assert len(eval_set.eval_cases) == 6
    assert eval_config.criteria["tool_trajectory_avg_score"] == 0.9

    summary = await run_deterministic_eval_suite()
    assert summary["passed"] is True, f"Eval regression failed: {summary}"
    assert summary["cases_passed"] == 6
    assert summary["otel_spans_captured"] > 0
