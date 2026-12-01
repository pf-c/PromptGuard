"""Deterministic JUnit XML report renderer for PromptGuard runs."""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET

from promptguard.storage.repository import REDACTED_FAILURE_REASON, RunRecord, TestResultRecord

_INVALID_XML_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def _sanitize_xml_text(value: str) -> str:
    return _INVALID_XML_CHARS.sub("", value)


def _format_failure_details(item: TestResultRecord, *, store_responses: bool) -> tuple[str, str]:
    if not item.attempts:
        return ("Assertion failed", "Assertion failed")

    last = item.attempts[-1]
    if not store_responses:
        return (REDACTED_FAILURE_REASON, REDACTED_FAILURE_REASON)

    message = last.failure_reason or "Assertion failed"
    lines: list[str] = [message]
    for ar in last.assertion_results:
        if not ar.passed:
            detail = f"[{ar.assertion_type}] {ar.failure_reason or 'failed'}"
            if ar.expected is not None:
                detail += f" expected={ar.expected}"
            if ar.actual is not None:
                detail += f" actual={ar.actual}"
            lines.append(detail)
    return (_sanitize_xml_text(message), _sanitize_xml_text("\n".join(lines)))


def render_junit_report(
    run: RunRecord,
    *,
    strict_flaky: bool = False,
) -> str:
    """Render a deterministic JUnit XML report for a RunRecord."""
    sorted_results = sorted(run.test_results, key=lambda r: (r.test_id, r.provider_id))

    failures = run.failed_count + (run.flaky_count if strict_flaky else 0)
    root = ET.Element("testsuites")
    testsuite = ET.SubElement(
        root,
        "testsuite",
        {
            "name": _sanitize_xml_text(run.suite_name),
            "tests": str(run.total_tests),
            "failures": str(failures),
            "errors": str(run.error_count),
            "skipped": str(run.skipped_count),
            "time": f"{run.duration_ms / 1000.0:.6f}",
            "timestamp": run.started_at.isoformat(),
        },
    )

    for item in sorted_results:
        testcase = ET.SubElement(
            testsuite,
            "testcase",
            {
                "classname": _sanitize_xml_text(f"{item.provider_id}:{item.model}"),
                "name": _sanitize_xml_text(item.test_id),
                "time": f"{item.duration_ms / 1000.0:.6f}",
            },
        )

        if item.status == "PASS":
            continue

        if item.status == "FLAKY":
            system_out = ET.SubElement(testcase, "system-out")
            system_out.text = _sanitize_xml_text(
                f"FLAKY: passed after {len(item.attempts)} attempt(s)"
            )
            if strict_flaky:
                failure = ET.SubElement(
                    testcase,
                    "failure",
                    {
                        "message": "Test was FLAKY (strict-flaky enabled)",
                        "type": "FlakyTestFailure",
                    },
                )
                failure.text = _sanitize_xml_text(
                    f"Test {item.test_id} on {item.provider_id} was FLAKY "
                    f"across {len(item.attempts)} attempt(s)"
                )
            continue

        if item.status == "FAIL":
            message, details = _format_failure_details(
                item,
                store_responses=run.store_responses,
            )
            failure = ET.SubElement(
                testcase,
                "failure",
                {
                    "message": message,
                    "type": "AssertionFailure",
                },
            )
            failure.text = details
            continue

        if item.status == "ERROR":
            last = item.attempts[-1] if item.attempts else None
            err_type = last.error_type if last and last.error_type else "ProviderError"
            err_msg = last.error_message if last and last.error_message else "Provider error"
            error = ET.SubElement(
                testcase,
                "error",
                {
                    "message": _sanitize_xml_text(err_msg),
                    "type": _sanitize_xml_text(err_type),
                },
            )
            error.text = _sanitize_xml_text(err_msg)
            continue

        if item.status == "SKIPPED":
            ET.SubElement(testcase, "skipped", {"message": "Test skipped"})

    ET.indent(root, space="  ")
    return ET.tostring(root, encoding="unicode", xml_declaration=True) + "\n"
