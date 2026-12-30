from __future__ import annotations

from pathlib import Path


from lyra.core.result import TaskStatus


def build_project(project_factory, base_url: str, requests: list[dict], *, settings: dict | None = None, env_extra: dict | None = None, entries: list[dict] | None = None):
    files: dict[str, object] = {}
    entries = entries or [{"id": r["id"], "file": f"requests/{r['id']}.yaml"} for r in requests]
    files["project.yaml"] = {
        "version": "1",
        "name": "HTTP Tests",
        "settings": settings or {},
        "environments": {"default": "test"},
        "collections": [{"name": "Main", "file": "collections/main.yaml"}],
    }
    env_vars = {"base_url": base_url, **(env_extra or {})}
    files["environments/test.yaml"] = {"version": "1", "name": "test", "variables": env_vars}
    files["collections/main.yaml"] = {"version": "1", "name": "Main", "requests": entries}
    for request in requests:
        data = {**request}
        data.setdefault("version", "1")
        data.setdefault("name", data["id"])
        files[f"requests/{data['id']}.yaml"] = data
    return project_factory(files)


def http_request(request_id: str, *, method: str = "GET", url: str = "{{base_url}}/echo", **extra):
    request_spec: dict = {"method": method, "url": url, **extra.pop("request_extra", {})}
    doc = {"id": request_id, "request": request_spec, **extra}
    return doc


def by_id(result) -> dict:
    return {task.task_id: task for task in result.tasks}


def test_http_methods_json_query_headers(project_factory, api_server, run_project) -> None:
    base = api_server.base_url
    docs = [
        http_request(
            "get_echo",
            method="GET",
            url="{{base_url}}/echo",
            request_extra={"params": {"q": "1", "tag": ["a", "b"]}, "headers": {"X-Test": "yes"}},
            assertions=[
                {"status": 200},
                {"json": {"path": "method", "equals": "GET"}},
                {"json": {"path": "args.q", "equals": "1"}},
                {"json": {"path": "args.tag", "equals": ["a", "b"]}},
                {"json": {"path": "headers['x-test']", "equals": "yes"}},
                {"header": {"name": "Content-Type", "contains": "application/json"}},
            ],
        ),
        http_request(
            "post_json",
            method="POST",
            request_extra={"body": {"a": 1, "nested": {"b": [True, None]}, "name": "中文"}},
            assertions=[
                {"status": 200},
                {"json": {"path": "method", "equals": "POST"}},
                {"json": {"path": "json.a", "equals": 1}},
                {"json": {"path": "json.nested.b[0]", "equals": True}},
                {"json": {"path": "json.nested.b[1]", "equals": None}},
                {"json": {"path": "json.name", "equals": "中文"}},
                {"json": {"path": "headers['content-type']", "contains": "application/json"}},
            ],
        ),
        http_request(
            "put_form",
            method="PUT",
            request_extra={"body": {"form": {"field": "value", "multi": ["a", "b"]}}},
            assertions=[
                {"status": 200},
                {"json": {"path": "method", "equals": "PUT"}},
                {"json": {"path": "form.field", "equals": "value"}},
                {"json": {"path": "form.multi", "equals": ["a", "b"]}},
                {"json": {"path": "headers['content-type']", "contains": "application/x-www-form-urlencoded"}},
            ],
        ),
        http_request(
            "patch_raw",
            method="PATCH",
            request_extra={"body": {"raw": "raw payload {{token}}", "content_type": "text/plain"}, "headers": {"X-Raw": "1"}},
            variables={"token": "abc"},
            assertions=[
                {"status": 200},
                {"json": {"path": "method", "equals": "PATCH"}},
                {"json": {"path": "data", "equals": "raw payload abc"}},
                {"json": {"path": "headers['content-type']", "contains": "text/plain"}},
            ],
        ),
        http_request(
            "delete_echo",
            method="DELETE",
            request_extra={"params": {"x": 1}},
            assertions=[{"status": 200}, {"json": {"path": "method", "equals": "DELETE"}}, {"json": {"path": "args.x", "equals": "1"}}],
        ),
        http_request(
            "head_json", method="HEAD", url="{{base_url}}/json", assertions=[{"status": 200}]
        ),
        http_request(
            "options_echo", method="OPTIONS", assertions=[{"status": 200}, {"json": {"path": "method", "equals": "OPTIONS"}}]
        ),
    ]
    root = build_project(project_factory, base, docs)
    result, _redactor, _setup = run_project(root, workers=4)
    failed = {t.task_id: (t.status.value, t.errors, t.failed_assertions) for t in result.tasks if not t.passed}
    assert not failed, failed
    assert result.counts == {"total": 7, "passed": 7, "failed": 0, "skipped": 0, "cancelled": 0}
    mapped = by_id(result)
    assert mapped["get_echo"].attempts == 1 and mapped["get_echo"].response_status == 200
    assert mapped["get_echo"].request_duration_ms is not None


def test_multipart_file_upload(project_factory, api_server, run_project, tmp_path: Path) -> None:
    base = api_server.base_url
    upload_file = tmp_path / "project" / "uploads" / "sample.txt"
    upload_file.parent.mkdir(parents=True, exist_ok=True)
    upload_file.write_text("file-body-content", encoding="utf-8")
    docs = [
        http_request(
            "upload",
            method="POST",
            url="{{base_url}}/upload",
            request_extra={
                "body": {
                    "multipart": {
                        "title": "hello",
                        "tags": ["x", "y"],
                        "attachment": {"file": "uploads/sample.txt", "filename": "renamed.txt", "content_type": "text/plain"},
                    }
                }
            },
            assertions=[
                {"status": 200},
                {"json": {"path": "content_type", "contains": "multipart/form-data"}},
                {"json": {"path": "body", "contains": "file-body-content"}},
                {"json": {"path": "body", "contains": "filename=\"renamed.txt\""}},
                {"json": {"path": "body", "contains": "name=\"title\""}},
                {"json": {"path": "body", "contains": "hello"}},
            ],
        )
    ]
    docs.append(
        http_request(
            "upload_text_only",
            method="POST",
            url="{{base_url}}/upload",
            request_extra={"body": {"multipart": {"field": "value", "repeated": ["a", "b"]}}},
            assertions=[
                {"status": 200},
                {"json": {"path": "content_type", "contains": "multipart/form-data"}},
                {"json": {"path": "body", "contains": "name=\"field\""}},
                {"json": {"path": "body", "contains": "value"}},
                {"json": {"path": "body", "contains": "b"}},
            ],
        )
    )
    root = build_project(project_factory, base, docs)
    result, _r, _s = run_project(root)
    mapped = by_id(result)
    task = mapped["upload"]
    assert task.status is TaskStatus.PASSED, (task.errors, task.failed_assertions)
    text_only = mapped["upload_text_only"]
    assert text_only.status is TaskStatus.PASSED, (text_only.errors, text_only.failed_assertions)


def test_authentication_modes(project_factory, api_server, run_project) -> None:
    base = api_server.base_url
    docs = [
        http_request(
            "basic_ok",
            url="{{base_url}}/basic-auth/demo/demo-pass",
            request_extra={"auth": {"type": "basic", "username": "demo", "password": "demo-pass"}},
            assertions=[{"status": 200}, {"json": {"path": "user", "equals": "demo"}}],
        ),
        http_request(
            "basic_bad",
            url="{{base_url}}/basic-auth/demo/demo-pass",
            request_extra={"auth": {"type": "basic", "username": "demo", "password": "wrong-password"}},
            assertions=[{"status": 200}],
        ),
        http_request(
            "bearer_ok",
            url="{{base_url}}/bearer",
            request_extra={"auth": {"type": "bearer", "token": "secret-token"}},
            assertions=[{"status": 200}, {"json": {"path": "authenticated", "equals": True}}],
        ),
        http_request(
            "api_key_header",
            request_extra={"auth": {"type": "api_key", "key": "X-API-Key", "value": "key-value-123", "in": "header"}},
            assertions=[{"status": 200}, {"json": {"path": "headers['x-api-key']", "equals": "key-value-123"}}],
        ),
        http_request(
            "api_key_query",
            request_extra={"auth": {"type": "api_key", "key": "api_key", "value": "query-value-456", "in": "query"}},
            assertions=[{"status": 200}, {"json": {"path": "args.api_key", "equals": "query-value-456"}}],
        ),
        http_request(
            "custom_auth",
            request_extra={
                "auth": {"type": "custom", "headers": {"X-Signature": "custom-header-value"}, "params": {"auth_param": "custom-param-value"}}
            },
            assertions=[
                {"status": 200},
                {"json": {"path": "headers['x-signature']", "equals": "custom-header-value"}},
                {"json": {"path": "args.auth_param", "equals": "custom-param-value"}},
            ],
        ),
        http_request(
            "request_cookies",
            request_extra={"cookies": {"preset": "cookie-value"}},
            assertions=[{"status": 200}, {"json": {"path": "cookies.preset", "equals": "cookie-value"}}],
        ),
    ]
    root = build_project(project_factory, base, docs)
    result, redactor, _setup = run_project(root)
    mapped = by_id(result)
    for key in ("basic_ok", "bearer_ok", "api_key_header", "api_key_query", "custom_auth", "request_cookies"):
        assert mapped[key].status is TaskStatus.PASSED, (key, mapped[key].errors, mapped[key].failed_assertions)
    assert mapped["basic_bad"].status is TaskStatus.FAILED
    assert mapped["basic_bad"].response_status == 401
    # Credentials used for auth are registered with the redactor.
    for secret in ("demo-pass", "secret-token", "key-value-123", "query-value-456", "custom-header-value", "wrong-password"):
        assert secret not in redactor.redact_text(f"value={secret}")


def test_redirects_and_http_error_statuses(project_factory, api_server, run_project) -> None:
    base = api_server.base_url
    docs = [
        http_request("follow_default", url="{{base_url}}/redirect", assertions=[{"status": 200}, {"json": {"path": "message", "equals": "hello"}}]),
        http_request(
            "no_follow",
            url="{{base_url}}/redirect",
            request_extra={"follow_redirects": False},
            assertions=[{"status": 302}, {"header": {"name": "Location", "equals": "/json"}}],
        ),
        http_request("redirect_loop", url="{{base_url}}/redirect-loop", request_extra={"timeout": 2}, assertions=[{"status": 200}]),
        http_request("status_404_expected", url="{{base_url}}/status/404", assertions=[{"status": 404}]),
        http_request("status_500_unexpected", url="{{base_url}}/status/500", assertions=[{"status": 200}]),
        http_request("status_204", url="{{base_url}}/status/204", assertions=[{"status": 204}]),
    ]
    root = build_project(project_factory, base, docs)
    result, _r, _s = run_project(root)
    mapped = by_id(result)
    assert mapped["follow_default"].status is TaskStatus.PASSED
    assert mapped["no_follow"].status is TaskStatus.PASSED
    assert mapped["status_404_expected"].status is TaskStatus.PASSED
    assert mapped["status_204"].status is TaskStatus.PASSED
    assert mapped["status_500_unexpected"].status is TaskStatus.FAILED
    assert mapped["status_500_unexpected"].response_status == 500
    assert mapped["status_500_unexpected"].errors == []
    loop = mapped["redirect_loop"]
    assert loop.status is TaskStatus.FAILED
    assert loop.errors and loop.errors[0].category == "http"
    assert loop.errors[0].attempts == 1  # non-retryable redirect error


def test_timeout_is_classified_and_not_retried_by_default(project_factory, api_server, run_project) -> None:
    base = api_server.base_url
    docs = [
        http_request(
            "slow",
            url="{{base_url}}/delay/500",
            request_extra={"timeout": {"read": 0.05, "connect": 1}},
            assertions=[{"status": 200}],
        )
    ]
    root = build_project(project_factory, base, docs)
    result, _r, _s = run_project(root)
    task = by_id(result)["slow"]
    assert task.status is TaskStatus.FAILED
    assert task.response_status is None
    assert task.attempts == 1
    assert task.errors and task.errors[0].category == "timeout"
    assert task.errors[0].type == "HTTPTransportError"
    assert "timed out" in task.errors[0].message


def test_retry_transport_status_and_idempotency(project_factory, api_server, run_project) -> None:
    base = api_server.base_url
    docs = [
        http_request(
            "drop_retry_get",
            url="{{base_url}}/drop?key=ig-drop1&fail=1",
            request_extra={"retry": {"attempts": 3, "delay": 0.01}},
            assertions=[{"status": 200}, {"json": {"path": "attempt", "equals": 2}}],
        ),
        http_request(
            "drop_exhaust_get",
            url="{{base_url}}/drop?key=ig-drop2&fail=5",
            request_extra={"retry": {"attempts": 2, "delay": 0.01}},
            assertions=[{"status": 200}],
        ),
        http_request(
            "drop_post_no_retry",
            method="POST",
            url="{{base_url}}/drop?key=ig-drop3&fail=1",
            request_extra={"retry": {"attempts": 3, "delay": 0.01}},
            assertions=[{"status": 200}],
        ),
        http_request(
            "drop_post_allowed",
            method="POST",
            url="{{base_url}}/drop?key=ig-drop4&fail=1",
            request_extra={"retry": {"attempts": 2, "delay": 0.01, "retry_non_idempotent": True}},
            assertions=[{"status": 200}],
        ),
        http_request(
            "status_retry",
            url="{{base_url}}/retry-status?key=ig-rs1&fail=2&status=503",
            request_extra={"retry": {"attempts": 3, "delay": 0.01, "retry_statuses": [503, 502]}},
            assertions=[{"status": 200}, {"json": {"path": "attempt", "equals": 3}}],
        ),
        http_request(
            "status_retry_exhausted",
            url="{{base_url}}/retry-status?key=ig-rs2&fail=5&status=503",
            request_extra={"retry": {"attempts": 2, "delay": 0.01, "retry_statuses": [503]}},
            assertions=[{"status": 200}],
        ),
        http_request(
            "timeout_retry_get",
            url="{{base_url}}/delay/500",
            request_extra={"timeout": {"read": 0.05, "connect": 1}, "retry": {"attempts": 2, "delay": 0.01}},
            assertions=[{"status": 200}],
        ),
        http_request(
            "assertion_failure_no_retry",
            url="{{base_url}}/flaky?key=ig-assert&fail=0",
            request_extra={"retry": {"attempts": 3, "delay": 0.01}},
            assertions=[{"status": 500}],
        ),
    ]
    root = build_project(project_factory, base, docs)
    result, _r, _s = run_project(root, workers=8)
    mapped = by_id(result)
    assert mapped["drop_retry_get"].status is TaskStatus.PASSED, mapped["drop_retry_get"].errors
    assert mapped["drop_retry_get"].attempts == 2
    assert mapped["drop_exhaust_get"].status is TaskStatus.FAILED
    assert mapped["drop_exhaust_get"].attempts == 2
    assert mapped["drop_post_no_retry"].status is TaskStatus.FAILED
    assert mapped["drop_post_no_retry"].attempts == 1
    assert mapped["drop_post_allowed"].status is TaskStatus.PASSED
    assert mapped["drop_post_allowed"].attempts == 2
    assert mapped["status_retry"].status is TaskStatus.PASSED
    assert mapped["status_retry"].attempts == 3
    assert mapped["timeout_retry_get"].status is TaskStatus.FAILED
    assert mapped["timeout_retry_get"].attempts == 2
    assert mapped["timeout_retry_get"].errors and mapped["timeout_retry_get"].errors[0].category == "timeout"
    exhausted = mapped["status_retry_exhausted"]
    assert exhausted.status is TaskStatus.FAILED
    assert exhausted.attempts == 2 and exhausted.response_status == 503  # last response is returned for assertions
    assert exhausted.errors == []
    assertion_task = mapped["assertion_failure_no_retry"]
    assert assertion_task.status is TaskStatus.FAILED
    assert assertion_task.attempts == 1  # assertion failure never reaches the retry layer
    assert api_server.state["flaky"]["ig-assert"] == 1
    assert api_server.state["drop"]["ig-drop3"] == 1


def test_global_run_deadline_cancels_pending_and_fails_running(project_factory, api_server, run_project) -> None:
    base = api_server.base_url
    docs = [
        http_request("slow", url="{{base_url}}/delay/800", request_extra={"timeout": 5}, assertions=[{"status": 200}]),
        http_request("pending", url="{{base_url}}/json", assertions=[{"status": 200}]),
    ]
    entries = [
        {"id": "slow", "file": "requests/slow.yaml"},
        {"id": "pending", "file": "requests/pending.yaml", "depends_on": ["slow"]},
    ]
    root = build_project(project_factory, base, docs, entries=entries)
    result, _r, _s = run_project(root, workers=1, timeout=0.15)
    mapped = by_id(result)
    assert result.timed_out is True
    assert result.success is False
    assert mapped["pending"].status is TaskStatus.CANCELLED
    assert mapped["slow"].status is TaskStatus.FAILED
    assert mapped["slow"].errors and mapped["slow"].errors[0].category == "timeout"


def test_invalid_tls_ca_path_is_config_error(project_factory, api_server, run_project) -> None:
    docs = [
        http_request(
            "bad_ca",
            request_extra={"verify_tls": "certs/missing.pem"},
            assertions=[{"status": 200}],
        )
    ]
    root = build_project(project_factory, api_server.base_url, docs)
    result, _r, _s = run_project(root)
    task = by_id(result)["bad_ca"]
    assert task.status is TaskStatus.FAILED
    assert task.attempts == 0
    assert task.errors and task.errors[0].category == "config"
    assert "CA bundle" in task.errors[0].message


def test_ignore_ssl_errors_skips_tls_verification(project_factory, tls_api_server, run_project) -> None:
    base = tls_api_server.base_url
    docs = [http_request("tls_req", url="{{base_url}}/json", assertions=[{"status": 200}])]

    root = build_project(project_factory, base, docs)
    result, _r, _s = run_project(root)
    task = by_id(result)["tls_req"]
    assert task.status is TaskStatus.FAILED
    assert task.errors and "TLS connection error" in task.errors[0].message

    root = build_project(project_factory, base, docs, settings={"ignore_ssl_errors": True})
    result, _r, _s = run_project(root)
    task = by_id(result)["tls_req"]
    assert task.status is TaskStatus.PASSED

    insecure_docs = [
        http_request(
            "tls_req",
            url="{{base_url}}/json",
            request_extra={"ignore_ssl_errors": True},
            assertions=[{"status": 200}],
        )
    ]
    root = build_project(project_factory, base, insecure_docs)
    result, _r, _s = run_project(root)
    task = by_id(result)["tls_req"]
    assert task.status is TaskStatus.PASSED


def test_http_proxy_option_routes_request_through_proxy(project_factory, api_server, run_project) -> None:
    base = api_server.base_url
    docs = [
        http_request(
            "via_proxy",
            url="http://upstream.invalid/echo",
            request_extra={"proxy": base},
            assertions=[
                {"status": 200},
                {"json": {"path": "method", "equals": "GET"}},
                {"json": {"path": "path", "equals": "/echo"}},
            ],
        )
    ]
    root = build_project(project_factory, base, docs)
    result, _r, _s = run_project(root)
    task = by_id(result)["via_proxy"]
    assert task.status is TaskStatus.PASSED, (task.errors, task.failed_assertions)
