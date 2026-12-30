"""Loading Python script modules and their lifecycle hooks.

Scripts are imported with the standard Python import machinery: the project
root is temporarily placed on ``sys.path``, so ``from scripts.crypto import
rsa_sign`` and third-party packages work normally.
"""

from __future__ import annotations

import hashlib
import importlib
import importlib.util
import sys
import threading
import traceback
from pathlib import Path
from types import ModuleType
from typing import Any

from lyra.core.exceptions import LyraError, ScriptLoadError
from lyra.utils.paths import resolve_project_path

_lock = threading.RLock()
_import_scopes: dict[Path, "_ImportScope"] = {}


class _ImportScope:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.count = 0
        self.added_to_path = False
        self.baseline_modules: set[str] = set()


def _register_root(root: Path) -> None:
    with _lock:
        scope = _import_scopes.get(root)
        if scope is None:
            scope = _ImportScope(root)
            _import_scopes[root] = scope
        if scope.count == 0:
            root_text = str(root)
            if root_text not in sys.path:
                sys.path.insert(0, root_text)
                scope.added_to_path = True
            scope.baseline_modules = set(sys.modules)
            importlib.invalidate_caches()
        scope.count += 1


def _module_file(module: ModuleType) -> Path | None:
    file_name = getattr(module, "__file__", None)
    if not file_name:
        return None
    try:
        return Path(file_name).resolve()
    except OSError:  # pragma: no cover - defensive
        return None


def _unregister_root(root: Path) -> None:
    with _lock:
        scope = _import_scopes.get(root)
        if scope is None:
            return
        scope.count -= 1
        if scope.count > 0:
            return
        _import_scopes.pop(root, None)
        if scope.added_to_path:
            root_text = str(root)
            sys.path[:] = [entry for entry in sys.path if entry != root_text]
        for name, module in list(sys.modules.items()):
            if name in scope.baseline_modules:
                continue
            file_path = _module_file(module)
            if name.startswith("_lyra_user_script_") or (
                file_path is not None and file_path.is_relative_to(root)
            ):
                sys.modules.pop(name, None)
        importlib.invalidate_caches()


def _format_exception(exc: BaseException) -> str:
    """Format a concise traceback without source lines (avoids leaking literals)."""

    frames = traceback.extract_tb(exc.__traceback__)
    lines = [f'  File "{frame.filename}", line {frame.lineno}, in {frame.name}' for frame in frames]
    lines.append(f"{type(exc).__name__}: {exc}")
    return "\n".join(lines)


class ScriptLoader:
    """Resolve, import and cache Python scripts for one project run.

    Modules are cached per ``(scope, path)``.  The engine passes a task ID as
    scope, so each task gets its own module namespace and module-level globals
    are not shared by concurrent tasks.
    """

    DEFAULT_SCOPE = "__default__"

    def __init__(self, root: Path) -> None:
        self.root = root.resolve()
        self._modules: dict[tuple[str, Path], ModuleType] = {}
        self._module_names: dict[str, tuple[str, Path]] = {}
        self._lock = threading.RLock()
        self._closed = False
        _register_root(self.root)

    def __enter__(self) -> ScriptLoader:
        return self

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        self.close()

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            for name in self._module_names:
                sys.modules.pop(name, None)
            self._module_names.clear()
            self._modules.clear()
        _unregister_root(self.root)

    def release_scope(self, scope: str) -> None:
        """Drop cached modules for one task scope after it completes."""

        with self._lock:
            stale_names = [
                name for name, (item_scope, _path) in self._module_names.items() if item_scope == scope
            ]
            for name in stale_names:
                self._module_names.pop(name, None)
                sys.modules.pop(name, None)
            for key in [key for key in self._modules if key[0] == scope]:
                self._modules.pop(key, None)

    def _resolve(self, raw_path: str) -> Path | None:
        try:
            path = resolve_project_path(self.root, raw_path)
        except LyraError as exc:
            raise ScriptLoadError(
                f"Invalid script path {raw_path!r}: {exc}", script=raw_path
            ) from exc
        if not path.is_file():
            return None
        return path

    def load_module(self, path: Path, *, scope: str | None = None) -> ModuleType:
        resolved = path.resolve()
        module_scope = self.DEFAULT_SCOPE if scope is None else scope
        with self._lock:
            cache_key = (module_scope, resolved)
            cached = self._modules.get(cache_key)
            if cached is not None:
                return cached
            digest = hashlib.sha1(
                f"{module_scope}\0{resolved}".encode("utf-8")
            ).hexdigest()[:16]
            module_name = f"_lyra_user_script_{digest}"
            spec = importlib.util.spec_from_file_location(module_name, resolved)
            if spec is None or spec.loader is None:
                raise ScriptLoadError(
                    f"Cannot create import spec for script {resolved}", script=str(resolved)
                )
            module = importlib.util.module_from_spec(spec)
            sys.modules[module_name] = module
            try:
                spec.loader.exec_module(module)
            except BaseException as exc:  # noqa: BLE001 - script top-level failures are wrapped
                sys.modules.pop(module_name, None)
                try:
                    relative = str(resolved.relative_to(self.root))
                except ValueError:
                    relative = str(resolved)
                raise ScriptLoadError(
                    f"Failed to load script {relative}: {type(exc).__name__}: {exc}",
                    script=relative,
                    cause_type=type(exc).__name__,
                    traceback=_format_exception(exc),
                ) from exc
            self._modules[cache_key] = module
            self._module_names[module_name] = (module_scope, resolved)
            return module

    def get_hook(
        self,
        script_path: str | None,
        hook: str,
        *,
        optional: bool = False,
        scope: str | None = None,
    ) -> Any | None:
        """Return the hook callable; missing references error unless optional."""

        if script_path is None:
            return None
        path = self._resolve(script_path)
        if path is None:
            if optional:
                return None
            raise ScriptLoadError(
                f"Script file not found: {script_path!r} (required for hook {hook!r})",
                hook=hook,
                script=script_path,
                cause_type="FileNotFoundError",
            )
        module = self.load_module(path, scope=scope)
        hook_callable = getattr(module, hook, None)
        if hook_callable is None:
            if optional:
                return None
            raise ScriptLoadError(
                f"Hook {hook!r} not found in script {script_path!r}",
                hook=hook,
                script=script_path,
                cause_type="AttributeError",
            )
        if not callable(hook_callable):
            raise ScriptLoadError(
                f"Hook {hook!r} in script {script_path!r} is not callable",
                hook=hook,
                script=script_path,
                cause_type="TypeError",
            )
        return hook_callable

    def resolve_path(self, script_path: str) -> Path | None:
        """Resolve a script path inside the project root (None if absent)."""

        return self._resolve(script_path)
