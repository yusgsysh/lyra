from __future__ import annotations

from pathlib import Path


from lyra.core.result import TaskStatus


def test_full_lifecycle_order_mutation_and_readonly_response(http_project, run_project, make_request) -> None:
    script = '''
from scripts.helpers import append_order

def pre_request(ctx):
    append_order(ctx, "pre_request")
    assert ctx.response is None
    assert ctx.request.url.endswith("/wrong"), ctx.request.url
    ctx.request.url = ctx.request.url.replace("/wrong", "/echo")
    ctx.request.set_header("X-Pre", "from-pre")
    ctx.request.set_param("added", "1")
    ctx.request.set_json({"changed": True})
    try:
        ctx.request = None
    except AttributeError:
        pass
    else:
        raise RuntimeError("ctx.request must not be reassignable")

def post_response(ctx):
    append_order(ctx, "post_response")
    assert ctx.response.status == 200
    assert ctx.response.json()["json"] == {"changed": True}
    for action in (
        lambda: setattr(ctx.response, "status", 500),
        lambda: ctx.response.headers.__setitem__("X", "y"),
        lambda: ctx.response.__setattr__("body", b"tampered"),
    ):
        try:
            action()
        except (AttributeError, TypeError):
            continue
        raise RuntimeError("response must be read-only")
    try:
        ctx.response = None
    except AttributeError:
        pass
    else:
        raise RuntimeError("ctx.response must not be reassignable")
    ctx.vars.set("from_post", "post-value")

def test(ctx):
    append_order(ctx, "test")
    assert ctx.response.json()["json"]["changed"] is True
    assert ctx.vars.get("from_post") == "post-value"
    ctx.vars.set("observed_order", ",".join(ctx.data["order"]))
'''
    helper = '''
def append_order(ctx, name):
    ctx.data.setdefault("order", []).append(name)
'''
    request = make_request(
        "lifecycle",
        method="POST",
        url="{{base_url}}/wrong",
        request_extra={"body": {"original": True}, "timeout": 5},
        scripts={"pre_request": "scripts/lifecycle.py", "post_response": "scripts/lifecycle.py", "test": "scripts/lifecycle.py"},
        assertions=[
            {"status": 200},
            {"json": {"path": "json.changed", "equals": True}},
            {"json": {"path": "json.original", "exists": False}},
            {"json": {"path": "args.added", "equals": "1"}},
            {"json": {"path": "headers['x-pre']", "equals": "from-pre"}},
            {"header": {"name": "Content-Type", "contains": "application/json"}},
        ],
    )
    root = http_project([request], extra_files={"scripts/__init__.py": "", "scripts/lifecycle.py": script, "scripts/helpers.py": helper})
    result, _redactor, _setup = run_project(root)
    task = result.tasks[0]
    assert task.status is TaskStatus.PASSED, (task.errors, task.failed_assertions)
    assert task.runtime["observed_order"].value == "pre_request,post_response,test"
    assert task.runtime["from_post"].value == "post-value"
    # 1 test assertion (from test hook) + 6 declarative assertions, in order.
    assert [a.kind for a in task.assertions] == ["test", "status", "json", "json", "json", "json", "header"]
    assert all(a.passed for a in task.assertions)


def test_ctx_api_variables_env_secrets_config_and_crypto(http_project, run_project, make_request, monkeypatch) -> None:
    monkeypatch.setenv("IT_API_SECRET", "env-secret-value-123")
    monkeypatch.setenv("IT_INJECTED", "injected-from-os")
    script = '''
def pre_request(ctx):
    assert ctx.env.get("base_url").startswith("http://127.0.0.1")
    assert ctx.env.get("DOTENV_VAR") == "from-dotenv"
    assert ctx.env.get("injected_var") == "injected-from-os"
    secret = ctx.env.get_secret("api_secret")
    assert secret == "env-secret-value-123"
    assert ctx.vars.get("api_secret") == secret
    assert ctx.vars.origin("injected_var") == "environment:os:IT_INJECTED"
    ctx.vars.set("runtime_only", "r1")
    assert ctx.vars.origin("runtime_only") == "script"
    assert ctx.vars.scope_of("runtime_only") == "runtime"
    ctx.vars.set("request_override", "request", scope="request")
    assert ctx.vars.get("request_override") == "request"
    ctx.vars.set("to_delete", "x")
    assert ctx.vars.delete("to_delete") is True
    assert ctx.vars.delete("does_not_exist") is False
    # ctx.config is read-only request configuration
    assert ctx.config.id == "ctx_api"
    try:
        ctx.config.name = "changed"
    except Exception:
        pass
    else:
        raise RuntimeError("ctx.config must be read-only")
    ctx.request.set_header("X-Secret", secret)
    ctx.request.set_header("X-Hmac", ctx.crypto.hmac_sha256(message="hello", key="key"))
    ctx.request.set_header("X-Hash", ctx.crypto.sha256("hello"))
    ctx.logger.info("secret is %s", secret)

def test(ctx):
    assert ctx.response.json()["headers"]["x-secret"] == "env-secret-value-123"
    assert ctx.response.json()["headers"]["x-hash"] == "2cf24dba5fb0a30e26e83b2ac5b9e29e1b161e5c1fa7425e73043362938b9824"
'''
    request = make_request(
        "ctx_api",
        request_extra={"headers": {"X-Configured": "1"}},
        scripts={"pre_request": "scripts/api.py", "test": "scripts/api.py"},
        assertions=[{"status": 200}, {"json": {"path": "args.none", "exists": False}}],
    )
    root = http_project(
        [request],
        extra_files={"scripts/__init__.py": "", "scripts/api.py": script},
        env_extra={"inject_env": {"injected_var": "IT_INJECTED"}},
        env_secrets={"api_secret": {"source": "environment", "key": "IT_API_SECRET"}},
        dotenv="DOTENV_VAR=from-dotenv\n",
    )
    result, redactor, _setup = run_project(root)
    task = result.tasks[0]
    assert task.status is TaskStatus.PASSED, (task.errors, task.failed_assertions)
    assert task.runtime["runtime_only"].value == "r1"
    assert "to_delete" not in task.runtime
    assert "request_override" not in task.runtime  # non-runtime scopes stay task-local
    assert "env-secret-value-123" not in redactor.redact_text("leak env-secret-value-123")


def test_pre_request_failure_aborts_http_and_never_retries(http_project, run_project, make_request, api_server) -> None:
    script = '''
def pre_request(ctx):
    raise ValueError("pre boom")
'''
    request = make_request(
        "pre_fail",
        url="{{base_url}}/flaky?key=pre-fail&fail=0",
        request_extra={"retry": {"attempts": 3, "delay": 0.01}},
        scripts={"pre_request": "scripts/fail.py", "post_response": "scripts/fail.py", "test": "scripts/fail.py"},
    )
    root = http_project([request], extra_files={"scripts/__init__.py": "", "scripts/fail.py": script})
    result, _r, _s = run_project(root)
    task = result.tasks[0]
    assert task.status is TaskStatus.FAILED
    assert task.attempts == 0
    assert task.response_status is None
    assert task.assertions == []
    assert len(task.errors) == 1
    err = task.errors[0]
    assert (err.category, err.phase, err.type) == ("script", "pre_request", "ValueError")
    assert "pre boom" in err.message
    assert "pre-fail" not in api_server.state["flaky"]  # no HTTP request reached the server


def test_post_response_failure_is_script_error_and_lifecycle_continues(http_project, run_project, make_request) -> None:
    script = '''
def post_response(ctx):
    ctx.vars.set("post_touched", "yes")
    raise RuntimeError("post boom")

def test(ctx):
    assert ctx.response.status == 200
'''
    request = make_request(
        "post_fail",
        scripts={"post_response": "scripts/post_fail.py", "test": "scripts/post_fail.py"},
        extract={"extracted_after_post_error": "$.method"},
        assertions=[{"status": 200}, {"json": {"path": "method", "equals": "GET"}}],
    )
    root = http_project([request], extra_files={"scripts/__init__.py": "", "scripts/post_fail.py": script})
    result, _r, _s = run_project(root)
    task = result.tasks[0]
    assert task.status is TaskStatus.FAILED
    assert task.response_status == 200
    assert task.attempts == 1
    assert [e.category for e in task.errors] == ["script"]
    assert (task.errors[0].phase, task.errors[0].type) == ("post_response", "RuntimeError")
    # Extraction, Python test and declarative assertions still ran.
    assert task.outputs["extracted_after_post_error"] == "GET"
    assert task.runtime["post_touched"].value == "yes"
    assert [a.passed for a in task.assertions] == [True, True, True]


def test_test_hook_assertion_vs_script_exception(http_project, run_project, make_request, api_server) -> None:
    script = '''
def test(ctx):
    ctx.vars.set("test_started", "yes")
    mode = ctx.response.json()["args"].get("mode")
    if mode == "raise":
        raise RuntimeError("test boom")
    if mode == "fail":
        assert ctx.response.status == 201, "status should be 201"
'''
    requests = [
        make_request("assert_fail", url="{{base_url}}/echo?mode=fail", scripts={"test": "scripts/t.py"},
                     assertions=[{"status": 200}, {"json": {"path": "method", "equals": "GET"}}]),
        make_request("test_exception", url="{{base_url}}/echo?mode=raise", scripts={"test": "scripts/t.py"},
                     assertions=[{"status": 200}]),
        make_request("test_pass", url="{{base_url}}/echo?mode=pass", scripts={"test": "scripts/t.py"},
                     assertions=[{"status": 200}]),
        make_request("flaky_assert", url="{{base_url}}/flaky?key=test-fail-no-retry&fail=0",
                     request_extra={"retry": {"attempts": 3, "delay": 0.01}},
                     assertions=[{"status": 500}]),
    ]
    root = http_project(requests, extra_files={"scripts/__init__.py": "", "scripts/t.py": script})
    result, _r, _s = run_project(root, workers=4)
    mapped = {t.task_id: t for t in result.tasks}
    # AssertionError in test() -> failed assertion result, not a script error; declarative assertions still run.
    af = mapped["assert_fail"]
    assert af.status is TaskStatus.FAILED
    assert af.errors == []
    assert af.assertions[0].kind == "test" and af.assertions[0].passed is False
    assert "status should be 201" in af.assertions[0].message
    assert [a.passed for a in af.assertions[1:]] == [True, True]
    assert af.runtime["test_started"].value == "yes"
    # Non-AssertionError -> script error; declarative assertions still run.
    te = mapped["test_exception"]
    assert te.status is TaskStatus.FAILED
    assert te.errors and (te.errors[0].category, te.errors[0].phase, te.errors[0].type) == ("script", "test", "RuntimeError")
    assert [a.passed for a in te.assertions] == [True]
    tp = mapped["test_pass"]
    assert tp.status is TaskStatus.PASSED
    assert [a.kind for a in tp.assertions] == ["test", "status"]
    # Assertion failures never trigger HTTP retries.
    assert mapped["flaky_assert"].attempts == 1
    assert api_server.state["flaky"]["test-fail-no-retry"] == 1


def test_missing_scripts_and_missing_hooks_error_by_default(http_project, run_project, make_request) -> None:
    request = make_request(
        "missing",
        scripts={"pre_request": "scripts/not_there.py", "post_response": "scripts/empty.py"},
        assertions=[{"status": 200}],
    )
    root = http_project([request], extra_files={"scripts/__init__.py": "", "scripts/empty.py": "VALUE = 1\n"})
    result, _r, _s = run_project(root)
    task = result.tasks[0]
    assert task.status is TaskStatus.FAILED
    assert task.attempts == 0
    assert task.errors[0].category == "script"
    assert task.errors[0].type == "ScriptLoadError"
    assert "not_there.py" in task.errors[0].message

    missing_hook = make_request(
        "missing_hook",
        scripts={"post_response": "scripts/empty.py"},
        assertions=[{"status": 200}],
    )
    root2 = http_project(
        [missing_hook],
        extra_files={"scripts/__init__.py": "", "scripts/empty.py": "VALUE = 1\n"},
    )
    result2, _r2, _s2 = run_project(root2)
    task2 = result2.tasks[0]
    assert task2.status is TaskStatus.FAILED
    assert task2.errors[0].category == "script"
    assert task2.errors[0].type == "ScriptLoadError"
    assert "post_response" in task2.errors[0].message


def test_optional_scripts_skip_missing_files_and_hooks(http_project, run_project, make_request) -> None:
    request = make_request(
        "optional_missing",
        scripts={
            "pre_request": {"path": "scripts/not_there.py", "optional": True},
            "post_response": {"path": "scripts/empty.py", "optional": True},
            "test": {"file": "scripts/not_there_either.py", "optional": True},
        },
        assertions=[{"status": 200}],
    )
    root = http_project([request], extra_files={"scripts/__init__.py": "", "scripts/empty.py": "VALUE = 1\n"})
    result, _r, _s = run_project(root)
    task = result.tasks[0]
    assert task.status is TaskStatus.PASSED, (task.errors, task.failed_assertions)
    assert [a.kind for a in task.assertions] == ["status"]


def test_script_syntax_error_is_script_error_not_http_error(http_project, run_project, make_request, api_server) -> None:
    request = make_request(
        "bad_syntax",
        url="{{base_url}}/flaky?key=syntax&fail=0",
        scripts={"pre_request": "scripts/bad.py"},
        request_extra={"retry": {"attempts": 2, "delay": 0.01}},
    )
    root = http_project([request], extra_files={"scripts/bad.py": "def pre_request(:\n"})
    result, _r, _s = run_project(root)
    task = result.tasks[0]
    assert task.status is TaskStatus.FAILED
    assert task.attempts == 0
    assert task.errors[0].category == "script"
    assert task.errors[0].type == "ScriptLoadError"
    assert "SyntaxError" in task.errors[0].message
    assert "syntax" not in api_server.state["flaky"]


def test_pre_request_can_change_method_and_variables_flow(http_project, run_project, make_request) -> None:
    script = '''
def pre_request(ctx):
    ctx.request.set_method("PUT")
    ctx.request.set_header("X-Dynamic", ctx.vars.get("computed"))
'''
    request = make_request(
        "dynamic",
        method="POST",
        variables={"computed": "{{base_url}}-suffix"},
        scripts={"pre_request": "scripts/dyn.py"},
        assertions=[
            {"status": 200},
            {"json": {"path": "method", "equals": "PUT"}},
            {"json": {"path": "headers['x-dynamic']", "equals": "{{base_url}}-suffix"}},
        ],
    )
    # Assertions are declarative/static: compute the expected value in the test.
    root = http_project([request], extra_files={"scripts/__init__.py": "", "scripts/dyn.py": script})
    # Replace the templated assertion expectation with the concrete local URL.
    request_path = root / "requests" / "dynamic.yaml"
    import yaml as _yaml

    data = _yaml.safe_load(request_path.read_text())
    data["assertions"][2]["json"]["equals"] = f"{project_base_url(root)}-suffix"
    request_path.write_text(_yaml.safe_dump(data, sort_keys=False))
    result, _r, _s = run_project(root)
    task = result.tasks[0]
    assert task.status is TaskStatus.PASSED, (task.errors, task.failed_assertions)
    assert task.method == "PUT"


def project_base_url(root: Path) -> str:
    import yaml as _yaml

    env = _yaml.safe_load((root / "environments" / "test.yaml").read_text())
    return str(env["variables"]["base_url"])
