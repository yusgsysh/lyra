from __future__ import annotations

import io
import json
import logging

from lyra.core.result import TaskStatus
from lyra.engine.executor import build_run_setup
from lyra.engine.scheduler import Scheduler
from lyra.reporting.base import build_report_dict
from lyra.reporting.html import HtmlReporter
from lyra.reporting.json import JsonReporter
from lyra.reporting.junit import JUnitReporter
from lyra.reporting.terminal import TerminalReporter
from lyra.scripting.loader import ScriptLoader
from lyra.utils.redaction import Redactor


def test_no_assertions_fails_by_default_and_can_be_allowed(http_project, run_project, make_request) -> None:
    requests = [
        make_request("no_assert_200", url="{{base_url}}/echo"),
        make_request("no_assert_500", url="{{base_url}}/status/500"),
        make_request(
            "explicit_allow",
            url="{{base_url}}/echo",
            allow_no_assertions=True,
        ),
        make_request(
            "test_hook_only",
            url="{{base_url}}/echo",
            scripts={"test": "scripts/t.py"},
        ),
    ]
    root = http_project(
        requests,
        extra_files={
            "scripts/__init__.py": "",
            "scripts/t.py": "def test(ctx):\n    assert ctx.response.status == 200\n",
        },
    )
    result, _redactor, _setup = run_project(root)
    mapped = {task.task_id: task for task in result.tasks}

    for task_id in ("no_assert_200", "no_assert_500"):
        task = mapped[task_id]
        assert task.status is TaskStatus.FAILED
        assert task.assertions == []
        assert len(task.errors) == 1
        error = task.errors[0]
        assert (error.type, error.category, error.phase) == (
            "NoAssertionsError",
            "assertion",
            "assertions",
        )
        assert "allow_no_assertions" in error.message
    assert mapped["no_assert_500"].response_status == 500
    assert mapped["explicit_allow"].status is TaskStatus.PASSED
    assert mapped["test_hook_only"].status is TaskStatus.PASSED
    assert [a.kind for a in mapped["test_hook_only"].assertions] == ["test"]


def test_validate_requires_scripts_and_hooks_unless_optional(http_project, make_request) -> None:
    from typer.testing import CliRunner

    from lyra.cli import app

    runner = CliRunner()

    def invoke(*args: object):
        return runner.invoke(app, [str(arg) for arg in args])

    request = make_request(
        "scripted",
        scripts={"pre_request": "scripts/missing.py", "test": "scripts/empty.py"},
        assertions=[{"status": 200}],
    )
    root = http_project(
        [request],
        extra_files={"scripts/__init__.py": "", "scripts/empty.py": "VALUE = 1\n"},
    )
    missing_script = invoke("validate", root)
    assert missing_script.exit_code == 1
    assert "scripts/missing.py" in missing_script.output

    request["scripts"] = {
        "pre_request": {"path": "scripts/missing.py", "optional": True},
        "post_response": {"file": "scripts/empty.py", "optional": True},
        "test": "scripts/empty.py",
    }
    import yaml

    def write_request() -> None:
        doc = {"version": "1", "name": request["id"], **request}
        (root / "requests" / "scripted.yaml").write_text(
            yaml.safe_dump(doc, sort_keys=False), encoding="utf-8"
        )

    write_request()
    missing_hook = invoke("validate", root)
    assert missing_hook.exit_code == 1
    assert "test" in missing_hook.output and "empty.py" in missing_hook.output

    request["scripts"] = {
        "pre_request": {"path": "scripts/missing.py", "optional": True},
        "post_response": {"path": "scripts/empty.py", "optional": True},
        "test": {"path": "scripts/missing_too.py", "optional": True},
    }
    write_request()
    optional_only = invoke("validate", root)
    assert optional_only.exit_code == 0, optional_only.output


def test_optional_existing_hook_still_runs(http_project, run_project, make_request) -> None:
    request = make_request(
        "optional_present",
        url="{{base_url}}/echo",
        scripts={"pre_request": {"path": "scripts/hook.py", "optional": True}},
        assertions=[{"status": 200}, {"json": {"path": "headers['x-opt']", "equals": "ran"}}],
    )
    root = http_project(
        [request],
        extra_files={
            "scripts/__init__.py": "",
            "scripts/hook.py": 'def pre_request(ctx):\n    ctx.request.set_header("X-Opt", "ran")\n',
        },
    )
    result, _r, _s = run_project(root)
    assert result.success, [(t.errors, t.failed_assertions) for t in result.tasks]


def test_concurrent_script_module_globals_and_ctx_data_are_isolated(
    http_project, run_project, make_request
) -> None:
    script = '''
STATE = {"hits": 0}


def pre_request(ctx):
    STATE["hits"] += 1
    assert STATE["hits"] == 1, f"module global shared: {STATE['hits']}"
    ctx.data["marker"] = ctx.request.params.get("id")
    ctx.data["pre_hits"] = STATE["hits"]


def post_response(ctx):
    assert ctx.data["marker"] == ctx.request.params.get("id")
    assert ctx.data["pre_hits"] == 1
    STATE["hits"] += 1


def test(ctx):
    assert STATE["hits"] == 2, f"module state leaked across tasks: {STATE['hits']}"
    assert ctx.data["marker"] == ctx.request.params.get("id")
    assert ctx.data["pre_hits"] == 1
'''
    count = 20
    requests = [
        make_request(
            f"worker_{index}",
            url="{{base_url}}/delay/25",
            request_extra={"params": {"id": str(index)}},
            scripts={
                "pre_request": "scripts/state.py",
                "post_response": "scripts/state.py",
                "test": "scripts/state.py",
            },
            assertions=[{"status": 200}],
        )
        for index in range(count)
    ]
    root = http_project(
        requests,
        extra_files={"scripts/__init__.py": "", "scripts/state.py": script},
    )
    result, _r, _s = run_project(root, workers=8)
    assert result.success, [
        (task.task_id, task.errors, task.failed_assertions)
        for task in result.tasks
        if not task.passed
    ]
    assert result.counts["passed"] == count


def test_http_retry_rebuilds_file_request_and_reports_timings(
    http_project, run_project, make_request
) -> None:
    requests = [
        make_request(
            "file_retry",
            method="POST",
            url="{{base_url}}/flaky?key=file-retry&fail=1",
            request_extra={
                "body": {"file": "uploads/blob.bin", "content_type": "application/octet-stream"},
                "retry": {
                    "attempts": 2,
                    "delay": 0.1,
                    "retry_non_idempotent": True,
                    "retry_statuses": [503],
                },
                "timeout": 5,
            },
            assertions=[
                {"status": 200},
                {"json": {"path": "attempt", "equals": 2}},
                {"json": {"path": "body_len", "equals": 16}},
            ],
        )
    ]
    root = http_project(
        requests,
        extra_files={"uploads/blob.bin": "0123456789abcdef"},
    )
    result, redactor, _setup = run_project(root)
    task = result.tasks[0]
    assert task.status is TaskStatus.PASSED, (task.errors, task.failed_assertions)
    assert task.attempts == 2
    assert task.request_duration_ms is not None and task.request_duration_ms >= 90
    assert task.response_time_ms is not None
    assert task.response_time_ms < task.request_duration_ms
    assert task.duration_ms >= task.request_duration_ms

    data = build_report_dict(result, redactor)
    reported = data["tasks"][0]
    assert reported["duration_ms"] is not None
    assert reported["request_duration_ms"] is not None
    assert reported["response_time_ms"] is not None
    assert reported["response_time_ms"] < reported["request_duration_ms"]


def test_file_upload_size_limit_and_streaming(http_project, run_project, make_request) -> None:
    requests = [
        make_request(
            "too_big",
            method="POST",
            url="{{base_url}}/upload",
            request_extra={"body": {"file": "uploads/big.bin"}},
            assertions=[{"status": 200}],
        ),
        make_request(
            "override_big",
            method="POST",
            url="{{base_url}}/upload",
            request_extra={
                "body": {"file": "uploads/big.bin"},
                "max_upload_bytes": 128,
            },
            assertions=[
                {"status": 200},
                {"json": {"path": "length", "equals": 64}},
                {"json": {"path": "body", "contains": "abcdefghij"}},
            ],
        ),
        make_request(
            "multipart_too_big",
            method="POST",
            url="{{base_url}}/upload",
            request_extra={
                "body": {"multipart": {"attachment": {"file": "uploads/big.bin"}}},
                "max_upload_bytes": 8,
            },
            assertions=[{"status": 200}],
        ),
    ]
    root = http_project(
        requests,
        extra_files={"uploads/big.bin": "abcdefghij" * 6 + "1234"},
        settings={"max_upload_bytes": 16},
    )
    result, _r, _s = run_project(root)
    mapped = {task.task_id: task for task in result.tasks}
    for task_id in ("too_big", "multipart_too_big"):
        task = mapped[task_id]
        assert task.status is TaskStatus.FAILED
        assert task.attempts == 0
        assert task.errors and task.errors[0].category == "http"
        assert "max_upload_bytes" in task.errors[0].message
    overridden = mapped["override_big"]
    assert overridden.status is TaskStatus.PASSED, (overridden.errors, overridden.failed_assertions)


def test_trust_env_is_explicit(http_project, run_project, make_request, api_server, monkeypatch) -> None:
    monkeypatch.setenv("HTTP_PROXY", api_server.base_url)
    monkeypatch.setenv("http_proxy", api_server.base_url)
    monkeypatch.delenv("NO_PROXY", raising=False)
    monkeypatch.delenv("no_proxy", raising=False)
    requests = [
        make_request(
            "ambient_proxy_ignored",
            url="http://upstream.invalid/echo",
            request_extra={"timeout": 2},
            assertions=[{"status": 200}],
        ),
        make_request(
            "explicit_trust_env",
            url="http://upstream.invalid/echo",
            request_extra={"trust_env": True, "timeout": 5},
            assertions=[
                {"status": 200},
                {"json": {"path": "path", "equals": "/echo"}},
            ],
        ),
    ]
    root = http_project(requests)
    result, _r, _s = run_project(root)
    mapped = {task.task_id: task for task in result.tasks}
    assert mapped["ambient_proxy_ignored"].status is TaskStatus.FAILED
    assert mapped["ambient_proxy_ignored"].errors
    assert mapped["ambient_proxy_ignored"].errors[0].category in ("http", "timeout")
    assert mapped["explicit_trust_env"].status is TaskStatus.PASSED, (
        mapped["explicit_trust_env"].errors,
        mapped["explicit_trust_env"].failed_assertions,
    )

    # Project-level trust_env also opts in for requests without an override.
    root2 = http_project(
        [
            make_request(
                "project_trust_env",
                url="http://upstream.invalid/echo",
                request_extra={"timeout": 5},
                assertions=[
                    {"status": 200},
                    {"json": {"path": "path", "equals": "/echo"}},
                ],
            )
        ],
        settings={"trust_env": True},
    )
    result2, _r2, _s2 = run_project(root2)
    assert result2.tasks[0].status is TaskStatus.PASSED, (
        result2.tasks[0].errors,
        result2.tasks[0].failed_assertions,
    )


def test_declared_sensitive_fields_and_script_registration_redact_leaks(
    http_project, run_project, make_request
) -> None:
    declared_secret = "declared-secret-value-123"
    marked_secret = "script-unknown-secret-456"
    script = f'''
def pre_request(ctx):
    value = ctx.vars.get("project_blob")
    ctx.logger.info("declared=%s", value)
    ctx.mark_sensitive("{marked_secret}")
    ctx.logger.warning("unknown=%s", "{marked_secret}")


def post_response(ctx):
    raise RuntimeError(
        "boom " + ctx.vars.get("project_blob") + " " + "{marked_secret}"
    )
'''
    request = make_request(
        "sensitive",
        url="{{base_url}}/echo",
        variables={"project_blob": declared_secret},
        scripts={
            "pre_request": "scripts/sensitive.py",
            "post_response": "scripts/sensitive.py",
        },
        assertions=[{"status": 200}],
    )
    root = http_project(
        [request],
        extra_files={"scripts/__init__.py": "", "scripts/sensitive.py": script},
        project_extra={"sensitive_fields": ["project_blob"]},
    )

    from lyra.core.project import load_project

    loaded = load_project(root)
    redactor = Redactor()
    stream = io.StringIO()
    logger = logging.getLogger("lyra.test.hardening.sensitive")
    logger.handlers.clear()
    logger.propagate = False
    logger.setLevel(logging.DEBUG)
    handler = logging.StreamHandler(stream)
    handler.setFormatter(logging.Formatter("%(message)s"))
    logger.addHandler(handler)
    try:
        with ScriptLoader(loaded.root) as loader:
            setup = build_run_setup(
                loaded,
                redactor=redactor,
                logger=logger,
                loader=loader,
            )
            result = Scheduler(setup, max_workers=2).run(loaded.tasks)
    finally:
        logger.removeHandler(handler)

    task = result.tasks[0]
    assert task.status is TaskStatus.FAILED
    assert task.errors and task.errors[0].category == "script"
    log_text = stream.getvalue()
    assert declared_secret not in log_text and marked_secret not in log_text
    assert declared_secret not in task.errors[0].message
    assert marked_secret not in task.errors[0].message
    assert "***" in task.errors[0].message
    if task.errors[0].traceback:
        assert declared_secret not in task.errors[0].traceback
        assert marked_secret not in task.errors[0].traceback

    report_texts = [
        JsonReporter().render(result, redactor),
        JUnitReporter().render(result, redactor),
        HtmlReporter().render(result, redactor),
        TerminalReporter().render(result, redactor),
    ]
    for text in report_texts:
        assert declared_secret not in text
        assert marked_secret not in text
    assert json.loads(report_texts[0])["tasks"][0]["status"] == "FAILED"
