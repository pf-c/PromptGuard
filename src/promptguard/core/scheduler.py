"""Deterministic expansion of test suites into scheduled work items."""

from __future__ import annotations

from dataclasses import dataclass

from promptguard.config import ProviderConfig, TestCaseConfig, TestSuiteConfig
from promptguard.core.models import ResolvedExecutionConfig, resolve_execution_config
from promptguard.exceptions import SuiteValidationError
from promptguard.providers.base import NormalizedRequest, build_normalized_request


@dataclass(frozen=True, slots=True)
class ScheduledWorkItem:
    """A single (test_case, provider) execution unit with resolved config and request."""

    index: int
    test_case: TestCaseConfig
    provider_config: ProviderConfig
    resolved: ResolvedExecutionConfig
    request: NormalizedRequest


def schedule_suite(
    suite: TestSuiteConfig,
    *,
    strict_capabilities: bool = False,
) -> list[ScheduledWorkItem]:
    """Expand (test_case, provider) pairs in deterministic order and build requests."""
    providers_by_id = {provider.id: provider for provider in suite.providers}
    default_providers = suite.defaults.providers if suite.defaults is not None else None

    items: list[ScheduledWorkItem] = []
    for test_case in suite.tests:
        target_provider_ids = (
            test_case.providers if test_case.providers is not None else default_providers
        )
        if target_provider_ids is None:
            raise SuiteValidationError(
                f"Test {test_case.id!r} has no target providers and defaults.providers is unset"
            )

        for provider_id in target_provider_ids:
            provider_config = providers_by_id.get(provider_id)
            if provider_config is None:
                raise SuiteValidationError(
                    f"Test {test_case.id!r} references unknown provider id {provider_id!r}"
                )

            resolved = resolve_execution_config(suite, test_case, provider_config)
            request = build_normalized_request(
                resolved,
                test_case.prompt,
                strict_capabilities=strict_capabilities,
            )
            items.append(
                ScheduledWorkItem(
                    index=len(items),
                    test_case=test_case,
                    provider_config=provider_config,
                    resolved=resolved,
                    request=request,
                )
            )

    return items


class TestScheduler:
    """Scheduler facade expanding test suites into ordered ScheduledWorkItems."""

    def schedule(
        self,
        suite: TestSuiteConfig,
        *,
        strict_capabilities: bool = False,
    ) -> list[ScheduledWorkItem]:
        """Expand (test_case, provider) pairs in deterministic order."""
        return schedule_suite(suite, strict_capabilities=strict_capabilities)
