"""CI platform integrations for GitHub Actions and GitLab CI."""

from promptguard.integrations.base import (
    CIEnvironment,
    CIMode,
    CIProvider,
    detect_ci_environment,
    escape_markdown_cell,
    format_markdown_summary,
)
from promptguard.integrations.github import (
    emit_github_integration,
    escape_workflow_message,
    escape_workflow_property,
)
from promptguard.integrations.gitlab import emit_gitlab_integration

__all__ = [
    "CIEnvironment",
    "CIMode",
    "CIProvider",
    "detect_ci_environment",
    "emit_github_integration",
    "emit_gitlab_integration",
    "escape_markdown_cell",
    "escape_workflow_message",
    "escape_workflow_property",
    "format_markdown_summary",
]
