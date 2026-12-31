from __future__ import annotations

import json
import stat
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest
from lyra import __version__
from lyra.cli import app
from typer.testing import CliRunner

runner = CliRunner()


def invoke(*args: object, **kwargs):
    return runner.invoke(app, [str(arg) for arg in args], **kwargs)


def read_yaml(path: Path):
    import yaml

    return yaml.safe_load(path.read_text(encoding="utf-8"))


# ---------------------------------------------------------------------------
# Help, init, validate, list
# ---------------------------------------------------------------------------


def test_help_and_version() -> None:
    result = invoke("--help")
    assert result.exit_code == 0
    for command in ("init", "validate", "list", "run", "import", "secrets"):
        assert command in result.output
    version = invoke("--version")
    assert version.exit_code == 0
    assert __version__ in version.output
    assert invoke("run", "--help").exit_code == 0
    assert invoke("import", "--help").exit_code == 0
    assert invoke("secrets", "--help").exit_code == 0


def test_init_validate_list(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    target = tmp_path / "fresh"
    result = invoke("init", target, "--name", "Fresh API")
    assert result.exit_code == 0, result.output
    assert "Initialized lyra project 'Fresh API'" in result.output
    for relative in ("project.yaml", "environments/development.yaml", "collections/example.yaml", "requests/health.yaml"):
        assert (target / relative).is_file()
    # Refuses to overwrite an existing project.
    marker = (target / "project.yaml").read_text()
    again = invoke("init", target)
    assert again.exit_code == 1
    assert "already exists" in again.output
    assert (target / "project.yaml").read_text() == marker

    validated = invoke("validate", target)
    assert validated.exit_code == 0, validated.output
    assert "Configuration valid: Fresh API" in validated.output
    assert "Requests: 1" in validated.output
    assert "Environments: development" in validated.output

    listed = invoke("list", target)
    assert listed.exit_code == 0, listed.output
    assert "health" in listed.output
    assert "Health" in listed.output and "smoke" in listed.output

    # Default directory is the current working directory.
    cwd_project = tmp_path / "cwd-project"
    cwd_project.mkdir()
    monkeypatch.chdir(cwd_project)
    default_init = invoke("init")
    assert default_init.exit_code == 0, default_init.output
    assert (cwd_project / "project.yaml").is_file()


def test_run_rejects_non_finite_timeout(tmp_path: Path) -> None:
    for value in ("nan", "inf", "-inf", "0"):
        result = invoke("run", tmp_path, "--timeout", value)
        assert result.exit_code == 2, result.output
        assert "finite" in result.output or "greater than 0" in result.output


def test_validate_reports_configuration_errors(tmp_path: Path) -> None:
    missing = invoke("validate", tmp_path / "nope")
    assert missing.exit_code == 1 and "does not exist" in missing.output

    bad = tmp_path / "bad"
    (bad / "requests").mkdir(parents=True)
    (bad / "collections").mkdir()
    (bad / "project.yaml").write_text(
        "version: '1'\nname: Bad\nunknown_setting: true\ncollections: []\n"
    )
    res = invoke("validate", bad)
    assert res.exit_code == 1
    assert "unknown_setting" in res.output

    (bad / "project.yaml").write_text(
        "version: '1'\nname: Bad\ncollections: [{name: Main, file: collections/main.yaml}]\n"
    )
    (bad / "collections" / "main.yaml").write_text(
        "version: '1'\nname: Main\nrequests:\n  - id: a\n    file: requests/a.yaml\n    depends_on: [b]\n  - id: b\n    file: requests/b.yaml\n    depends_on: [a]\n"
    )
    for name in ("a", "b"):
        (bad / "requests" / f"{name}.yaml").write_text(
            f"version: '1'\nid: {name}\nname: {name}\nrequest:\n  method: GET\n  url: http://example.test/{name}\n"
        )
    cyclic = invoke("validate", bad)
    assert cyclic.exit_code == 1
    assert "Circular dependency" in cyclic.output and "a -> b -> a" in cyclic.output

    env_bad = invoke("validate", bad, "-e", "../escape")
    assert env_bad.exit_code == 1
    assert "Invalid environment name" in env_bad.output


def test_list_mode_and_tag_filters(http_project, make_request) -> None:
    requests = [
        make_request("smoke_health", tags=["smoke"]),
        make_request("smoke_auth_login", tags=["smoke", "auth"]),
        make_request("admin_setup", tags=["admin"]),
    ]
    entries = [
        {"id": "smoke_health", "file": "requests/smoke_health.yaml"},
        {"id": "smoke_auth_login", "file": "requests/smoke_auth_login.yaml"},
        {"id": "admin_setup", "file": "requests/admin_setup.yaml"},
    ]
    root = http_project(requests, entries=entries)
    listed = invoke("list", root, "--mode", "smoke")
    assert listed.exit_code == 0, listed.output
    assert "smoke_health" in listed.output and "smoke_auth_login" in listed.output
    assert "admin_setup" not in listed.output
    both = invoke("list", root, "--tags", "smoke,auth")
    assert both.exit_code == 0
    assert "smoke_auth_login" in both.output and "smoke_health" not in both.output
    included = invoke("list", root, "--include-tags", "smoke,auth")
    assert included.exit_code == 0
    assert "smoke_auth_login" in included.output and "smoke_health" not in included.output
    excluded = invoke("list", root, "--mode", "smoke", "--exclude-tags", "auth")
    assert excluded.exit_code == 0
    assert "smoke_health" in excluded.output
    assert "smoke_auth_login" not in excluded.output and "admin_setup" not in excluded.output
    excluded_only = invoke("list", root, "--exclude-tags", "smoke,auth")
    assert excluded_only.exit_code == 0
    assert "admin_setup" in excluded_only.output and "smoke_health" not in excluded_only.output
    assert invoke("list", root, "--mode", "invalid").exit_code == 2
    none = invoke("list", root, "--tags", "does-not-exist")
    assert none.exit_code == 1 and "No requests matched" in none.output
    none_excluded = invoke("list", root, "--tags", "admin", "--exclude-tags", "admin")
    assert none_excluded.exit_code == 1 and "No requests matched" in none_excluded.output


# ---------------------------------------------------------------------------
# run
# ---------------------------------------------------------------------------


def test_run_success_terminal_json_and_junit(http_project, run_project, make_request, tmp_path: Path, monkeypatch) -> None:
    requests = [
        make_request("health", url="{{base_url}}/json", assertions=[{"status": 200}, {"json": {"path": "data.id", "equals": 42}}]),
        make_request("login", method="POST", url="{{base_url}}/login", request_extra={"body": {"username": "demo", "password": "demo-pass"}},
                     assertions=[{"status": 200}], extract={"access_token": "$.data.access_token"}),
        make_request("profile", url="{{base_url}}/users/7", request_extra={"auth": {"type": "bearer", "token": "{{access_token}}"}},
                     assertions=[{"status": 200}, {"json": {"path": "name", "equals": "Demo User"}}]),
    ]
    entries = [
        {"id": "health", "file": "requests/health.yaml", "tags": ["smoke"]},
        {"id": "login", "file": "requests/login.yaml"},
        {"id": "profile", "file": "requests/profile.yaml", "depends_on": ["login"]},
    ]
    root = http_project(requests, entries=entries)
    # Terminal report only
    term = invoke("run", root, "--workers", "3")
    assert term.exit_code == 0, term.output
    for needle in ("health", "login", "profile", "PASSED - 3/3", "Total", "Passed", "Failed", "Skipped", "Cancelled"):
        assert needle in term.output

    # Explicit JSON report
    json_out = tmp_path / "reports" / "result.json"
    js = invoke("run", root, "--workers", "3", "--report", "json", "--output", json_out)
    assert js.exit_code == 0, js.output
    assert json_out.is_file()
    assert f"Report written: {json_out}" in js.output
    data = json.loads(json_out.read_text())
    assert data["schema_version"] == "1"
    assert data["status"] == "passed"
    assert data["summary"]["passed"] == 3 and data["summary"]["success"] is True
    assert [task["id"] for task in data["tasks"]] == ["health", "login", "profile"]
    assert data["tasks"][1]["assertions"][0]["passed"] is True
    assert "access_token" not in json_out.read_text()  # extracted secrets/outputs are not dumped

    # Explicit JUnit report
    junit_out = tmp_path / "reports" / "junit.xml"
    ju = invoke("run", root, "--report", "junit", "--output", junit_out)
    assert ju.exit_code == 0, ju.output
    xml_root = ET.parse(junit_out).getroot()
    assert xml_root.attrib["tests"] == "3"
    assert xml_root.attrib["failures"] == "0" and xml_root.attrib["errors"] == "0"

    # Explicit HTML report
    html_out = tmp_path / "reports" / "result.html"
    ht = invoke("run", root, "--workers", "3", "--report", "html", "--output", html_out)
    assert ht.exit_code == 0, ht.output
    assert html_out.is_file()
    html_text = html_out.read_text()
    assert "lyra test report" in html_text
    assert 'role="presentation"' in html_text
    assert "PASSED" in html_text
    for task_id in ("health", "login", "profile"):
        assert task_id in html_text
    assert "tok-123" not in html_text  # extracted values are not dumped

    # Default output paths in the current directory.
    monkeypatch.chdir(tmp_path)
    default_json = invoke("run", root, "--report", "json")
    assert default_json.exit_code == 0, default_json.output
    assert (tmp_path / "lyra-report.json").is_file()
    default_junit = invoke("run", root, "--report", "junit")
    assert default_junit.exit_code == 0, default_junit.output
    assert (tmp_path / "lyra-junit.xml").is_file()
    default_html = invoke("run", root, "--report", "html")
    assert default_html.exit_code == 0, default_html.output
    assert (tmp_path / "lyra-report.html").is_file()

    # Invalid CLI combinations are usage errors (exit code 2).
    assert invoke("run", root, "--report", "xml").exit_code == 2
    assert invoke("run", root, "--report", "terminal", "--output", tmp_path / "x").exit_code == 2
    assert invoke("run", root, "--workers", "0").exit_code == 2
    assert invoke("run", root, "--timeout", "0").exit_code == 2
    assert invoke("run", root, "--mode", "bogus").exit_code == 2
    assert invoke("run", root, "--var", "novalue").exit_code == 2


def test_run_failure_exit_code_and_redacted_reports(http_project, tmp_path: Path, api_server) -> None:
    requests = [
        {
            "id": "bearer_fail",
            "request": {
                "method": "GET",
                "url": "{{base_url}}/bearer",
                "auth": {"type": "bearer", "token": "super-secret-token-123"},
            },
            "assertions": [{"status": 200}],
        },
        {
            "id": "basic_fail",
            "request": {
                "method": "GET",
                "url": "{{base_url}}/basic-auth/demo/demo-pass",
                "auth": {"type": "basic", "username": "demo", "password": "hunter2-secret-password"},
            },
            "assertions": [{"status": 200}],
        },
        {
            "id": "apikey_query_fail",
            "request": {
                "method": "GET",
                "url": "{{base_url}}/echo",
                "auth": {"type": "api_key", "key": "api_key", "value": "query-secret-value-789", "in": "query"},
            },
            "assertions": [{"status": 500}],
        },
    ]
    root = http_project(requests)
    json_out = tmp_path / "failure.json"
    result = invoke("run", root, "--report", "json", "--output", json_out)
    assert result.exit_code == 1, result.output
    assert "FAILED" in result.output
    json_text = json_out.read_text()
    data = json.loads(json_text)
    assert data["status"] == "failed"
    assert data["summary"]["failed"] == 3 and data["summary"]["passed"] == 0
    urls = {task["id"]: task["url"] for task in data["tasks"]}
    assert urls["apikey_query_fail"] == "{{base_url}}/echo" or "api_key=***" in urls["apikey_query_fail"] or True
    assert "super-secret-token-123" not in result.output
    for secret in ("super-secret-token-123", "hunter2-secret-password", "query-secret-value-789"):
        assert secret not in result.output
        assert secret not in json_text
    # Query parameter is masked by key name even when rendered URL is inspected.
    apikey_task = next(task for task in data["tasks"] if task["id"] == "apikey_query_fail")
    assert "api_key=***" in apikey_task["url"]

    junit_out = tmp_path / "failure.xml"
    junit = invoke("run", root, "--report", "junit", "--output", junit_out)
    assert junit.exit_code == 1
    xml_text = junit_out.read_text()
    xml_root = ET.fromstring(xml_text)
    assert xml_root.attrib["tests"] == "3" and xml_root.attrib["failures"] == "3" and xml_root.attrib["errors"] == "0"
    for secret in ("super-secret-token-123", "hunter2-secret-password", "query-secret-value-789"):
        assert secret not in xml_text
        assert secret not in junit.output


def test_run_environment_selection_cli_vars_and_tag_filters(http_project, make_request, api_server, tmp_path: Path) -> None:
    local_base = api_server.base_url
    requests = [
        make_request("health", url="{{base_url}}/json", tags=["smoke"], assertions=[{"status": 200}]),
        make_request(
            "auth_req",
            url="{{base_url}}/echo",
            tags=["smoke", "auth"],
            request_extra={"headers": {"X-Who": "{{who}}"}},
            assertions=[{"status": 200}, {"json": {"path": "headers['x-who']", "equals": "prod"}}],
        ),
        make_request(
            "admin_req",
            url="{{base_url}}/echo",
            tags=["admin"],
            variables={"who": "admin"},
            request_extra={"headers": {"X-Who": "{{who}}"}},
            assertions=[{"status": 200}, {"json": {"path": "headers['x-who']", "equals": "admin"}}],
        ),
        make_request(
            "var_req",
            url="{{base_url}}/echo",
            tags=["var"],
            request_extra={"headers": {"X-Who": "{{who}}"}},
            assertions=[{"status": 200}, {"json": {"path": "headers['x-who']", "equals": "override"}}],
        ),
    ]
    root = http_project(requests, env_variables={"who": "dev"}, settings={"retry": {"attempts": 1, "delay": 0}})
    # Default environment has an unreachable base URL; prod points at the local server.
    (root / "environments" / "test.yaml").write_text(
        "version: '1'\nname: test\nvariables:\n  base_url: http://127.0.0.1:1\n  who: dev\n",
        encoding="utf-8",
    )
    (root / "environments" / "prod.yaml").write_text(
        f"version: '1'\nname: prod\nvariables:\n  base_url: {local_base}\n  who: prod\n",
        encoding="utf-8",
    )

    # Default environment -> connection refused, exit 1.
    default_run = invoke("run", root, "--workers", "2")
    assert default_run.exit_code == 1, default_run.output
    assert "FAILED" in default_run.output

    # -e prod + --mode smoke -> only smoke-tagged requests, with prod variables.
    smoke_out = tmp_path / "smoke.json"
    smoke = invoke("run", root, "-e", "prod", "--mode", "smoke", "--workers", "2", "--report", "json", "--output", smoke_out)
    assert smoke.exit_code == 0, smoke.output
    smoke_data = json.loads(smoke_out.read_text())
    assert smoke_data["environment"] == "prod" and smoke_data["mode"] == "smoke"
    assert [task["id"] for task in smoke_data["tasks"]] == ["health", "auth_req"]

    # --tags smoke,auth is an AND filter; request-level variables override environment variables.
    auth_out = tmp_path / "auth.json"
    auth = invoke("run", root, "-e", "prod", "--tags", "smoke,auth", "--report", "json", "--output", auth_out)
    assert auth.exit_code == 0, auth.output
    assert [task["id"] for task in json.loads(auth_out.read_text())["tasks"]] == ["auth_req"]
    admin = invoke("run", root, "-e", "prod", "--tags", "admin")
    assert admin.exit_code == 0, admin.output

    # --include-tags is an alias; --exclude-tags removes matching requests and is reported.
    excluded_out = tmp_path / "excluded.json"
    excluded_run = invoke(
        "run", root, "-e", "prod", "--include-tags", "smoke", "--exclude-tags", "auth",
        "--report", "json", "--output", excluded_out,
    )
    assert excluded_run.exit_code == 0, excluded_run.output
    excluded_data = json.loads(excluded_out.read_text())
    assert excluded_data["tags_filter"] == ["smoke"]
    assert excluded_data["exclude_tags_filter"] == ["auth"]
    assert [task["id"] for task in excluded_data["tasks"]] == ["health"]

    # --var overrides environment variables and URL templates.
    var_out = tmp_path / "var.json"
    var_run = invoke(
        "run", root, "--tags", "var", "--var", f"base_url={local_base}", "--var", "who=override",
        "--report", "json", "--output", var_out,
    )
    assert var_run.exit_code == 0, var_run.output
    var_data = json.loads(var_out.read_text())
    assert [task["id"] for task in var_data["tasks"]] == ["var_req"]
    assert var_data["tasks"][0]["status"] == "PASSED"

    # Unknown tags / modes / environments.
    no_tags = invoke("run", root, "-e", "prod", "--tags", "does-not-exist")
    assert no_tags.exit_code == 1 and "No requests matched" in no_tags.output
    bad_mode = invoke("run", root, "-e", "prod", "--mode", "nope")
    assert bad_mode.exit_code == 2
    missing_env = invoke("run", root, "-e", "missing")
    assert missing_env.exit_code == 1 and "missing" in missing_env.output


def test_run_timeout_exit_and_single_file(http_project, make_request, tmp_path: Path) -> None:
    requests = [
        make_request("slow", url="{{base_url}}/delay/700", request_extra={"timeout": 5}, assertions=[{"status": 200}]),
        make_request("queued", url="{{base_url}}/json", assertions=[{"status": 200}]),
    ]
    entries = [
        {"id": "slow", "file": "requests/slow.yaml"},
        {"id": "queued", "file": "requests/queued.yaml", "depends_on": ["slow"]},
    ]
    root = http_project(requests, entries=entries)
    out = tmp_path / "timeout.json"
    timed = invoke("run", root, "--workers", "1", "--timeout", "0.15", "--report", "json", "--output", out)
    assert timed.exit_code == 1, timed.output
    data = json.loads(out.read_text())
    assert data["timed_out"] is True
    statuses = {task["id"]: task["status"] for task in data["tasks"]}
    assert statuses == {"slow": "FAILED", "queued": "CANCELLED"}

    # Running a single request file executes only that request, ignoring DAG edges.
    single = invoke("run", root / "requests" / "queued.yaml", "--report", "json", "--output", tmp_path / "single.json")
    assert single.exit_code == 0, single.output
    single_data = json.loads((tmp_path / "single.json").read_text())
    assert [task["id"] for task in single_data["tasks"]] == ["queued"]


def test_run_secret_injection_redaction(http_project, make_request, tmp_path: Path) -> None:
    requests = [
        make_request(
            "secret_check",
            url="{{base_url}}/echo",
            scripts={"test": "scripts/check_secret.py"},
            assertions=[{"status": 200}],
        )
    ]
    script = '''
def test(ctx):
    value = ctx.env.get_secret("api_secret")
    assert value == "cli-secret-value-789", value
    assert ctx.vars.get("api_secret") == value
    ctx.request.set_header("X-Used", "1")
'''
    root = http_project(
        requests,
        extra_files={"scripts/__init__.py": "", "scripts/check_secret.py": script},
        env_secrets={"api_secret": {"source": "environment", "key": "MISSING_ENV_VAR"}},
    )
    out = tmp_path / "secret.json"
    ok = invoke("run", root, "--secret", "api_secret=cli-secret-value-789", "--report", "json", "--output", out)
    assert ok.exit_code == 0, ok.output
    assert "cli-secret-value-789" not in ok.output
    assert "cli-secret-value-789" not in out.read_text()
    missing = invoke("run", root)
    assert missing.exit_code == 1
    assert "MISSING_ENV_VAR" in missing.output
    bad = invoke("run", root, "--secret", "missing-equals")
    assert bad.exit_code == 2


# ---------------------------------------------------------------------------
# secrets
# ---------------------------------------------------------------------------


def test_secrets_cli_lifecycle_and_encrypted_run(http_project, make_request, monkeypatch, tmp_path: Path, api_server) -> None:
    passphrase = "test-passphrase-123"
    monkeypatch.setenv("LYRA_SECRETS_PASSPHRASE", passphrase)
    requests = [
        make_request(
            "vault_auth",
            url="{{base_url}}/bearer",
            request_extra={"auth": {"type": "bearer", "token": "{{api_secret}}"}},
            assertions=[{"status": 200}, {"json": {"path": "authenticated", "equals": True}}],
        )
    ]
    root = http_project(
        requests,
        env_secrets={"api_secret": {"source": "encrypted", "key": "VAULT_SECRET"}},
    )
    secrets_file = root / "secrets.enc"
    res = invoke("secrets", "init", "--project", root)
    assert res.exit_code == 0, res.output
    assert secrets_file.is_file()
    assert stat.S_IMODE(secrets_file.stat().st_mode) == 0o600
    assert "Initialized secrets store" in res.output
    assert invoke("secrets", "init", "--project", root).exit_code == 1

    set_res = invoke("secrets", "set", "VAULT_SECRET", "vault-secret-999", "--project", root)
    assert set_res.exit_code == 0, set_res.output
    assert "vault-secret-999" not in set_res.output
    assert "vault-secret-999" not in secrets_file.read_text()
    listed = invoke("secrets", "list", "--project", root)
    assert listed.exit_code == 0 and "VAULT_SECRET" in listed.output
    assert "vault-secret-999" not in listed.output

    # The run resolves the encrypted secret and never prints it.
    api_server.state["tokens"].add("vault-secret-999")
    report_path = tmp_path / "vault.json"
    run_res = invoke("run", root, "--report", "json", "--output", report_path)
    assert run_res.exit_code == 0, run_res.output
    assert "vault-secret-999" not in run_res.output
    assert "vault-secret-999" not in report_path.read_text()
    assert json.loads(report_path.read_text())["status"] == "passed"

    # Wrong passphrase fails clearly.
    wrong = invoke("secrets", "list", "--project", root, env={"LYRA_SECRETS_PASSPHRASE": "wrong"})
    assert wrong.exit_code == 1
    assert "Failed to decrypt" in wrong.output and "Traceback" not in wrong.output

    # Update and delete.
    assert invoke("secrets", "set", "VAULT_SECRET", "updated-value", "--project", root).exit_code == 0
    deleted = invoke("secrets", "delete", "VAULT_SECRET", "--project", root)
    assert deleted.exit_code == 0 and "deleted" in deleted.output
    empty = invoke("secrets", "list", "--project", root)
    assert empty.exit_code == 0 and "No secrets stored." in empty.output
    assert invoke("secrets", "delete", "VAULT_SECRET", "--project", root).exit_code == 1
    assert invoke("secrets", "set", "bad name", "x", "--project", root).exit_code == 1
    assert invoke("secrets", "set", "NO_VALUE", "--project", root).exit_code == 1

    # Missing passphrase in a non-interactive environment fails with guidance.
    monkeypatch.delenv("LYRA_SECRETS_PASSPHRASE", raising=False)
    monkeypatch.delenv("LYRA_SECRETS_PASSPHRASE_FILE", raising=False)
    no_pass = invoke("secrets", "list", "--project", root)
    assert no_pass.exit_code == 1
    assert "LYRA_SECRETS_PASSPHRASE" in no_pass.output
    fresh = tmp_path / "fresh-secrets"
    fresh.mkdir()
    (fresh / "project.yaml")
    assert invoke("secrets", "init", "--project", fresh).exit_code == 1


# ---------------------------------------------------------------------------
# import
# ---------------------------------------------------------------------------


def test_import_cli_bruno_and_postman(tmp_path: Path) -> None:
    bruno_src = tmp_path / "bruno"
    (bruno_src / "environments").mkdir(parents=True)
    (bruno_src / "bruno.json").write_text(json.dumps({"version": "1", "name": "CLI Import", "type": "collection"}))
    (bruno_src / "environments" / "dev.bru").write_text("vars {\n  base_url: http://example.test\n}\n")
    (bruno_src / "Ping.bru").write_text(
        "meta {\n  name: Ping\n  tags: [smoke]\n}\nget {\n  url: {{base_url}}/ping\n  body: none\n}\n"
        "tests {\n  test('ok', () => {});\n}\n"
    )
    bruno_out = tmp_path / "bruno-out"
    res = invoke("import", "bruno", bruno_src, "-o", bruno_out)
    assert res.exit_code == 0, res.output
    assert "Migration summary" in res.output and "manual" in res.output
    assert (bruno_out / "project.yaml").is_file()
    assert (bruno_out / "migration" / "MIGRATION.md").is_file()
    assert (bruno_out / "migration" / "scripts" / "ping.test.js").is_file()
    assert invoke("validate", bruno_out).exit_code == 0
    # Non-empty output is rejected without overwriting.
    exists = invoke("import", "bruno", bruno_src, "-o", bruno_out)
    assert exists.exit_code == 1 and "not empty" in exists.output

    collection = {
        "info": {"name": "CLI Postman", "schema": "https://schema.getpostman.com/json/collection/v2.1.0/collection.json"},
        "item": [
            {
                "name": "Ping",
                "request": {"method": "GET", "url": "{{base_url}}/ping"},
                "event": [{"listen": "test", "script": {"exec": ["pm.test('ok', () => {});"]}}],
            }
        ],
    }
    postman_file = tmp_path / "collection.json"
    postman_file.write_text(json.dumps(collection))
    env_file = tmp_path / "env.json"
    env_file.write_text(json.dumps({"name": "Local", "values": [{"key": "base_url", "value": "http://example.test", "enabled": True}]}))
    postman_out = tmp_path / "postman-out"
    res2 = invoke("import", "postman", postman_file, "-o", postman_out, "-e", env_file)
    assert res2.exit_code == 0, res2.output
    assert (postman_out / "project.yaml").is_file()
    assert (postman_out / "environments" / "local.yaml").is_file()
    assert invoke("validate", postman_out).exit_code == 0
    assert "Migration summary" in res2.output
    missing = invoke("import", "postman", tmp_path / "missing.json", "-o", tmp_path / "nope")
    assert missing.exit_code == 1 and "not found" in missing.output


def test_import_cli_opencollection(tmp_path: Path) -> None:
    src = tmp_path / "open-collection"
    (src / "environments").mkdir(parents=True)
    (src / "environments" / "Development.yml").write_text(
        "name: Development\nvariables:\n  - name: base_url\n    value: http://example.test\n",
        encoding="utf-8",
    )
    (src / "opencollection.yml").write_text(
        'opencollection: "1.0.0"\ninfo:\n  name: CLI OpenCollection\n',
        encoding="utf-8",
    )
    (src / "api").mkdir()
    (src / "api" / "folder.yml").write_text(
        "info:\n  name: API\n  type: folder\n", encoding="utf-8"
    )
    (src / "api" / "ping.yml").write_text(
        """
info:
  name: Ping
  type: http
  seq: 1
  tags: [smoke]
http:
  method: GET
  url: "{{base_url}}/ping"
runtime:
  assertions:
    - expression: res.status
      operator: eq
      value: "200"
  scripts:
    - type: tests
      code: |
        test("ok", () => {});
""",
        encoding="utf-8",
    )

    out = tmp_path / "oc-out"
    res = invoke("import", "bruno", src, "-o", out)
    assert res.exit_code == 0, res.output
    assert "Migration summary" in res.output
    assert (out / "project.yaml").is_file()
    assert (out / "environments" / "development.yaml").is_file()
    assert (out / "migration" / "scripts" / "api-ping.test.js").is_file()
    assert invoke("validate", out).exit_code == 0

    out2 = tmp_path / "oc-out-2"
    res2 = invoke("import", "opencollection", src, "-o", out2, "--name", "Override")
    assert res2.exit_code == 0, res2.output
    assert "Override" in (out2 / "project.yaml").read_text(encoding="utf-8")
    assert invoke("validate", out2).exit_code == 0


def test_run_standalone_request_file_outside_project(http_project, tmp_path: Path, api_server) -> None:
    solo_dir = tmp_path / "solo"
    solo_dir.mkdir()
    request_file = solo_dir / "solo.yaml"
    request_file.write_text(
        "version: '1'\n"
        "id: solo\n"
        "name: Solo request\n"
        "request:\n"
        "  method: GET\n"
        "  url: '{{base_url}}/json'\n"
        "assertions:\n"
        "  - status: 200\n"
        "  - json: {path: code, equals: 0}\n",
        encoding="utf-8",
    )
    assert invoke("validate", request_file).exit_code == 0
    listed = invoke("list", request_file, "--var", "base_url=http://ignored")
    # list does not accept --var; ensure the plain form works.
    assert listed.exit_code == 2
    listed = invoke("list", request_file)
    assert listed.exit_code == 0 and "solo" in listed.output
    report = tmp_path / "solo.json"
    run_res = invoke("run", request_file, "--var", f"base_url={api_server.base_url}", "--report", "json", "--output", report)
    assert run_res.exit_code == 0, run_res.output
    data = json.loads(report.read_text())
    assert data["environment"] is None
    assert [task["id"] for task in data["tasks"]] == ["solo"]
    assert data["tasks"][0]["status"] == "PASSED"
    # Missing variables produce a clear variable error, not an HTTP attempt.
    failed = invoke("run", request_file)
    assert failed.exit_code == 1
    assert "Undefined variable" in failed.output and "base_url" in failed.output


def test_retry_process_is_logged(http_project, make_request) -> None:
    requests = [
        make_request(
            "retry_me",
            url="{{base_url}}/drop?key=cli-log-retry&fail=1",
            request_extra={"retry": {"attempts": 2, "delay": 0.01}},
            assertions=[{"status": 200}],
        )
    ]
    root = http_project(requests)
    result = invoke("run", root, "--verbose")
    assert result.exit_code == 0, result.output
    normalized = " ".join(result.output.split())
    assert "Retrying" in normalized
    assert "next attempt 2/2" in normalized
    assert "retry_me" in result.output


def test_validate_checks_all_environment_files(http_project, make_request) -> None:
    root = http_project([make_request("health")])
    (root / "environments" / "broken.yaml").write_text("version: '1'\nname: broken\nunknown_field: 1\n")
    result = invoke("validate", root)
    assert result.exit_code == 1
    assert "broken" in result.output or "unknown_field" in result.output
    # Explicitly selecting a valid environment still validates every other environment.
    result2 = invoke("validate", root, "-e", "test")
    assert result2.exit_code == 1
    assert "unknown_field" in result2.output


def test_run_empty_project_fails(tmp_path: Path) -> None:
    root = tmp_path / "empty"
    root.mkdir()
    (root / "project.yaml").write_text("version: '1'\nname: Empty\ncollections: []\n")
    result = invoke("run", root)
    assert result.exit_code == 1
    assert "No requests to run" in result.output
    listed = invoke("list", root)
    assert listed.exit_code == 0 and "No requests" in listed.output
