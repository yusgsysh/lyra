"""Common reporting helpers: sanitization and the reporter interface."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from lyra import __version__
from lyra.core.assertions import AssertionResult
from lyra.core.result import ErrorInfo, RunResult, TaskResult
from lyra.utils.paths import write_text_atomic
from lyra.utils.redaction import MASK, Redactor

REPORT_SCHEMA_VERSION = "1"


def iso_z(value: datetime | None) -> str | None:
    if value is None:
        return None
    return value.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def json_safe(value: Any) -> Any:
    """Convert arbitrary assertion values into JSON/XML-friendly structures."""

    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, (bytes, bytearray)):
        return bytes(value).decode("utf-8", errors="replace")
    if isinstance(value, Mapping):
        return {str(key): json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [json_safe(item) for item in value]
    if isinstance(value, datetime):
        return iso_z(value)
    return str(value)


def sanitize_assertion(assertion: AssertionResult, redactor: Redactor) -> dict[str, Any]:
    sensitive_target = redactor.is_sensitive_key(assertion.target)
    expected = json_safe(assertion.expected)
    actual = json_safe(assertion.actual)
    if sensitive_target:
        expected = MASK if expected is not None else None
        actual = MASK if actual is not None else None
    else:
        expected = redactor.redact_value(expected)
        actual = redactor.redact_value(actual)
    return {
        "kind": assertion.kind,
        "target": redactor.redact_text(assertion.target),
        "passed": assertion.passed,
        "message": redactor.redact_text(assertion.message),
        "expected": expected,
        "actual": actual,
    }


def sanitize_error(error: ErrorInfo, redactor: Redactor) -> dict[str, Any]:
    data: dict[str, Any] = {
        "type": error.type,
        "category": error.category,
        "message": redactor.redact_text(error.message),
    }
    if error.phase:
        data["phase"] = error.phase
    if error.code:
        data["code"] = error.code
    if error.attempts is not None:
        data["attempts"] = error.attempts
    if error.traceback:
        data["traceback"] = redactor.redact_text(error.traceback)
    return data


def sanitize_task(task: TaskResult, redactor: Redactor) -> dict[str, Any]:
    return {
        "id": redactor.redact_text(task.task_id),
        "name": redactor.redact_text(task.name),
        "status": task.status.value,
        "passed": task.passed,
        "method": task.method,
        "url": redactor.redact_url(task.url),
        "tags": list(task.tags),
        "file": task.request_file,
        "started_at": iso_z(task.started_at),
        "duration_ms": round(task.duration_ms, 3),
        "request_duration_ms": (
            round(task.request_duration_ms, 3) if task.request_duration_ms is not None else None
        ),
        "response_time_ms": (
            round(task.response_time_ms, 3) if task.response_time_ms is not None else None
        ),
        "response_status": task.response_status,
        "attempts": task.attempts,
        "assertions": [sanitize_assertion(item, redactor) for item in task.assertions],
        "errors": [sanitize_error(item, redactor) for item in task.errors],
        "skip_reason": redactor.redact_text(task.skip_reason) if task.skip_reason else None,
    }


def build_report_dict(result: RunResult, redactor: Redactor) -> dict[str, Any]:
    """Complete structured run report with all sensitive data redacted."""

    summary = result.counts
    summary["success"] = result.success
    summary["duration_ms"] = round(result.duration_ms, 3)
    summary["timed_out"] = result.timed_out
    summary["fail_fast_triggered"] = result.fail_fast_triggered
    return {
        "schema_version": REPORT_SCHEMA_VERSION,
        "framework": {"name": "lyra", "version": __version__},
        "project": redactor.redact_text(result.project_name),
        "environment": result.environment,
        "mode": result.mode,
        "tags_filter": list(result.tags_filter),
        "exclude_tags_filter": list(result.exclude_tags_filter),
        "workers": result.workers,
        "started_at": iso_z(result.started_at),
        "duration_ms": round(result.duration_ms, 3),
        "status": "passed" if result.success else "failed",
        "timed_out": result.timed_out,
        "fail_fast_triggered": result.fail_fast_triggered,
        "summary": summary,
        "tasks": [sanitize_task(task, redactor) for task in result.tasks],
    }


def write_report_file(path: str | Path, content: str) -> Path:
    target = Path(path)
    write_text_atomic(target, content)
    return target


class Reporter(ABC):
    """Base class for file/terminal report renderers."""

    format_name: str = ""

    @abstractmethod
    def render(self, result: RunResult, redactor: Redactor) -> str:
        """Return the complete report as text."""


__all__ = [
    "REPORT_SCHEMA_VERSION",
    "Reporter",
    "build_report_dict",
    "iso_z",
    "json_safe",
    "sanitize_assertion",
    "sanitize_error",
    "sanitize_task",
    "write_report_file",
]
