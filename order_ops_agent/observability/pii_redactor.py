"""Active PII redaction pipeline backed by Google Cloud DLP with regex fallback.

All telemetry logs, guardrailed model payloads, and asynchronous memory storage
writes pass through `PiiRedactor` before leaving memory or hitting storage.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Protocol

from order_ops_agent.config import get_settings

# Deterministic regex patterns for offline/local environments and defense-in-depth
_PATTERNS: list[tuple[str, re.Pattern[str], str]] = [
    (
        "EMAIL_ADDRESS",
        re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"),
        "[REDACTED_EMAIL]",
    ),
    (
        "US_SOCIAL_SECURITY_NUMBER",
        re.compile(r"\b\d{3}-\d{2}-\d{4}\b"),
        "[REDACTED_SSN]",
    ),
    (
        "CREDIT_CARD_NUMBER",
        re.compile(r"\b(?:\d[ -]*?){13,19}\b"),
        "[REDACTED_CARD]",
    ),
    (
        "PHONE_NUMBER",
        re.compile(
            r"(?<!\w)(?:\+?\d{1,3}[-.\s]?)?(?:\(\d{3}\)|\d{3})[-.\s]?\d{3}[-.\s]?\d{4}(?!\w)"
        ),
        "[REDACTED_PHONE]",
    ),
    (
        "API_KEY_OR_TOKEN",
        re.compile(r"\b(?:AIza[0-9A-Za-z_-]{35}|sk-[A-Za-z0-9]{20,}|Bearer\s+[A-Za-z0-9._-]{16,})\b"),
        "[REDACTED_SECRET]",
    ),
]

_SENSITIVE_KEY_NAMES = frozenset(
    {
        "api_key",
        "authorization",
        "password",
        "secret",
        "token",
        "credit_card",
        "card_number",
        "ssn",
        "email",
        "phone",
        "phone_number",
    }
)


class DlpBackend(Protocol):
    """Protocol for Google Cloud DLP de-identification backend."""

    def deidentify_text(self, text: str) -> tuple[str, list[str]]:
        """De-identify PII in text and return (redacted_text, detected_info_types)."""


class GoogleCloudDlpBackend:
    """Google Cloud Sensitive Data Protection (Cloud DLP) de-identification client."""

    INFO_TYPES = (
        "EMAIL_ADDRESS",
        "PHONE_NUMBER",
        "CREDIT_CARD_NUMBER",
        "US_SOCIAL_SECURITY_NUMBER",
        "STREET_ADDRESS",
    )

    def __init__(self, project_id: str) -> None:
        self._project_id = project_id
        self._client = None

    def _get_client(self):
        if self._client is None:
            from google.cloud import dlp_v2

            self._client = dlp_v2.DlpServiceClient()
        return self._client

    def deidentify_text(self, text: str) -> tuple[str, list[str]]:
        """Invoke Cloud DLP `deidentify_content` using replace-with-info-type transform."""
        client = self._get_client()
        parent = f"projects/{self._project_id}/locations/global"
        inspect_config = {
            "info_types": [{"name": info_type} for info_type in self.INFO_TYPES]
        }
        deidentify_config = {
            "info_type_transformations": {
                "transformations": [
                    {
                        "primitive_transformation": {
                            "replace_with_info_type_config": {}
                        }
                    }
                ]
            }
        }
        response = client.deidentify_content(
            request={
                "parent": parent,
                "inspect_config": inspect_config,
                "deidentify_config": deidentify_config,
                "item": {"value": text},
            }
        )
        redacted = response.item.value
        detected = [
            summary.info_type.name
            for summary in getattr(response.overview, "transformation_summaries", [])
            if getattr(summary, "info_type", None) and summary.info_type.name
        ]
        return redacted, detected


@dataclass(frozen=True)
class RedactionResult:
    """Outcome of scanning and scrubbing a text payload."""

    redacted_text: str
    findings: list[str]
    backend_used: str

    @property
    def had_pii(self) -> bool:
        """True if one or more sensitive patterns were detected and redacted."""
        return len(self.findings) > 0


class PiiRedactor:
    """Two-stage PII scrubber: optional Google Cloud DLP + deterministic regex guard."""

    def __init__(
        self,
        *,
        project_id: str | None = None,
        enable_cloud_dlp: bool = False,
        dlp_backend: DlpBackend | None = None,
    ) -> None:
        self._project_id = project_id
        self._enable_cloud_dlp = enable_cloud_dlp
        self._dlp_backend = dlp_backend

    def redact_text(self, text: str) -> RedactionResult:
        """Scrub PII from a text string, returning both redacted text and findings."""
        if not text:
            return RedactionResult(redacted_text=text, findings=[], backend_used="none")

        current = text
        findings: list[str] = []
        backend_used = "regex"

        if self._enable_cloud_dlp:
            backend = self._dlp_backend
            if backend is None and self._project_id:
                backend = GoogleCloudDlpBackend(self._project_id)
            if backend is not None:
                try:
                    current, dlp_findings = backend.deidentify_text(current)
                    findings.extend(dlp_findings)
                    backend_used = "cloud_dlp+regex"
                except Exception:
                    # Never block redaction on DLP network failure; regex defense always runs.
                    backend_used = "regex_fallback"

        for label, pattern, replacement in _PATTERNS:
            if pattern.search(current):
                current = pattern.sub(replacement, current)
                if label not in findings:
                    findings.append(label)

        return RedactionResult(
            redacted_text=current,
            findings=findings,
            backend_used=backend_used,
        )

    def contains_pii(self, text: str) -> bool:
        """Return True if the text contains unredacted PII or secret patterns."""
        return self.redact_text(text).had_pii

    def redact_payload(self, value: Any) -> Any:
        """Recursively scrub PII from strings, lists, tuples, and dictionaries."""
        if isinstance(value, str):
            return self.redact_text(value).redacted_text
        if isinstance(value, dict):
            cleaned: dict[Any, Any] = {}
            for key, item in value.items():
                key_str = str(key).lower()
                if key_str in _SENSITIVE_KEY_NAMES and isinstance(item, str) and item:
                    cleaned[key] = "[REDACTED_SENSITIVE_FIELD]"
                else:
                    cleaned[key] = self.redact_payload(item)
            return cleaned
        if isinstance(value, list):
            return [self.redact_payload(item) for item in value]
        if isinstance(value, tuple):
            return tuple(self.redact_payload(item) for item in value)
        return value


_redactor_instance: PiiRedactor | None = None


def get_pii_redactor() -> PiiRedactor:
    """Return process-wide PiiRedactor initialized from application settings."""
    global _redactor_instance
    if _redactor_instance is None:
        settings = get_settings()
        _redactor_instance = PiiRedactor(
            project_id=settings.gcp_project_id,
            enable_cloud_dlp=settings.enable_cloud_dlp,
        )
    return _redactor_instance
