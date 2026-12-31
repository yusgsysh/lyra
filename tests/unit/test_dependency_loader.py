from __future__ import annotations

import sys
from pathlib import Path

import pytest
from lyra.core.collection import DependencySpec
from lyra.core.exceptions import (
    CycleError,
    DependencyError,
    MissingDependencyError,
    ScriptLoadError,
)
from lyra.engine.dependency import DependencyGraph, validate_dependencies
from lyra.scripting.loader import ScriptLoader


def test_graph_topological_order_is_deterministic() -> None:
    graph = DependencyGraph(
        ["a", "b", "c", "d", "e"],
        {
            "a": [],
            "b": [],
            "c": [DependencySpec("a"), DependencySpec("b")],
            "d": [DependencySpec("c")],
            "e": [DependencySpec("b")],
        },
    )
    assert graph.order == ["a", "b", "c", "d", "e"]
    assert graph.dependents["a"] == ["c"]
    assert graph.dependents["b"] == ["c", "e"]
    assert graph.indegree["c"] == 2


def test_large_graph_topological_order_uses_heap_and_keeps_config_order() -> None:
    ids = [f"task_{index:04d}" for index in range(1500)]
    deps = {
        task_id: ([DependencySpec(ids[index - 1])] if index else [])
        for index, task_id in enumerate(ids)
    }
    graph = DependencyGraph(ids, deps)
    assert graph.order == ids


def test_missing_duplicate_and_cycle_errors() -> None:
    with pytest.raises(MissingDependencyError, match="unknown"):
        validate_dependencies(["a"], {"a": [DependencySpec("ghost")]})
    with pytest.raises(DependencyError, match="more than once"):
        validate_dependencies(["a", "b"], {"a": [DependencySpec("b"), DependencySpec("b")], "b": []})
    with pytest.raises(CycleError, match=r"a -> b -> a"):
        validate_dependencies(
            ["a", "b"],
            {"a": [DependencySpec("b")], "b": [DependencySpec("a")]},
        )
    with pytest.raises(CycleError, match=r"self -> self"):
        validate_dependencies(["self"], {"self": [DependencySpec("self")]})
    with pytest.raises(CycleError, match=r"x -> y -> z -> x"):
        validate_dependencies(
            ["x", "y", "z"],
            {"x": [DependencySpec("y")], "y": [DependencySpec("z")], "z": [DependencySpec("x")]},
        )


def _script_project(root: Path, body: str, helper: str = "HELPER = 'v1'\n") -> None:
    (root / "scripts").mkdir(parents=True, exist_ok=True)
    (root / "scripts" / "__init__.py").write_text("", encoding="utf-8")
    (root / "scripts" / "helper.py").write_text(helper, encoding="utf-8")
    (root / "scripts" / "hooks.py").write_text(body, encoding="utf-8")


def test_script_loader_uses_normal_python_imports(tmp_path: Path) -> None:
    _script_project(
        tmp_path,
        "from scripts.helper import HELPER\n"
        "def pre_request(ctx):\n"
        "    ctx['helper'] = HELPER\n"
        "def test(ctx):\n"
        "    return 'ok'\n",
    )
    with ScriptLoader(tmp_path) as loader:
        pre = loader.get_hook("scripts/hooks.py", "pre_request")
        assert pre is not None
        ctx = {}
        pre(ctx)
        assert ctx == {"helper": "v1"}
        test_hook = loader.get_hook("scripts/hooks.py", "test")
        assert test_hook is not None and test_hook(ctx) == "ok"
        # Missing hooks/files fail by default; optional references may skip.
        with pytest.raises(ScriptLoadError, match="post_response"):
            loader.get_hook("scripts/hooks.py", "post_response")
        with pytest.raises(ScriptLoadError, match=r"missing\.py"):
            loader.get_hook("scripts/missing.py", "pre_request")
        assert loader.get_hook("scripts/hooks.py", "post_response", optional=True) is None
        assert loader.get_hook("scripts/missing.py", "pre_request", optional=True) is None
        assert loader.get_hook(None, "test") is None
        # Paths escaping the project root are rejected.
        with pytest.raises(ScriptLoadError, match="Invalid script path"):
            loader.get_hook("../outside.py", "test")
    assert str(tmp_path) not in sys.path


def test_script_loader_scopes_module_globals_per_task(tmp_path: Path) -> None:
    _script_project(
        tmp_path,
        "STATE = {'hits': 0}\n"
        "def test(ctx):\n"
        "    STATE['hits'] += 1\n"
        "    return STATE['hits']\n",
    )
    with ScriptLoader(tmp_path) as loader:
        first = loader.get_hook("scripts/hooks.py", "test", scope="task_a")
        second = loader.get_hook("scripts/hooks.py", "test", scope="task_b")
        assert first is not None and second is not None
        assert first({}) == 1
        assert second({}) == 1
        assert first({}) == 2
        assert second({}) == 2
        loader.release_scope("task_a")
        reloaded = loader.get_hook("scripts/hooks.py", "test", scope="task_a")
        assert reloaded is not None and reloaded({}) == 1


def test_script_loader_cleans_modules_between_projects(tmp_path: Path) -> None:
    first = tmp_path / "one"
    second = tmp_path / "two"
    _script_project(first, "from scripts.helper import HELPER\ndef test(ctx):\n    return HELPER\n", "HELPER = 'one'\n")
    _script_project(second, "from scripts.helper import HELPER\ndef test(ctx):\n    return HELPER\n", "HELPER = 'two'\n")
    with ScriptLoader(first) as loader:
        assert loader.get_hook("scripts/hooks.py", "test")({}) == "one"
    assert "scripts" not in sys.modules
    with ScriptLoader(second) as loader:
        assert loader.get_hook("scripts/hooks.py", "test")({}) == "two"
    assert "scripts" not in sys.modules


def test_script_loader_wraps_syntax_and_runtime_errors(tmp_path: Path) -> None:
    (tmp_path / "bad_syntax.py").write_text("def broken(:\n", encoding="utf-8")
    (tmp_path / "bad_import.py").write_text("import definitely_not_a_real_module_xyz\n", encoding="utf-8")
    (tmp_path / "bad_hook.py").write_text("test = 123\n", encoding="utf-8")
    (tmp_path / "raises.py").write_text("raise RuntimeError('top level boom')\n", encoding="utf-8")
    with ScriptLoader(tmp_path) as loader:
        with pytest.raises(ScriptLoadError) as excinfo:
            loader.get_hook("bad_syntax.py", "test")
        assert excinfo.value.script == "bad_syntax.py"
        assert excinfo.value.cause_type == "SyntaxError"
        with pytest.raises(ScriptLoadError, match="Failed to load script"):
            loader.get_hook("bad_import.py", "test")
        with pytest.raises(ScriptLoadError, match="not callable"):
            loader.get_hook("bad_hook.py", "test")
        with pytest.raises(ScriptLoadError, match="top level boom"):
            loader.get_hook("raises.py", "test")
