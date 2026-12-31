from __future__ import annotations

from pathlib import Path

import pytest
from lyra.config import load_environment_config
from lyra.core.exceptions import UndefinedVariableError, VariableCycleError, VariableError
from lyra.core.variables import VariablesAccessor
from lyra.utils.redaction import Redactor
from lyra.variables.environment import build_environment_values, parse_dotenv_text
from lyra.variables.manager import Scope, VariableManager


def test_five_scope_priority_and_origin() -> None:
    manager = VariableManager()
    manager.set("x", "global", scope=Scope.GLOBAL, origin="project")
    manager.set("x", "env", scope=Scope.ENVIRONMENT, origin="environment")
    manager.set("x", "collection", scope=Scope.COLLECTION, origin="collection")
    manager.set("x", "runtime", scope=Scope.RUNTIME, origin="runtime")
    manager.set("x", "request", scope=Scope.REQUEST, origin="request")
    assert manager.get("x") == "request"
    assert manager.origin("x") == "request"
    assert manager.scope_of("x") is Scope.REQUEST
    assert manager.get("x", scope=Scope.RUNTIME) == "runtime"
    assert manager.get("x", scope=Scope.GLOBAL) == "global"
    manager.delete("x", scope=Scope.REQUEST)
    assert manager.get("x") == "runtime"
    manager.delete("x", scope=Scope.RUNTIME)
    assert manager.get("x") == "collection"
    manager.delete("x", scope=Scope.COLLECTION)
    assert manager.get("x") == "env"
    manager.delete("x", scope=Scope.ENVIRONMENT)
    assert manager.get("x") == "global"
    assert manager.origin("x") == "project"


def test_nested_references_and_native_types() -> None:
    manager = VariableManager()
    manager.set("host", "https://example.test", scope=Scope.GLOBAL)
    manager.set("base_url", "{{host}}/api", scope=Scope.ENVIRONMENT)
    manager.set("login_url", "{{base_url}}/login", scope=Scope.COLLECTION)
    assert manager.get("login_url") == "https://example.test/api/login"
    manager.set("port", 8080)
    manager.set("payload", {"port": "{{port}}", "flag": True, "items": ["{{host}}/x"]})
    assert manager.get("port") == 8080
    assert manager.get("payload") == {"port": 8080, "flag": True, "items": ["https://example.test/x"]}
    assert manager.render({"a": "{{port}}", "b": "p={{port}}"}) == {"a": 8080, "b": "p=8080"}


def test_cyclic_and_deep_references_are_detected() -> None:
    manager = VariableManager()
    manager.set("a", "{{b}}")
    manager.set("b", "{{a}}")
    with pytest.raises(VariableCycleError) as excinfo:
        manager.get("a")
    assert "a -> b -> a" in str(excinfo.value)
    manager.set("self", "{{self}}")
    with pytest.raises(VariableCycleError):
        manager.render("{{self}}")


def test_undefined_variable_and_defaults() -> None:
    manager = VariableManager()
    with pytest.raises(UndefinedVariableError, match="missing"):
        manager.get("missing")
    with pytest.raises(UndefinedVariableError, match="parent"):
        manager.set("parent", "{{child}}")
        manager.get("parent")
    assert manager.get("missing", "fallback") == "fallback"
    assert manager.render("x") == "x"
    assert not manager.has("missing")


def test_sensitive_variables_are_registered_for_redaction() -> None:
    redactor = Redactor()
    manager = VariableManager(redactor=redactor)
    manager.set("api_secret", "super-secret-value", scope=Scope.ENVIRONMENT, sensitive=True)
    manager.set("auth_header", "Bearer {{api_secret}}")
    assert manager.get("api_secret") == "super-secret-value"
    assert redactor.redact_text("token=super-secret-value") == "token=***"
    rendered = manager.get("auth_header")
    assert rendered == "Bearer super-secret-value"
    assert "super-secret-value" not in redactor.redact_text(rendered)
    assert "***" in redactor.redact_text(rendered)


def test_accessor_defaults_to_runtime_and_supports_explicit_scope() -> None:
    manager = VariableManager()
    accessor = VariablesAccessor(manager)
    manager.set("base", "http://example.test")
    accessor.set("token", "abc")
    assert manager.get("token", scope=Scope.RUNTIME) == "abc"
    assert accessor.origin("token") == "script"
    accessor.set("token", "override", scope="request")
    assert accessor.get("token") == "override"
    assert accessor.scope_of("token") == "request"
    accessor.set("password", "hunter2")
    assert manager.get("password", scope=Scope.RUNTIME) == "hunter2"
    assert accessor.get("nope") is None
    assert accessor.get("nope", "d") == "d"
    assert accessor.delete("token") is True  # runtime default; request layer remains
    assert accessor.get("token") == "override"
    assert accessor.delete("token", scope="request") is True
    assert accessor.has("token") is False
    with pytest.raises(VariableError):
        accessor.set("x", 1, scope="bogus")


def test_describe_never_exposes_values() -> None:
    manager = VariableManager()
    manager.set("api_secret", "top-secret", scope=Scope.ENVIRONMENT, sensitive=True)
    rows = manager.describe()
    assert rows == [
        {"name": "api_secret", "scope": "environment", "origin": "runtime", "sensitive": True}
    ]
    assert "top-secret" not in repr(rows)


def test_dotenv_parser() -> None:
    parsed = parse_dotenv_text(
        """
        # comment
        BASE_URL=https://example.test
        export SIMPLE=value
        QUOTED="hello world" # trailing comment
        SINGLE='literal # not comment'
        EMPTY=
        INLINE=abc # comment
        """
    )
    assert parsed == {
        "BASE_URL": "https://example.test",
        "SIMPLE": "value",
        "QUOTED": "hello world",
        "SINGLE": "literal # not comment",
        "EMPTY": "",
        "INLINE": "abc",
    }


def test_dotenv_double_quote_escapes_are_decoded_once() -> None:
    parsed = parse_dotenv_text(
        r'''
        NEWLINE="a\nb"
        TAB="a\tb"
        QUOTE="say \"hi\""
        BACKSLASH="C:\\Users\\name"
        ESCAPED_N="\\n"
        UNKNOWN="a\qb"
        '''
    )
    assert parsed["NEWLINE"] == "a\nb"
    assert parsed["TAB"] == "a\tb"
    assert parsed["QUOTE"] == 'say "hi"'
    assert parsed["BACKSLASH"] == "C:\\Users\\name"
    assert parsed["ESCAPED_N"] == "\\n"
    assert parsed["UNKNOWN"] == "a\\qb"


def test_environment_precedence_and_injection(tmp_path: Path) -> None:
    env_file = tmp_path / "env.yaml"
    env_file.write_text(
        """
name: dev
variables:
  yaml_var: from_yaml
  shared: yaml
inject_env:
  OS_ONLY: OS_ONLY
  injected_name: OS_RENAMED
""",
        encoding="utf-8",
    )
    config = load_environment_config(env_file)
    values = build_environment_values(
        config,
        dotenv={"shared": "dotenv", "OS_ONLY": "dotenv_os", "dotenv_only": "d"},
        process_env={"OS_ONLY": "from_process", "OS_RENAMED": "renamed_value"},
    )
    mapping = {item.name: item.value for item in values}
    assert mapping["shared"] == "yaml"
    assert mapping["yaml_var"] == "from_yaml"
    assert mapping["OS_ONLY"] == "from_process"
    assert mapping["injected_name"] == "renamed_value"
    assert mapping["dotenv_only"] == "d"
    origins = {item.name: item.origin for item in values}
    assert origins["OS_ONLY"] == "environment:os:OS_ONLY"
    assert origins["shared"] == "environment:yaml"


def test_environment_config_rejects_unknown_fields(tmp_path: Path) -> None:
    from lyra.core.exceptions import ConfigError

    env_file = tmp_path / "env.yaml"
    env_file.write_text("name: dev\nbogus: 1\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="bogus"):
        load_environment_config(env_file)


def test_env_accessor_does_not_swallow_nested_undefined_errors(tmp_path: Path) -> None:
    from lyra.core.secrets import EnvironmentAccessor, SecretManager

    redactor = Redactor()
    manager = VariableManager(redactor=redactor)
    manager.set("outer", "{{missing_inner}}", scope=Scope.ENVIRONMENT)
    manager.set("simple", "ok", scope=Scope.ENVIRONMENT)
    secrets = SecretManager.load(root=tmp_path, redactor=redactor, process_env={}, dotenv={})
    env = EnvironmentAccessor(manager, secrets)
    assert env.get("simple") == "ok"
    assert env.get("absent") is None
    assert env.get("absent", "default") == "default"
    with pytest.raises(UndefinedVariableError, match="missing_inner"):
        env.get("outer")
