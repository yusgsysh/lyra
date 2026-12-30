"""JUnit XML report compatible with GitHub Actions, GitLab CI and Jenkins."""

from __future__ import annotations

import json
import re
import xml.etree.ElementTree as ET

from lyra import __version__
from lyra.core.result import RunResult, TaskResult, TaskStatus
from lyra.reporting.base import (
    Reporter,
    iso_z,
    sanitize_task,
)
from lyra.utils.redaction import Redactor

_XML_INVALID_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def _xml_text(value: object) -> str:
    return _XML_INVALID_RE.sub("", str(value))


def _json_value(value: object) -> str:
    try:
        return json.dumps(value, ensure_ascii=False, default=str)
    except (TypeError, ValueError):  # pragma: no cover - defensive
        return str(value)


class JUnitReporter(Reporter):
    format_name = "junit"

    def _details(self, task: TaskResult, redactor: Redactor) -> tuple[str, str, str]:
        """Return ``(classification, type, message, details)`` pieces."""

        data = sanitize_task(task, redactor)
        errors = data["errors"]
        failed_assertions = [item for item in data["assertions"] if not item["passed"]]
        lines: list[str] = [
            f"Request: {task.method} {data['url']}",
            f"Status: {task.status.value}",
        ]
        if task.response_status is not None:
            lines.append(f"Response status: {task.response_status}")
        lines.append(f"Duration: {task.duration_ms:.1f} ms (end-to-end)")
        if data["request_duration_ms"] is not None:
            lines.append(
                f"Request duration: {data['request_duration_ms']:.1f} ms (including retries)"
            )
        if data["response_time_ms"] is not None:
            lines.append(
                f"Response time: {data['response_time_ms']:.1f} ms (final attempt)"
            )
        if data["skip_reason"]:
            lines.append(f"Reason: {data['skip_reason']}")
        if errors:
            lines.append("Errors:")
            for error in errors:
                header = f"[{error['category']}] {error['type']}: {error['message']}"
                if error.get("phase"):
                    header += f" (phase: {error['phase']})"
                lines.append("  - " + header)
                traceback = error.get("traceback")
                if traceback:
                    lines.extend("      " + line for line in traceback.splitlines())
        if failed_assertions:
            lines.append("Failed assertions:")
            for item in failed_assertions:
                line = f"  - {item['kind']} {item['target']}: {item['message']}"
                if item["expected"] is not None:
                    line += f" | expected={_json_value(item['expected'])}"
                if item["actual"] is not None:
                    line += f" | actual={_json_value(item['actual'])}"
                lines.append(line)
        details = "\n".join(lines)
        if errors:
            first = errors[0]
            return "error", str(first["type"]), str(first["message"]), details
        if failed_assertions:
            first_assertion = failed_assertions[0]
            return (
                "failure",
                "AssertionError",
                str(first_assertion["message"]),
                details,
            )
        return "failure", "Failure", "Task failed", details

    def render(self, result: RunResult, redactor: Redactor) -> str:
        tests = len(result.tasks)
        errors_count = 0
        failures_count = 0
        skipped_count = 0
        cases: list[tuple[TaskResult, dict, str, str, str, str]] = []

        for task in result.tasks:
            data = sanitize_task(task, redactor)
            if task.status in (TaskStatus.SKIPPED, TaskStatus.CANCELLED):
                skipped_count += 1
                details = _xml_text(data["skip_reason"] or task.status.value)
                cases.append((task, data, "skipped", "", details, ""))
            elif task.status is TaskStatus.FAILED:
                kind, err_type, message, details = self._details(task, redactor)
                if kind == "error":
                    errors_count += 1
                else:
                    failures_count += 1
                cases.append((task, data, kind, err_type, message, details))
            else:
                cases.append((task, data, "passed", "", "", ""))

        root = ET.Element(
            "testsuites",
            {
                "name": _xml_text(result.project_name),
                "tests": str(tests),
                "failures": str(failures_count),
                "errors": str(errors_count),
                "skipped": str(skipped_count),
                "time": f"{result.duration_ms / 1000.0:.3f}",
            },
        )
        suite = ET.SubElement(
            root,
            "testsuite",
            {
                "name": _xml_text(result.project_name),
                "tests": str(tests),
                "failures": str(failures_count),
                "errors": str(errors_count),
                "skipped": str(skipped_count),
                "time": f"{result.duration_ms / 1000.0:.3f}",
                "timestamp": iso_z(result.started_at) or "",
            },
        )
        properties = ET.SubElement(suite, "properties")
        for name, value in (
            ("lyra.version", __version__),
            ("environment", result.environment or ""),
            ("mode", result.mode or "full"),
            ("tags", ",".join(result.tags_filter)),
            ("exclude_tags", ",".join(result.exclude_tags_filter)),
            ("workers", str(result.workers)),
            ("timed_out", str(result.timed_out).lower()),
            ("fail_fast", str(result.fail_fast_triggered).lower()),
        ):
            ET.SubElement(
                properties,
                "property",
                {"name": name, "value": _xml_text(redactor.redact_text(value))},
            )

        for task, _unused, kind, err_type, message, details in cases:
            classname = redactor.redact_text(task.request_file or result.project_name)
            name = f"{task.task_id}: {task.name}"
            case = ET.SubElement(
                suite,
                "testcase",
                {
                    "classname": _xml_text(classname),
                    "name": _xml_text(redactor.redact_text(name)),
                    "time": f"{task.duration_ms / 1000.0:.6f}",
                },
            )
            if kind == "skipped":
                ET.SubElement(
                    case,
                    "skipped",
                    {"message": _xml_text(message)},
                )
            elif kind in ("failure", "error"):
                child = ET.SubElement(
                    case,
                    kind,
                    {
                        "type": _xml_text(err_type),
                        "message": _xml_text(message),
                    },
                )
                child.text = _xml_text(details)

        ET.indent(root, space="  ")
        xml_body = ET.tostring(root, encoding="unicode")
        return '<?xml version="1.0" encoding="utf-8"?>\n' + xml_body + "\n"
