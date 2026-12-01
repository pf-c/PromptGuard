"""PromptGuard exception types."""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from promptguard.config import ProviderName

_RE_BEARER = re.compile(r"(?i)(bearer\s+)[A-Za-z0-9_\-\.]{8,}")
_RE_URL_KEY = re.compile(r"(?i)([?&]key=)[^&\s'\"]+")
_RE_QUOTED_KEY_VAL = re.compile(
    r"""(?i)((?:[a-z0-9_-]*api[_-]?key)["']?\s*[:=]\s*)(["'])([^"']+)\2"""
)
_RE_AUTH_HEADER = re.compile(r"(?i)(api[_-]?key[\s:=]+)[A-Za-z0-9_\-\.]{8,}")
_RE_OPENAI_KEY = re.compile(r"sk-[A-Za-z0-9_\-]{20,}")
_RE_GOOGLE_KEY = re.compile(r"AIza[A-Za-z0-9_\-]{30,}")


def sanitize_error_message(message: str) -> str:
    """Scrub raw API keys and authentication tokens from error messages."""
    if not message:
        return ""
    sanitized = _RE_BEARER.sub(r"\1[REDACTED]", message)
    sanitized = _RE_URL_KEY.sub(r"\1[REDACTED]", sanitized)
    sanitized = _RE_QUOTED_KEY_VAL.sub(r"\1\2[REDACTED]\2", sanitized)
    sanitized = _RE_AUTH_HEADER.sub(r"\1[REDACTED]", sanitized)
    sanitized = _RE_OPENAI_KEY.sub("[REDACTED]", sanitized)
    return _RE_GOOGLE_KEY.sub("[REDACTED]", sanitized)


def parse_retry_after(header_value: str | None) -> float | None:
    """Parse a Retry-After header into float seconds, supporting seconds and RFC 9110 dates.

    Clamped to 0.0 if negative. Returns None if absent, non-finite, or unparseable.
    """
    if not header_value:
        return None
    val_str = header_value.strip()
    if not val_str:
        return None

    try:
        val = float(val_str)
        if not math.isfinite(val):
            return None
        return max(0.0, val)
    except ValueError:
        pass

    try:
        dt = parsedate_to_datetime(val_str)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        diff = (dt - datetime.now(UTC)).total_seconds()
        return max(0.0, diff)
    except Exception:
        return None


@dataclass(frozen=True, slots=True)
class ValidationIssue:
    """Structured validation error or warning tied to a configuration path."""

    location: str
    message: str
    error_type: str = "validation_error"


class PromptGuardError(Exception):
    """Base exception for all PromptGuard framework errors."""


class ConfigurationError(PromptGuardError):
    """Raised when suite loading or configuration validation fails (exit code 2)."""


class StorageError(PromptGuardError):
    """Raised when SQLite database connection, migration, or query fails."""


class SuiteLoadError(ConfigurationError):
    """Raised when a test suite file cannot be read or parsed as valid YAML."""


class SuiteValidationError(ConfigurationError):
    """Raised when a test suite fails schema or semantic validation."""

    def __init__(self, message: str, issues: list[ValidationIssue] | None = None) -> None:
        super().__init__(message)
        self.issues: list[ValidationIssue] = issues or []


class ProviderError(PromptGuardError):
    """Base exception for provider or execution infrastructure errors (exit code 3)."""

    is_retryable: bool = False

    def __init__(
        self,
        message: str,
        *,
        provider: ProviderName | Literal["openai", "anthropic", "gemini"] | None = None,
        status_code: int | None = None,
        request_id: str | None = None,
    ) -> None:
        clean_msg = sanitize_error_message(message)
        super().__init__(clean_msg)
        self.message = clean_msg
        self.provider = provider
        self.status_code = status_code
        self.request_id = request_id


class ExecutionNotAvailableError(ProviderError):
    """Raised in Phase 1 when execution is requested before Phase 3 is implemented."""


class ProviderTransientError(ProviderError):
    """Transient provider error eligible for retry."""

    is_retryable: bool = True

    def __init__(
        self,
        message: str,
        *,
        retry_after: float | None = None,
        provider: ProviderName | Literal["openai", "anthropic", "gemini"] | None = None,
        status_code: int | None = None,
        request_id: str | None = None,
    ) -> None:
        super().__init__(
            message,
            provider=provider,
            status_code=status_code,
            request_id=request_id,
        )
        self.retry_after = retry_after


class ProviderRateLimitError(ProviderTransientError):
    """Raised on HTTP 429 or provider rate limit quota exhaustion."""


class ProviderServerError(ProviderTransientError):
    """Raised on HTTP 5xx or provider service unavailable / overloaded errors."""


class ProviderTimeoutError(ProviderTransientError):
    """Raised on client or server side request timeout."""


class ProviderConnectionError(ProviderTransientError):
    """Raised on network connection drop, DNS failure, or connection reset."""


class ProviderPermanentError(ProviderError):
    """Permanent provider error that will not succeed on retry."""

    is_retryable: bool = False


class ProviderAuthenticationError(ProviderPermanentError):
    """Raised on invalid API keys, missing credentials, or HTTP 401/403."""


class ProviderInvalidRequestError(ProviderPermanentError):
    """Raised on bad request format, HTTP 400/422, or invalid parameters."""


class ProviderModelNotFoundError(ProviderPermanentError):
    """Raised when the specified model does not exist or is inaccessible (HTTP 404)."""


class ProviderUnsupportedCapabilityError(ProviderPermanentError):
    """Raised when a test case requests an unsupported provider capability in strict mode."""


class ProviderResponseError(ProviderPermanentError):
    """Raised when a provider returns an empty or unparseable response body."""
