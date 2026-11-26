"""PromptGuard exception types."""

from dataclasses import dataclass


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


class SuiteLoadError(ConfigurationError):
    """Raised when a test suite file cannot be read or parsed as valid YAML."""


class SuiteValidationError(ConfigurationError):
    """Raised when a test suite fails schema or semantic validation."""

    def __init__(self, message: str, issues: list[ValidationIssue] | None = None) -> None:
        super().__init__(message)
        self.issues: list[ValidationIssue] = issues or []


class ProviderError(PromptGuardError):
    """Raised for provider or execution infrastructure errors (exit code 3)."""


class ExecutionNotAvailableError(ProviderError):
    """Raised in Phase 1 when execution is requested before Phase 3 is implemented."""
