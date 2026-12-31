from __future__ import annotations

import pytest
from lyra.core.exceptions import ConfigError, CycleError, MissingDependencyError
from lyra.core.project import load_project, select_tasks
from lyra.core.result import TaskStatus


def test_linear_dag_auto_inherit_variables_and_outputs(http_project, run_project, make_request) -> None:
    scripts = {
        "scripts/__init__.py": "",
        "scripts/login.py": '''
def pre_request(ctx):
    ctx.vars.set("chain_marker", "login-mark")
''',
        "scripts/user.py": '''
def pre_request(ctx):
    assert ctx.vars.get("chain_marker") == "login-mark"
    assert ctx.vars.get("access_token") == "tok-123"

def post_response(ctx):
    ctx.vars.set("user_note", "from-user")
''',
        "scripts/update.py": '''
def pre_request(ctx):
    assert ctx.vars.get("chain_marker") == "login-mark"
    assert ctx.vars.get("access_token") == "tok-123"
    assert ctx.vars.get("user_note") == "from-user"
    ctx.request.set_header("X-Chain", ctx.vars.get("user_note"))
''',
    }
    requests = [
        make_request(
            "login",
            method="POST",
            url="{{base_url}}/login",
            request_extra={"body": {"username": "demo", "password": "demo-pass"}},
            scripts={"pre_request": "scripts/login.py"},
            assertions=[{"status": 200}],
            extract={"access_token": "$.data.access_token", "user_id": "$.data.user.id"},
        ),
        make_request(
            "get_user",
            url="{{base_url}}/users/7",
            request_extra={"auth": {"type": "bearer", "token": "{{access_token}}"}},
            scripts={"pre_request": "scripts/user.py", "post_response": "scripts/user.py"},
            assertions=[{"status": 200}, {"json": {"path": "name", "equals": "Demo User"}}],
        ),
        make_request(
            "update_user",
            url="{{base_url}}/echo",
            scripts={"pre_request": "scripts/update.py"},
            assertions=[{"status": 200}, {"json": {"path": "headers['x-chain']", "equals": "from-user"}}],
        ),
    ]
    entries = [
        {"id": "login", "file": "requests/login.yaml"},
        {"id": "get_user", "file": "requests/get_user.yaml", "depends_on": ["login"]},
        {"id": "update_user", "file": "requests/update_user.yaml", "depends_on": ["get_user"]},
    ]
    root = http_project(requests, entries=entries, extra_files=scripts)
    result, _redactor, _setup = run_project(root, workers=3)
    assert result.success, [(t.task_id, t.status, t.errors, t.failed_assertions) for t in result.tasks]
    mapped = {t.task_id: t for t in result.tasks}
    assert mapped["login"].outputs == {"access_token": "tok-123", "user_id": 7}
    assert "access_token" in mapped["login"].sensitive_outputs
    assert mapped["update_user"].runtime["chain_marker"].origin == "dep:get_user"
    # Results are reported in configuration order, not completion order.
    assert [t.task_id for t in result.tasks] == ["login", "get_user", "update_user"]


def test_explicit_output_mapping_and_missing_output(http_project, run_project, make_request) -> None:
    requests = [
        make_request("login", method="POST", url="{{base_url}}/login", request_extra={"body": {"username": "demo", "password": "demo-pass"}},
                     assertions=[{"status": 200}], extract={"access_token": "$.data.access_token"}),
        make_request(
            "profile",
            url="{{base_url}}/echo",
            scripts={"pre_request": "scripts/profile.py"},
            assertions=[
                {"status": 200},
                {"json": {"path": "headers['x-token']", "equals": "tok-123"}},
                {"json": {"path": "headers['x-original-name']", "equals": "missing"}},
            ],
        ),
        make_request("bad_map", url="{{base_url}}/echo", assertions=[{"status": 200}]),
        make_request("after_bad", url="{{base_url}}/echo", assertions=[{"status": 200}]),
    ]
    script = '''
def pre_request(ctx):
    # Explicit mapping only defines `token`; the dependency's `access_token` name is not inherited.
    assert ctx.vars.get("token") == "tok-123"
    assert ctx.vars.get("access_token") is None
    ctx.request.set_header("X-Token", ctx.vars.get("token"))
    ctx.request.set_header("X-Original-Name", "missing" if ctx.vars.get("access_token") is None else "leaked")
'''
    entries = [
        {"id": "login", "file": "requests/login.yaml"},
        {"id": "profile", "file": "requests/profile.yaml", "depends_on": [{"id": "login", "outputs": {"token": "access_token"}}]},
        {"id": "bad_map", "file": "requests/bad_map.yaml", "depends_on": [{"id": "login", "outputs": {"x": "does_not_exist"}}]},
        {"id": "after_bad", "file": "requests/after_bad.yaml", "depends_on": ["bad_map"]},
    ]
    root = http_project(requests, entries=entries, extra_files={"scripts/__init__.py": "", "scripts/profile.py": script})
    result, _r, _s = run_project(root)
    mapped = {t.task_id: t for t in result.tasks}
    assert mapped["profile"].status is TaskStatus.PASSED, (mapped["profile"].errors, mapped["profile"].failed_assertions)
    bad = mapped["bad_map"]
    assert bad.status is TaskStatus.FAILED
    assert bad.attempts == 0 and bad.response_status is None
    assert bad.errors and bad.errors[0].category == "dependency"
    assert bad.errors[0].type == "DependencyOutputError"
    assert "does_not_exist" in bad.errors[0].message
    assert mapped["after_bad"].status is TaskStatus.SKIPPED
    assert "bad_map" in (mapped["after_bad"].skip_reason or "")


def test_conflicting_variables_resolved_by_declared_dependency_order(http_project, run_project, make_request) -> None:
    scripts = {
        "scripts/__init__.py": "",
        "scripts/a.py": 'def pre_request(ctx):\n    ctx.vars.set("marker", "A")\n',
        "scripts/b.py": 'def pre_request(ctx):\n    ctx.vars.set("marker", "B")\n',
        "scripts/join.py": '''
def pre_request(ctx):
    ctx.request.set_header("X-Token", ctx.vars.get("token"))
    ctx.request.set_header("X-Marker", ctx.vars.get("marker"))
''',
    }
    requests = []
    for task_id, marker, script, delay in (("task_a", "A", "scripts/a.py", 150), ("task_b", "B", "scripts/b.py", 0)):
        requests.append(
            make_request(
                task_id,
                url=f"{{{{base_url}}}}/echo?token={marker}&delay_ms={delay}",
                scripts={"pre_request": script},
                assertions=[{"status": 200}],
                extract={"token": "$.args.token"},
            )
        )
    requests.append(
        make_request(
            "join_ab",
            url="{{base_url}}/echo",
            scripts={"pre_request": "scripts/join.py"},
            assertions=[
                {"status": 200},
                {"json": {"path": "headers['x-token']", "equals": "B"}},
                {"json": {"path": "headers['x-marker']", "equals": "B"}},
            ],
        )
    )
    requests.append(
        make_request(
            "join_ba",
            url="{{base_url}}/echo",
            scripts={"pre_request": "scripts/join.py"},
            assertions=[
                {"status": 200},
                {"json": {"path": "headers['x-token']", "equals": "A"}},
                {"json": {"path": "headers['x-marker']", "equals": "A"}},
            ],
        )
    )
    entries = [
        {"id": "task_a", "file": "requests/task_a.yaml"},
        {"id": "task_b", "file": "requests/task_b.yaml"},
        # task_a is declared first even though it finishes last (150 ms delay).
        # Later dependencies in declared order win: B for join_ab, A for join_ba.
        {"id": "join_ab", "file": "requests/join_ab.yaml", "depends_on": ["task_a", "task_b"]},
        {"id": "join_ba", "file": "requests/join_ba.yaml", "depends_on": ["task_b", "task_a"]},
    ]
    root = http_project(requests, entries=entries, extra_files=scripts)
    result, _r, _s = run_project(root, workers=4)
    mapped = {t.task_id: t for t in result.tasks}
    assert mapped["task_a"].status is TaskStatus.PASSED
    assert mapped["task_b"].status is TaskStatus.PASSED
    assert mapped["join_ab"].status is TaskStatus.PASSED, (mapped["join_ab"].errors, mapped["join_ab"].failed_assertions)
    assert mapped["join_ba"].status is TaskStatus.PASSED, (mapped["join_ba"].errors, mapped["join_ba"].failed_assertions)
    assert mapped["join_ab"].runtime["token"].value == "B"
    assert mapped["join_ba"].runtime["token"].value == "A"


def test_multiple_dependencies_and_branch_runtime_isolation(http_project, run_project, make_request) -> None:
    scripts = {
        "scripts/__init__.py": "",
        "scripts/parent.py": 'def pre_request(ctx):\n    ctx.vars.set("root_var", "root")\n',
        "scripts/a.py": '''
def pre_request(ctx):
    assert ctx.vars.get("root_var") == "root"
    assert ctx.vars.get("branch") is None
    ctx.vars.set("branch", "A")
    ctx.request.set_header("X-Branch", ctx.vars.get("branch"))
''',
        "scripts/b.py": '''
def pre_request(ctx):
    assert ctx.vars.get("root_var") == "root"
    # Must not see branch variables written by sibling task_a.
    assert ctx.vars.get("branch") is None
    ctx.vars.set("branch", "B")
    ctx.request.set_header("X-Branch", ctx.vars.get("branch"))
''',
        "scripts/join.py": '''
def pre_request(ctx):
    assert ctx.vars.get("root_var") == "root"
    ctx.request.set_header("X-Branch", ctx.vars.get("branch"))
''',
    }
    requests = [
        make_request("parent", url="{{base_url}}/echo", scripts={"pre_request": "scripts/parent.py"}, assertions=[{"status": 200}]),
        make_request("task_a", url="{{base_url}}/echo", scripts={"pre_request": "scripts/a.py"},
                     assertions=[{"status": 200}, {"json": {"path": "headers['x-branch']", "equals": "A"}}]),
        make_request("task_b", url="{{base_url}}/echo", scripts={"pre_request": "scripts/b.py"},
                     assertions=[{"status": 200}, {"json": {"path": "headers['x-branch']", "equals": "B"}}]),
        make_request("join", url="{{base_url}}/echo", scripts={"pre_request": "scripts/join.py"},
                     assertions=[{"status": 200}, {"json": {"path": "headers['x-branch']", "equals": "B"}}]),
    ]
    entries = [
        {"id": "parent", "file": "requests/parent.yaml"},
        {"id": "task_a", "file": "requests/task_a.yaml", "depends_on": ["parent"]},
        {"id": "task_b", "file": "requests/task_b.yaml", "depends_on": ["parent"]},
        {"id": "join", "file": "requests/join.yaml", "depends_on": ["parent", "task_a", "task_b"]},
    ]
    root = http_project(requests, entries=entries, extra_files=scripts)
    result, _r, _s = run_project(root, workers=4)
    mapped = {t.task_id: t for t in result.tasks}
    assert all(t.status is TaskStatus.PASSED for t in result.tasks), [
        (t.task_id, t.errors, t.failed_assertions) for t in result.tasks if not t.passed
    ]
    assert mapped["task_a"].runtime["branch"].value == "A"
    assert mapped["task_b"].runtime["branch"].value == "B"
    assert mapped["join"].runtime["branch"].value == "B"


def test_cookie_isolation_between_branches_and_merge_at_join(http_project, run_project, make_request) -> None:
    requests = [
        make_request("parent", url="{{base_url}}/cookies/set?sid=parent",
                     assertions=[{"status": 200}, {"json": {"path": "cookies.sid", "equals": "parent"}}]),
        make_request("branch_a", url="{{base_url}}/cookies/set?a=1",
                     assertions=[{"status": 200}, {"json": {"path": "cookies.sid", "equals": "parent"}},
                                 {"json": {"path": "cookies.a", "equals": "1"}},
                                 {"json": {"path": "cookies.b", "exists": False}}]),
        make_request("branch_b", url="{{base_url}}/cookies/set?b=2",
                     assertions=[{"status": 200}, {"json": {"path": "cookies.sid", "equals": "parent"}},
                                 {"json": {"path": "cookies.b", "equals": "2"}},
                                 {"json": {"path": "cookies.a", "exists": False}}]),
        make_request("join", url="{{base_url}}/cookies",
                     assertions=[{"status": 200}, {"json": {"path": "cookies.sid", "equals": "parent"}},
                                 {"json": {"path": "cookies.a", "equals": "1"}},
                                 {"json": {"path": "cookies.b", "equals": "2"}}]),
        make_request("independent", url="{{base_url}}/cookies",
                     assertions=[{"status": 200}, {"json": {"path": "cookies", "equals": {}}}]),
    ]
    entries = [
        {"id": "parent", "file": "requests/parent.yaml"},
        {"id": "branch_a", "file": "requests/branch_a.yaml", "depends_on": ["parent"]},
        {"id": "branch_b", "file": "requests/branch_b.yaml", "depends_on": ["parent"]},
        {"id": "join", "file": "requests/join.yaml", "depends_on": ["branch_a", "branch_b"]},
        {"id": "independent", "file": "requests/independent.yaml"},
    ]
    root = http_project(requests, entries=entries)
    result, _r, _s = run_project(root, workers=4)
    assert result.success, [(t.task_id, t.status, t.errors, t.failed_assertions) for t in result.tasks]
    mapped = {t.task_id: t for t in result.tasks}
    assert {c.name for c in mapped["branch_a"].cookies} == {"sid", "a"}
    assert {c.name for c in mapped["branch_b"].cookies} == {"sid", "b"}
    assert {c.name for c in mapped["join"].cookies} == {"sid", "a", "b"}
    assert mapped["independent"].cookies == []


def test_failure_skips_dependents_but_independent_tasks_continue(http_project, run_project, make_request) -> None:
    requests = [
        make_request("fails", url="{{base_url}}/echo", assertions=[{"status": 500}]),
        make_request("dependent", url="{{base_url}}/echo", assertions=[{"status": 200}]),
        make_request("transitive", url="{{base_url}}/echo", assertions=[{"status": 200}]),
        make_request("independent", url="{{base_url}}/json", assertions=[{"status": 200}, {"json": {"path": "code", "equals": 0}}]),
        make_request("also_depends", url="{{base_url}}/echo", assertions=[{"status": 200}]),
    ]
    entries = [
        {"id": "fails", "file": "requests/fails.yaml"},
        {"id": "dependent", "file": "requests/dependent.yaml", "depends_on": ["fails"]},
        {"id": "transitive", "file": "requests/transitive.yaml", "depends_on": ["dependent"]},
        {"id": "independent", "file": "requests/independent.yaml"},
        {"id": "also_depends", "file": "requests/also_depends.yaml", "depends_on": ["independent", "fails"]},
    ]
    root = http_project(requests, entries=entries)
    result, _r, _s = run_project(root, workers=4)
    mapped = {t.task_id: t for t in result.tasks}
    assert mapped["fails"].status is TaskStatus.FAILED
    assert mapped["independent"].status is TaskStatus.PASSED
    assert mapped["dependent"].status is TaskStatus.SKIPPED
    assert "fails" in mapped["dependent"].skip_reason
    assert mapped["transitive"].status is TaskStatus.SKIPPED
    assert "dependent" in mapped["transitive"].skip_reason
    assert mapped["also_depends"].status is TaskStatus.SKIPPED
    assert "fails" in mapped["also_depends"].skip_reason
    assert mapped["dependent"].attempts == 0 and mapped["dependent"].response_status is None
    assert result.counts == {"total": 5, "passed": 1, "failed": 1, "skipped": 3, "cancelled": 0}
    assert result.success is False


def test_independent_tasks_run_concurrently(http_project, run_project, make_request) -> None:
    requests = [
        make_request("slow_1", url="{{base_url}}/delay/400", assertions=[{"status": 200}]),
        make_request("slow_2", url="{{base_url}}/delay/400", assertions=[{"status": 200}]),
        make_request("slow_3", url="{{base_url}}/delay/400", assertions=[{"status": 200}]),
    ]
    root = http_project(requests)
    result, _r, _s = run_project(root, workers=3)
    assert result.success
    # Serial execution would take >= 1200 ms; three workers should finish near 400 ms.
    assert result.duration_ms < 950, result.duration_ms


def test_fail_fast_cancels_pending_work(http_project, run_project, make_request) -> None:
    requests = [
        make_request("fail", url="{{base_url}}/echo", assertions=[{"status": 500}]),
        make_request("slow", url="{{base_url}}/delay/300", assertions=[{"status": 200}]),
        make_request("queued", url="{{base_url}}/echo", assertions=[{"status": 200}]),
    ]
    entries = [
        {"id": "fail", "file": "requests/fail.yaml"},
        {"id": "slow", "file": "requests/slow.yaml"},
        {"id": "queued", "file": "requests/queued.yaml", "depends_on": ["slow"]},
    ]
    root = http_project(requests, entries=entries)
    result, _r, _s = run_project(root, workers=1, fail_fast=True)
    mapped = {t.task_id: t for t in result.tasks}
    assert result.fail_fast_triggered is True
    assert mapped["fail"].status is TaskStatus.FAILED
    # With one worker, fail runs first; the other pending tasks are cancelled.
    assert mapped["slow"].status is TaskStatus.CANCELLED
    assert mapped["queued"].status is TaskStatus.CANCELLED
    assert result.success is False


def test_missing_dependency_and_cycles_are_rejected_before_execution(http_project, make_request) -> None:
    requests = [make_request("a"), make_request("b")]
    missing_root = http_project(
        requests,
        entries=[
            {"id": "a", "file": "requests/a.yaml", "depends_on": ["ghost"]},
            {"id": "b", "file": "requests/b.yaml"},
        ],
    )
    with pytest.raises(MissingDependencyError, match="ghost"):
        load_project(missing_root)

    # http_project fixture writes into the same default folder; build a separate root for the cycle case.
    cyclic_root = http_project(
        requests,
        entries=[
            {"id": "a", "file": "requests/a.yaml", "depends_on": ["b"]},
            {"id": "b", "file": "requests/b.yaml", "depends_on": ["a"]},
        ],
    )
    with pytest.raises(CycleError, match=r"a -> b -> a"):
        load_project(cyclic_root)


def test_duplicate_task_id_rejected(http_project, make_request, tmp_path) -> None:
    from lyra.core.exceptions import ConfigError
    from lyra.core.project import validate_project

    root = http_project(
        [make_request("a")],
        entries=[
            {"id": "a", "file": "requests/a.yaml"},
            {"id": "a", "file": "requests/a.yaml"},
        ],
    )
    with pytest.raises(ConfigError, match=r"[Dd]uplicate"):
        validate_project(root)


def test_output_reference_infers_dependency_by_default(
    http_project, run_project, make_request
) -> None:
    requests = [
        make_request(
            "login",
            method="POST",
            url="{{base_url}}/login",
            request_extra={"body": {"username": "demo", "password": "demo-pass"}},
            assertions=[{"status": 200}],
            extract={"access_token": "$.data.access_token"},
        ),
        make_request(
            "profile",
            url="{{base_url}}/bearer",
            request_extra={"auth": {"type": "bearer", "token": "{{tasks.login.access_token}}"}},
            tags=["profile"],
            assertions=[{"status": 200}, {"json": {"path": "authenticated", "equals": True}}],
        ),
    ]
    root = http_project(requests)
    loaded = load_project(root)
    by_id = {task.task_id: task for task in loaded.tasks}
    assert [(dep.id, dep.outputs) for dep in by_id["profile"].depends_on] == [("login", {})]

    result, _r, _s = run_project(root, loaded=loaded)
    assert result.success, [(t.task_id, t.status, t.errors) for t in result.tasks]
    assert {t.task_id: t.status for t in result.tasks} == {
        "login": TaskStatus.PASSED,
        "profile": TaskStatus.PASSED,
    }

    # Filtering still pulls in the inferred dependency.
    selected = select_tasks(loaded.tasks, tags="profile")
    assert [task.task_id for task in selected] == ["login", "profile"]


def test_plain_variable_reference_does_not_infer_dependencies(
    http_project, make_request
) -> None:
    root = http_project(
        [
            make_request("login", extract={"access_token": "$.data.access_token"}),
            make_request("profile", url="{{base_url}}/echo?t={{access_token}}"),
        ]
    )
    loaded = load_project(root)
    by_id = {task.task_id: task for task in loaded.tasks}
    assert by_id["profile"].depends_on == []


def test_output_reference_requires_dependency_when_inference_disabled(
    http_project, run_project, make_request
) -> None:
    requests = [
        make_request(
            "login",
            method="POST",
            url="{{base_url}}/login",
            request_extra={"body": {"username": "demo", "password": "demo-pass"}},
            assertions=[{"status": 200}],
            extract={"access_token": "$.data.access_token"},
        ),
        make_request(
            "profile",
            url="{{base_url}}/bearer",
            request_extra={"auth": {"type": "bearer", "token": "{{tasks.login.access_token}}"}},
            assertions=[{"status": 200}, {"json": {"path": "authenticated", "equals": True}}],
        ),
    ]
    root = http_project(requests, project_extra={"infer_dependencies": False})
    with pytest.raises(ConfigError, match="infer_dependencies"):
        load_project(root)

    explicit_root = http_project(
        requests,
        project_extra={"infer_dependencies": False, "name": "Explicit Project"},
        entries=[
            {"id": "login", "file": "requests/login.yaml"},
            {"id": "profile", "file": "requests/profile.yaml", "depends_on": ["login"]},
        ],
    )
    loaded = load_project(explicit_root)
    by_id = {task.task_id: task for task in loaded.tasks}
    assert [(dep.id, dep.outputs) for dep in by_id["profile"].depends_on] == [("login", None)]
    result, _r, _s = run_project(explicit_root, loaded=loaded)
    assert result.success, [(t.task_id, t.status, t.errors) for t in result.tasks]


def test_output_reference_traces_static_scope_variable_values(
    http_project, run_project, make_request
) -> None:
    requests = [
        make_request(
            "login",
            method="POST",
            url="{{base_url}}/login",
            request_extra={"body": {"username": "demo", "password": "demo-pass"}},
            assertions=[{"status": 200}],
            extract={"access_token": "$.data.access_token"},
        ),
        make_request(
            "profile",
            url="{{base_url}}/bearer",
            variables={
                "authorization": "{{header}}",
            },
            request_extra={"headers": {"Authorization": "{{authorization}}"}},
            assertions=[{"status": 200}, {"json": {"path": "authenticated", "equals": True}}],
        ),
    ]
    root = http_project(
        requests,
        project_variables={"header": "Bearer {{auth_header}}"},
        # The plain environment variable shares a name with the task output but
        # must not shadow the qualified output reference.
        env_variables={
            "access_token": "wrong-token",
            "auth_header": "{{tasks.login.access_token}}",
        },
    )
    loaded = load_project(root)
    by_id = {task.task_id: task for task in loaded.tasks}
    assert [(dep.id, dep.outputs) for dep in by_id["profile"].depends_on] == [("login", {})]

    result, _r, _s = run_project(root, loaded=loaded)
    assert result.success, [(t.task_id, t.status, t.errors) for t in result.tasks]


def test_output_reference_selects_exact_producer_when_names_collide(
    http_project, run_project, make_request
) -> None:
    root = http_project(
        [
            make_request(
                "p1",
                url="{{base_url}}/echo?p1=one",
                assertions=[{"status": 200}],
                extract={"token": "$.args.p1"},
            ),
            make_request(
                "p2",
                url="{{base_url}}/echo?p2=two",
                assertions=[{"status": 200}],
                extract={"token": "$.args.p2"},
            ),
            make_request(
                "client",
                url="{{base_url}}/echo?t={{tasks.p2.token}}",
                assertions=[{"status": 200}, {"json": {"path": "args.t", "equals": "two"}}],
            ),
        ]
    )
    loaded = load_project(root)
    client = {task.task_id: task for task in loaded.tasks}["client"]
    assert [(dep.id, dep.outputs) for dep in client.depends_on] == [("p2", {})]

    result, _r, _s = run_project(root, loaded=loaded)
    assert result.success, [(t.task_id, t.status, t.errors) for t in result.tasks]


def test_output_reference_respects_explicit_dependency_and_legacy_output_mapping(
    http_project, run_project, make_request
) -> None:
    root = http_project(
        [
            make_request(
                "p1",
                url="{{base_url}}/echo?a=one",
                assertions=[{"status": 200}],
                extract={"a": "$.args.a"},
            ),
            make_request(
                "client",
                url="{{base_url}}/echo?t={{tasks.p1.a}}",
                assertions=[{"status": 200}, {"json": {"path": "args.t", "equals": "one"}}],
            ),
        ],
        entries=[
            {"id": "p1", "file": "requests/p1.yaml"},
            {
                "id": "client",
                "file": "requests/client.yaml",
                "depends_on": [{"id": "p1", "outputs": {"other": "a"}}],
            },
        ],
    )
    loaded = load_project(root)
    client = {task.task_id: task for task in loaded.tasks}["client"]
    assert [(dep.id, dep.outputs) for dep in client.depends_on] == [("p1", {"other": "a"})]

    result, _r, _s = run_project(root, loaded=loaded)
    assert result.success, [(t.task_id, t.status, t.errors) for t in result.tasks]


def test_unknown_task_output_references_are_rejected_at_load(
    http_project, make_request
) -> None:
    missing_output = http_project(
        [
            make_request("login", extract={"access_token": "$.data.access_token"}),
            make_request("profile", url="{{base_url}}/echo?t={{tasks.login.missing}}"),
        ]
    )
    with pytest.raises(ConfigError, match=r"login.*missing|missing.*login"):
        load_project(missing_output)

    unknown_task = http_project(
        [
            make_request("login", extract={"access_token": "$.data.access_token"}),
            make_request("profile", url="{{base_url}}/echo?t={{tasks.ghost.token}}"),
        ],
        project_extra={"name": "Unknown Task Project"},
    )
    with pytest.raises(ConfigError, match="ghost"):
        load_project(unknown_task)


def test_output_reference_to_self_is_a_cycle(http_project, make_request) -> None:
    root = http_project(
        [
            make_request(
                "self_ref",
                url="{{base_url}}/echo?t={{tasks.self_ref.token}}",
                extract={"token": "$.args.t"},
            )
        ]
    )
    with pytest.raises(CycleError, match="self_ref -> self_ref"):
        load_project(root)


def test_output_reference_in_unused_request_variable_is_available_to_scripts(
    http_project, run_project, make_request
) -> None:
    requests = [
        make_request(
            "login",
            method="POST",
            url="{{base_url}}/login",
            request_extra={"body": {"username": "demo", "password": "demo-pass"}},
            assertions=[{"status": 200}],
            extract={"access_token": "$.data.access_token"},
        ),
        make_request(
            "profile",
            url="{{base_url}}/echo",
            variables={"auth_header": "Bearer {{tasks.login.access_token}}"},
            scripts={"pre_request": "scripts/profile.py"},
            assertions=[{"status": 200}],
        ),
    ]
    script = '''
def pre_request(ctx):
    assert ctx.vars.get("auth_header") == "Bearer tok-123"
'''
    root = http_project(
        requests,
        extra_files={"scripts/__init__.py": "", "scripts/profile.py": script},
    )
    loaded = load_project(root)
    profile = {task.task_id: task for task in loaded.tasks}["profile"]
    assert [(dep.id, dep.outputs) for dep in profile.depends_on] == [("login", {})]
    result, _r, _s = run_project(root, loaded=loaded)
    assert result.success, [(t.task_id, t.status, t.errors) for t in result.tasks]


def test_non_rendered_request_fields_do_not_create_output_edges(
    http_project, make_request
) -> None:
    root = http_project(
        [
            make_request("login", extract={"token": "$.args.t"}),
            make_request(
                "client",
                url="{{base_url}}/echo",
                request_extra={"proxy": "http://{{tasks.login.token}}@proxy.test:8080"},
            ),
        ]
    )
    loaded = load_project(root)
    client = {task.task_id: task for task in loaded.tasks}["client"]
    assert client.depends_on == []


def test_reserved_tasks_variable_names_are_rejected(
    http_project, make_request
) -> None:
    root = http_project(
        [
            make_request(
                "client",
                url="{{base_url}}/echo",
                variables={"tasks.login.token": "shadow"},
            ),
            make_request("login", extract={"token": "$.args.t"}),
        ]
    )
    with pytest.raises(ConfigError, match="reserved prefix"):
        load_project(root)


def test_excluding_a_dependency_drops_dependent_tasks(
    http_project, run_project, make_request
) -> None:
    requests = [
        make_request("health", url="{{base_url}}/echo", tags=["smoke"], assertions=[{"status": 200}]),
        make_request("login", url="{{base_url}}/echo", tags=["auth"], assertions=[{"status": 200}]),
        make_request(
            "profile",
            url="{{base_url}}/echo",
            tags=["smoke"],
            assertions=[{"status": 200}],
        ),
    ]
    root = http_project(
        requests,
        entries=[
            {"id": "health", "file": "requests/health.yaml"},
            {"id": "login", "file": "requests/login.yaml"},
            {"id": "profile", "file": "requests/profile.yaml", "depends_on": ["login"]},
        ],
    )
    result, _r, _s = run_project(root, tags="smoke", exclude_tags="auth")
    assert [task.task_id for task in result.tasks] == ["health"]
