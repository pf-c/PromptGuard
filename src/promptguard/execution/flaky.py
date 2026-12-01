"""Flaky assertion retry policy and status classification."""

from __future__ import annotations

from collections.abc import Sequence

from promptguard.config import FlakyConfig
from promptguard.core.models import AttemptRecord, ExecutionStatus


class FlakyPolicy:
    """Evaluates early stopping and final ExecutionStatus across flaky attempts."""

    def __init__(self, config: FlakyConfig) -> None:
        self.config = config

    @property
    def max_attempts(self) -> int:
        """Maximum number of flaky attempts allowed by this policy."""
        return self.config.max_attempts if self.config.enabled else 1

    def should_stop_early(self, attempts: Sequence[AttemptRecord]) -> bool:
        """Return True if no further flaky attempts should be executed."""
        if not attempts:
            return False

        if any(attempt.status == "ERROR" for attempt in attempts):
            return True

        if not self.config.enabled:
            return True

        pass_count = sum(1 for attempt in attempts if attempt.status == "PASS")
        if len(attempts) == 1 and pass_count == 1:
            return True

        if pass_count >= self.config.pass_threshold:
            return True

        remaining = self.config.max_attempts - len(attempts)
        return pass_count + remaining < self.config.pass_threshold

    def classify(self, attempts: Sequence[AttemptRecord]) -> ExecutionStatus:
        """Classify completed attempt records into a final ExecutionStatus."""
        if not attempts:
            raise ValueError("Cannot classify execution status with zero attempts")

        if any(attempt.status == "ERROR" for attempt in attempts):
            return "ERROR"

        if not self.config.enabled:
            return "PASS" if attempts[0].status == "PASS" else "FAIL"

        pass_count = sum(1 for attempt in attempts if attempt.status == "PASS")
        if len(attempts) == 1 and pass_count == 1:
            return "PASS"

        if pass_count >= self.config.pass_threshold:
            return "FLAKY"

        return "FAIL"
