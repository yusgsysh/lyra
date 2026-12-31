from __future__ import annotations

from pathlib import Path

import pytest
from lyra.config import (
    EnvironmentConfig,
    RequestConfig,
    Settings,
    load_project_config,
    load_request_config,
)
from lyra.core.collection import DependencySpec, TaskSpec
from lyra.core.exceptions import ConfigError, NoTasksSelectedError
from lyra.core.project import (
    load_project,
    required_tags,
    select_tasks,
    validate_project,
)
from lyra.utils.paths import load_yaml


def _request(**overrides):
    data = {
        "version": "1",
        "id": "login",
        "name": "Login",
        "request": {"method": "POST", "url": "{{base_url}}/login"},
    }
    data.update(overrides)
    return data


def test_request_schema_shorthand_and_explicit_bodies() -> None:
    cfg = RequestConfig.model_validate(
        _request(
            request={
                "method": "post",
                "url": "http://example.test/x",
                "headers": {"X-Count": 2, "X-Flag": True},
                "body": {"username": "{{username}}", "password": "{{password}}"},
                "timeout": 12,
            }
        )
    )
    assert cfg.request.method == "POST"
    assert cfg.request.body is not None and cfg.request.body.json_ == {
        "username": "{{username}}",
        "password": "{{password}}",
    }
    assert cfg.request.headers == {"X-Count": "2", "X-Flag": "true"}
    assert cfg.request.timeout == 12
    form_cfg = RequestConfig.model_validate(
        _request(
            request={
                "method": "POST",
                "url": "http://example.test/form",
                "body": {"form": {"a": 1, "tags": ["x", "y"]}},
            }
        )
    )
    assert form_cfg.request.body.form == {"a": "1", "tags": ["x", "y"]}
    raw_cfg = RequestConfig.model_validate(
        _request(
            request={
                "method": "POST",
                "url": "http://example.test/raw",
                "body": {"raw": "hello", "content_type": "text/custom"},
            }
        )
    )
    assert raw_cfg.request.body.raw == "hello"
    assert raw_cfg.request.body.content_type == "text/custom"


def test_unknown_fields_and_bad_versions_are_clear(tmp_path: Path) -> None:
    with pytest.raises(Exception) as excinfo:
        RequestConfig.model_validate(_request(unknown_field=1))
    assert "unknown_field" in str(excinfo.value)
    bad = tmp_path / "req.yaml"
    bad.write_text("version: '2'\nid: x\nname: X\nrequest:\n  method: GET\n  url: http://x\n")
    with pytest.raises(ConfigError) as excinfo2:
        load_request_config(bad)
    assert "version" in str(excinfo2.value)
    assert "req.yaml" in str(excinfo2.value)


def test_yaml_duplicate_keys_are_rejected(tmp_path: Path) -> None:
    path = tmp_path / "dup.yaml"
    path.write_text("a: 1\na: 2\n")
    with pytest.raises(ConfigError, match="duplicate key"):
        load_yaml(path)


def test_yaml_unhashable_mapping_keys_are_rejected(tmp_path: Path) -> None:
    path = tmp_path / "unhashable.yaml"
    path.write_text("a: 1\n[1, 2]: value\n")
    with pytest.raises(ConfigError, match="unhashable"):
        load_yaml(path)


def test_timeout_values_must_be_finite_and_positive() -> None:
    for value in (-1, 0, float("nan"), float("inf")):
        with pytest.raises(Exception, match="timeout"):
            Settings.model_validate({"timeout": value})
        with pytest.raises(Exception, match="timeout"):
            RequestConfig.model_validate(
                _request(request={"method": "GET", "url": "http://example.test", "timeout": value})
            )
    with pytest.raises(Exception, match="timeout values must be numbers"):
        Settings.model_validate({"timeout": {"read": True}})
    with pytest.raises(Exception):
        Settings.model_validate({"timeout": {"read": float("inf")}})
    with pytest.raises(Exception, match="workers must be an integer"):
        Settings.model_validate({"workers": True})
    with pytest.raises(Exception, match="attempts must be an integer"):
        Settings.model_validate({"retry": {"attempts": True}})


def test_reserved_extract_target_rejected() -> None:
    with pytest.raises(Exception, match="reserved"):
        RequestConfig.model_validate(_request(extract={"tasks.other.value": "status"}))


def test_validate_checks_default_environment_and_ca_bundle_paths(tmp_path: Path) -> None:
    (tmp_path / "project.yaml").write_text(
        """
version: "1"
name: Checked
environments:
  default: missing
collections:
  - name: Main
    file: collections/main.yaml
""",
        encoding="utf-8",
    )
    (tmp_path / "environments").mkdir()
    (tmp_path / "environments" / "test.yaml").write_text("name: test\n", encoding="utf-8")
    (tmp_path / "collections").mkdir()
    (tmp_path / "collections" / "main.yaml").write_text(
        "version: '1'\nname: Main\nrequests:\n  - id: ping\n    file: requests/ping.yaml\n",
        encoding="utf-8",
    )
    (tmp_path / "requests").mkdir()
    ping = tmp_path / "requests" / "ping.yaml"
    ping.write_text(
        """
version: "1"
id: ping
name: Ping
request:
  method: GET
  url: http://example.test/ping
""",
        encoding="utf-8",
    )
    with pytest.raises(ConfigError, match="missing"):
        validate_project(tmp_path, env_name="test")

    (tmp_path / "project.yaml").write_text(
        """
version: "1"
name: Checked
environments:
  default: test
collections:
  - name: Main
    file: collections/main.yaml
""",
        encoding="utf-8",
    )
    assert validate_project(tmp_path, env_name="test").environment == "test"

    ping.write_text(
        """
version: "1"
id: ping
name: Ping
request:
  method: GET
  url: "https://example.test/ping"
  verify_tls: certs/missing.pem
""",
        encoding="utf-8",
    )
    with pytest.raises(ConfigError, match="CA bundle"):
        validate_project(tmp_path, env_name="test")

    (tmp_path / "certs").mkdir()
    (tmp_path / "certs" / "ca.pem").write_text("dummy", encoding="utf-8")
    ping.write_text(
        """
version: "1"
id: ping
name: Ping
request:
  method: GET
  url: "https://example.test/ping"
  verify_tls: certs/ca.pem
""",
        encoding="utf-8",
    )
    assert validate_project(tmp_path, env_name="test").requests == 1

    (tmp_path / "project.yaml").write_text(
        """
version: "1"
name: Checked
settings:
  verify_tls: certs/missing-project.pem
environments:
  default: test
collections:
  - name: Main
    file: collections/main.yaml
""",
        encoding="utf-8",
    )
    with pytest.raises(ConfigError, match="CA bundle"):
        validate_project(tmp_path, env_name="test")


def test_assertions_schema_requires_exactly_one_operator() -> None:
    cfg = RequestConfig.model_validate(
        _request(
            assertions=[
                {"status": 200},
                {"json": {"path": "code", "equals": 0}},
                {"json": {"path": "data.id", "exists": True}},
                {"json": {"path": "data.flag", "equals": None}},
                {"json": {"path": "items", "in": [1, 2]}},
                {"header": {"name": "Content-Type", "contains": "application/json"}},
                {"response_time": {"less_than": 500}},
            ]
        )
    )
    assert len(cfg.assertions) == 7
    assert cfg.assertions[3].json_.model_fields_set == frozenset({"path", "equals"})
    assert cfg.assertions[4].json_.in_ == [1, 2]
    with pytest.raises(Exception):
        RequestConfig.model_validate(_request(assertions=[{"json": {"path": "a"}}]))
    with pytest.raises(Exception):
        RequestConfig.model_validate(
            _request(assertions=[{"json": {"path": "a", "equals": 1, "exists": True}}])
        )
    with pytest.raises(Exception):
        RequestConfig.model_validate(_request(assertions=[{"status": 99}]))
    with pytest.raises(Exception):
        RequestConfig.model_validate(_request(assertions=[{"json": {"path": "a", "matches": "["}}]))


def test_ignore_ssl_errors_defaults_off_and_maps_to_verify_tls() -> None:
    settings = Settings()
    assert settings.ignore_ssl_errors is False
    assert settings.verify_tls is True

    insecure = Settings.model_validate({"ignore_ssl_errors": True})
    assert insecure.ignore_ssl_errors is True
    assert insecure.verify_tls is False

    with pytest.raises(Exception, match="cannot be combined"):
        Settings.model_validate({"ignore_ssl_errors": True, "verify_tls": True})
    with pytest.raises(Exception, match="cannot be combined"):
        Settings.model_validate({"ignore_ssl_errors": False, "verify_tls": False})
    with pytest.raises(Exception, match="must be a boolean"):
        Settings.model_validate({"ignore_ssl_errors": "yes"})

    inherited = RequestConfig.model_validate(_request())
    assert inherited.request.ignore_ssl_errors is None
    assert inherited.request.verify_tls is None

    request = RequestConfig.model_validate(
        _request(request={"method": "GET", "url": "https://example.test", "ignore_ssl_errors": True})
    )
    assert request.request.ignore_ssl_errors is True
    assert request.request.verify_tls is False

    enforced = RequestConfig.model_validate(
        _request(request={"method": "GET", "url": "https://example.test", "ignore_ssl_errors": False})
    )
    assert enforced.request.ignore_ssl_errors is False
    assert enforced.request.verify_tls is True

    with pytest.raises(Exception, match="cannot be combined"):
        RequestConfig.model_validate(
            _request(
                request={
                    "method": "GET",
                    "url": "https://example.test",
                    "ignore_ssl_errors": True,
                    "verify_tls": "certs/ca.pem",
                }
            )
        )


def test_config_is_frozen() -> None:
    cfg = RequestConfig.model_validate(_request())
    with pytest.raises(Exception):
        cfg.name = "Changed"  # type: ignore[misc]
    settings = Settings.model_validate({"timeout": {"read": 10}, "retry": {"attempts": 2, "delay": 0.1}})
    assert settings.timeout.read == 10
    with pytest.raises(Exception):
        settings.workers = 99  # type: ignore[misc]


def test_project_example_config_loads(tmp_path: Path) -> None:
    (tmp_path / "project.yaml").write_text(
        """
version: "1"
name: Example API Tests
settings:
  timeout: 30
  retry:
    attempts: 3
    delay: 1
variables:
  base_url: https://api.example.com
environments:
  default: development
collections: []
""",
        encoding="utf-8",
    )
    config = load_project_config(tmp_path / "project.yaml")
    assert config.settings.retry.attempts == 3
    assert config.variables["base_url"] == "https://api.example.com"
    assert config.environments.default == "development"


def test_project_loader_env_dotenv_injection_and_cli_vars(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "project.yaml").write_text(
        """
version: "1"
name: Demo
variables:
  global_only: global
environments:
  default: dev
collections:
  - name: Main
    file: collections/main.yaml
""",
        encoding="utf-8",
    )
    (tmp_path / "environments").mkdir()
    (tmp_path / "environments" / "dev.yaml").write_text(
        """
name: dev
variables:
  base_url: http://yaml.test
inject_env: [OS_VAR]
""",
        encoding="utf-8",
    )
    (tmp_path / ".env").write_text("DOTENV_VAR=from_dotenv\nOS_VAR=from_dotenv_os\n")
    monkeypatch.setenv("OS_VAR", "from_process")
    (tmp_path / "collections").mkdir()
    (tmp_path / "collections" / "main.yaml").write_text(
        """
version: "1"
name: Main
variables:
  col: value
requests:
  - id: ping
    file: requests/ping.yaml
    tags: [Smoke]
    depends_on: []
""",
        encoding="utf-8",
    )
    (tmp_path / "requests").mkdir()
    (tmp_path / "requests" / "ping.yaml").write_text(
        """
version: "1"
id: ping
name: Ping
request:
  method: GET
  url: "{{base_url}}/ping"
""",
        encoding="utf-8",
    )
    loaded = load_project(tmp_path)
    assert loaded.environment_name == "dev"
    assert loaded.tasks[0].tags == ["smoke"]
    assert loaded.environment_entries["DOTENV_VAR"].value == "from_dotenv"
    assert loaded.environment_entries["OS_VAR"].value == "from_process"
    assert loaded.environment_entries["OS_VAR"].origin == "environment:os:OS_VAR"
    assert loaded.environment_entries["base_url"].value == "http://yaml.test"
    summary = validate_project(tmp_path)
    assert summary.requests == 1
    assert summary.environments == ["dev"]


def _task(task_id: str, tags: list[str], deps: list[str] | None = None) -> TaskSpec:
    req = RequestConfig.model_validate(_request(id=task_id, name=task_id))
    return TaskSpec(
        task_id=task_id,
        request=req,
        collection_name="c",
        tags=tags,
        depends_on=[DependencySpec(id=d) for d in (deps or [])],
    )


def test_modes_and_tags_are_pure_filters_with_dependency_closure() -> None:
    tasks = [
        _task("health", ["smoke"]),
        _task("login", ["smoke", "auth"]),
        _task("profile", ["smoke", "auth"], deps=["login"]),
        _task("setup", ["setup"]),
        _task("admin", ["admin"], deps=["setup"]),
    ]
    assert required_tags("smoke", None) == ["smoke"]
    assert required_tags("full", None) == []
    assert required_tags("smoke", "auth") == ["smoke", "auth"]
    assert required_tags(None, "Smoke, Auth,smoke") == ["smoke", "auth"]
    with pytest.raises(ConfigError):
        required_tags("bogus", None)
    assert [t.task_id for t in select_tasks(tasks, mode="smoke")] == ["health", "login", "profile"]
    assert [t.task_id for t in select_tasks(tasks, tags="smoke,auth")] == ["login", "profile"]
    # Selecting a tagged task pulls in its untagged dependency automatically.
    assert [t.task_id for t in select_tasks(tasks, tags="admin")] == ["setup", "admin"]
    assert [t.task_id for t in select_tasks(tasks, mode="full")] == [t.task_id for t in tasks]
    with pytest.raises(NoTasksSelectedError):
        select_tasks(tasks, tags="does-not-exist")

    # Exclude filters are hard exclusions and apply to dependency closure too.
    assert [t.task_id for t in select_tasks(tasks, mode="smoke", exclude_tags="auth")] == ["health"]
    assert [t.task_id for t in select_tasks(tasks, exclude_tags="setup")] == [
        "health",
        "login",
        "profile",
    ]
    assert [t.task_id for t in select_tasks(tasks, exclude_tags="smoke")] == ["setup", "admin"]
    assert [t.task_id for t in select_tasks(tasks, exclude_tags="none")] == [t.task_id for t in tasks]
    assert [t.task_id for t in select_tasks(tasks, exclude_tags="auth,admin")] == ["health", "setup"]
    with pytest.raises(NoTasksSelectedError, match="exclude"):
        select_tasks(tasks, tags="admin", exclude_tags="setup")


def test_environment_inject_env_mapping_form() -> None:
    cfg = EnvironmentConfig.model_validate({"name": "x", "inject_env": {"local": "REMOTE"}})
    assert cfg.inject_env == {"local": "REMOTE"}


def test_script_refs_optional_assertions_and_sensitive_fields_schema() -> None:
    cfg = RequestConfig.model_validate(
        _request(
            scripts={
                "pre_request": "scripts/a.py",
                "post_response": {"path": "scripts/b.py", "optional": True},
                "test": {"file": "scripts/c.py", "optional": True},
            },
            allow_no_assertions=True,
            sensitive_fields=["CustomField", "CustomField", " other "],
            request={
                "method": "GET",
                "url": "http://example.test/x",
                "trust_env": True,
                "max_upload_bytes": 2048,
            },
        )
    )
    assert cfg.scripts.pre_request is not None
    assert cfg.scripts.pre_request.path == "scripts/a.py"
    assert cfg.scripts.pre_request.optional is False
    assert cfg.scripts.post_response.path == "scripts/b.py"
    assert cfg.scripts.post_response.optional is True
    assert cfg.scripts.test.path == "scripts/c.py"
    assert cfg.allow_no_assertions is True
    assert cfg.sensitive_fields == ["CustomField", "other"]
    assert cfg.request.trust_env is True
    assert cfg.request.max_upload_bytes == 2048

    default_cfg = RequestConfig.model_validate(_request())
    assert default_cfg.allow_no_assertions is False
    assert default_cfg.scripts.pre_request is None
    settings = Settings.model_validate({})
    assert settings.trust_env is False
    assert settings.max_upload_bytes == 100 * 1024 * 1024
    with pytest.raises(Exception):
        RequestConfig.model_validate(_request(sensitive_fields=[""]))
    with pytest.raises(Exception):
        Settings.model_validate({"max_upload_bytes": 0})
    with pytest.raises(Exception):
        Settings.model_validate({"max_upload_bytes": True})
