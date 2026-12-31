from __future__ import annotations

import json
import xml.etree.ElementTree as ET
from datetime import UTC, datetime

from lyra.core.assertions import AssertionResult
from lyra.core.result import ErrorCategory, ErrorInfo, RunResult, TaskResult, TaskStatus
from lyra.reporting.base import build_report_dict, write_report_file
from lyra.reporting.html import HtmlReporter
from lyra.reporting.json import JsonReporter
from lyra.reporting.junit import JUnitReporter
from lyra.reporting.terminal import TerminalReporter
from lyra.utils.redaction import Redactor
from rich.console import Console


def sample_run() -> tuple[RunResult, Redactor]:
    started = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)
    redactor = Redactor()
    for secret in ("bearer-secret-xyz", "hunter2-password", "query-secret-789", "cookie-secret-abc", "vault-secret"):
        redactor.add_sensitive(secret)
    tasks = [
        TaskResult(
            task_id="login",
            name="Login",
            status=TaskStatus.PASSED,
            method="POST",
            url="https://user:hunter2-password@api.test/login?api_key=query-secret-789",
            tags=["smoke"],
            request_file="requests/login.yaml",
            started_at=started,
            duration_ms=12.5,
            request_duration_ms=10.0,
            response_status=200,
            attempts=1,
            assertions=[
                AssertionResult("test", "test(ctx)", True, "Python test hook passed"),
                AssertionResult("json", "data.token", True, "JSON path 'data.token' equals expected value", "bearer-secret-xyz", "bearer-secret-xyz"),
                AssertionResult("json", "data.other", True, "ok", "plain", "visible"),
            ],
        ),
        TaskResult(
            task_id="status_fail",
            name="Status fails <&> \x01",
            status=TaskStatus.FAILED,
            method="GET",
            url="https://api.test/secret?token=query-secret-789",
            request_file="requests/status.yaml",
            started_at=started,
            duration_ms=20.0,
            response_status=500,
            attempts=1,
            assertions=[
                AssertionResult("status", "status", False, "status expected 200, got 500", 200, 500),
                AssertionResult("header", "Set-Cookie", False, "Header 'Set-Cookie' does not contain expected value", "cookie-secret-abc", "cookie-secret-abc"),
            ],
        ),
        TaskResult(
            task_id="script_error",
            name="Script error",
            status=TaskStatus.FAILED,
            method="GET",
            url="https://api.test/error",
            started_at=started,
            duration_ms=5.0,
            errors=[
                ErrorInfo(
                    type="RuntimeError",
                    category=ErrorCategory.SCRIPT.value,
                    message="boom with bearer-secret-xyz in message",
                    phase="pre_request",
                    traceback="File x.py line 1\nRuntimeError: vault-secret leaked",
                )
            ],
        ),
        TaskResult(
            task_id="skipped",
            name="Skipped request",
            status=TaskStatus.SKIPPED,
            method="GET",
            url="https://api.test/skip",
            skip_reason="Skipped because dependency 'status_fail' FAILED (token=query-secret-789)",
        ),
        TaskResult(
            task_id="cancelled",
            name="Cancelled request",
            status=TaskStatus.CANCELLED,
            method="GET",
            url="https://api.test/cancel",
            skip_reason="Run timeout exceeded",
        ),
    ]
    result = RunResult(
        project_name="Reporting <Demo>",
        environment="test",
        mode="smoke",
        tags_filter=["smoke"],
        workers=4,
        started_at=started,
        duration_ms=123.456,
        tasks=tasks,
        timed_out=False,
        fail_fast_triggered=False,
    )
    return result, redactor


def test_json_report_redacts_and_is_complete() -> None:
    result, redactor = sample_run()
    text = JsonReporter().render(result, redactor)
    data = json.loads(text)
    assert data["schema_version"] == "1"
    assert data["framework"]["name"] == "lyra"
    assert data["project"] == "Reporting <Demo>"
    assert data["status"] == "failed"
    assert data["summary"] == {
        "total": 5,
        "passed": 1,
        "failed": 2,
        "skipped": 1,
        "cancelled": 1,
        "success": False,
        "duration_ms": 123.456,
        "timed_out": False,
        "fail_fast_triggered": False,
    }
    tasks = {task["id"]: task for task in data["tasks"]}
    login = tasks["login"]
    assert login["url"] == "https://user:***@api.test/login?api_key=***"
    token_assertion = login["assertions"][1]
    assert token_assertion["expected"] == "***" and token_assertion["actual"] == "***"
    assert login["assertions"][2]["actual"] == "visible"
    status = tasks["status_fail"]
    assert status["assertions"][0]["actual"] == 500
    assert status["assertions"][1]["expected"] == "***" and status["assertions"][1]["actual"] == "***"
    assert status["url"] == "https://api.test/secret?token=***"
    script = tasks["script_error"]
    assert script["errors"][0]["phase"] == "pre_request"
    assert "bearer-secret-xyz" not in text
    assert tasks["skipped"]["status"] == "SKIPPED"
    assert tasks["cancelled"]["status"] == "CANCELLED"
    assert "runtime" not in login and "cookies" not in login and "outputs" not in login
    for secret in ("bearer-secret-xyz", "hunter2-password", "query-secret-789", "cookie-secret-abc", "vault-secret"):
        assert secret not in text


def test_html_report_is_outlook_friendly_redacted_and_escaped() -> None:
    result, redactor = sample_run()
    text = HtmlReporter().render(result, redactor)
    ET.fromstring(text)  # well-formed XHTML, as email clients expect
    assert text.startswith(
        '<!DOCTYPE html PUBLIC "-//W3C//DTD XHTML 1.0 Transitional//EN"'
    )
    assert 'http-equiv="Content-Type" content="text/html; charset=UTF-8"' in text
    assert 'role="presentation"' in text
    assert 'cellpadding="0" cellspacing="0" border="0"' in text
    assert 'width="720"' in text
    assert "display:flex" not in text and "display:grid" not in text
    assert "background-image" not in text and "position:absolute" not in text
    assert "<script" not in text.lower() and "<link" not in text.lower()
    assert "Reporting &lt;Demo&gt;" in text
    assert "Status fails &lt;&amp;&gt;" in text
    assert "PASSED" in text and "FAILED" in text
    assert "status expected 200, got 500" in text
    assert "pre_request" in text and "RuntimeError" in text
    assert "Skipped because dependency" in text and "Run timeout exceeded" in text
    assert "https://user:***@api.test/login?api_key=***" in text
    assert "\x01" not in text
    for secret in (
        "bearer-secret-xyz",
        "hunter2-password",
        "query-secret-789",
        "cookie-secret-abc",
        "vault-secret",
    ):
        assert secret not in text


def test_junit_report_structure_counts_and_redaction() -> None:
    result, redactor = sample_run()
    text = JUnitReporter().render(result, redactor)
    root = ET.fromstring(text)
    assert root.tag == "testsuites"
    assert (root.attrib["tests"], root.attrib["failures"], root.attrib["errors"], root.attrib["skipped"]) == ("5", "1", "1", "2")
    suite = root.find("testsuite")
    assert suite is not None
    assert suite.attrib["timestamp"] == "2026-01-02T03:04:05Z"
    props = {p.attrib["name"]: p.attrib["value"] for p in suite.findall("./properties/property")}
    assert props["environment"] == "test"
    assert props["mode"] == "smoke"
    assert props["workers"] == "4"
    cases = {case.attrib["name"].split(":", 1)[0]: case for case in suite.findall("testcase")}
    assert set(cases) == {"login", "status_fail", "script_error", "skipped", "cancelled"}
    assert cases["login"].find("failure") is None and cases["login"].find("error") is None
    failure = cases["status_fail"].find("failure")
    assert failure is not None and failure.attrib["type"] == "AssertionError"
    assert "expected=200" in (failure.text or "") and "actual=500" in (failure.text or "")
    assert "***" in (failure.text or "")
    error = cases["script_error"].find("error")
    assert error is not None and error.attrib["type"] == "RuntimeError"
    assert "pre_request" in (error.text or "")
    assert cases["skipped"].find("skipped") is not None
    assert cases["cancelled"].find("skipped") is not None
    for secret in ("bearer-secret-xyz", "hunter2-password", "query-secret-789", "cookie-secret-abc", "vault-secret"):
        assert secret not in text
    assert "\x01" not in text  # invalid XML control character removed
    # The document must remain well-formed for CI parsers.
    assert text.startswith('<?xml version="1.0" encoding="utf-8"?>')


def test_junit_task_with_error_and_failed_assertion_counts_once() -> None:
    result, redactor = sample_run()
    task = result.tasks[0]
    task.status = TaskStatus.FAILED
    task.errors.append(ErrorInfo("RuntimeError", "script", "post failed"))
    task.assertions.append(AssertionResult("status", "status", False, "bad status", 200, 500))
    text = JUnitReporter().render(result, redactor)
    root = ET.fromstring(text)
    assert root.attrib["tests"] == "5"
    assert root.attrib["errors"] == "2"  # original script_error + this task
    assert root.attrib["failures"] == "1"  # status_fail task still contributes its assertion failure
    assert root.attrib["skipped"] == "2"
    case = next(c for c in root.iter("testcase") if c.attrib["name"].startswith("login"))
    assert case.find("error") is not None
    assert "bad status" in (case.find("error").text or "")


def test_terminal_report_and_redaction() -> None:
    result, redactor = sample_run()
    console = Console(record=True, width=140, force_terminal=False, color_system=None)
    reporter = TerminalReporter(console)
    reporter.report(result, redactor)
    text = console.export_text()
    for needle in ("Reporting <Demo>", "Total", "Passed", "Failed", "Skipped", "Cancelled", "login", "status_fail", "PASSED", "FAILED"):
        assert needle in text, needle
    assert "status expected 200, got 500" in text
    for secret in ("bearer-secret-xyz", "hunter2-password", "query-secret-789", "cookie-secret-abc", "vault-secret"):
        assert secret not in text
    # render() returns text without printing to stdout
    rendered = reporter.render(result, redactor)
    assert "Reporting <Demo>" in rendered
    assert "status_fail" in rendered


def test_terminal_failure_panel_redacts_task_id_and_name() -> None:
    secret = "panel-secret-value-9f2c"
    redactor = Redactor()
    redactor.add_sensitive(secret)
    task = TaskResult(
        task_id=f"task_{secret}",
        name=f"Name {secret}",
        status=TaskStatus.FAILED,
        method="GET",
        url="https://api.test/error",
        errors=[ErrorInfo(type="RuntimeError", category="script", message=f"boom {secret}")],
    )
    result = RunResult(
        project_name="p",
        environment=None,
        mode=None,
        tags_filter=[],
        workers=1,
        started_at=datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC),
        duration_ms=1.0,
        tasks=[task],
    )
    text = TerminalReporter().render(result, redactor)
    assert secret not in text


def test_report_dict_and_write_file(tmp_path) -> None:
    result, redactor = sample_run()
    data = build_report_dict(result, redactor)
    assert data["tasks"][0]["id"] == "login"
    target = write_report_file(tmp_path / "nested" / "report.json", JsonReporter().render(result, redactor))
    assert target.is_file()
    assert json.loads(target.read_text())["tasks"][1]["id"] == "status_fail"
    html_target = write_report_file(
        tmp_path / "nested" / "report.html", HtmlReporter().render(result, redactor)
    )
    assert html_target.is_file()
    assert "lyra test report" in html_target.read_text()
