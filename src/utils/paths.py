"""Path, YAML and file helpers with project-root containment checks."""

from __future__ import annotations

import os
import tempfile
from pathlib import Path
from typing import Any

import yaml
from lyra.core.exceptions import ConfigError, PathEscapeError


class _UniqueKeyLoader(yaml.SafeLoader):
    """YAML loader that rejects duplicate mapping keys."""


def _construct_mapping(
    loader: _UniqueKeyLoader, node: yaml.MappingNode, deep: bool = False
) -> dict[Any, Any]:
    mapping: dict[Any, Any] = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node, deep=deep)
        try:
            duplicate = key in mapping
        except TypeError as exc:
            raise yaml.constructor.ConstructorError(
                "while constructing a mapping",
                node.start_mark,
                f"found unhashable mapping key {key!r}",
                key_node.start_mark,
            ) from exc
        if duplicate:
            raise yaml.constructor.ConstructorError(
                "while constructing a mapping",
                node.start_mark,
                f"found duplicate key {key!r}",
                key_node.start_mark,
            )
        mapping[key] = loader.construct_object(value_node, deep=deep)
    return mapping


_UniqueKeyLoader.add_constructor(
    yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _construct_mapping
)


def load_yaml(path: Path) -> Any:
    """Load a YAML file with duplicate-key detection."""

    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ConfigError(f"Cannot read {path}: {exc.strerror or exc}") from exc
    try:
        return yaml.load(text, Loader=_UniqueKeyLoader)
    except yaml.YAMLError as exc:
        mark = getattr(exc, "problem_mark", None)
        location = f" (line {mark.line + 1}, column {mark.column + 1})" if mark else ""
        problem = getattr(exc, "problem", None) or str(exc)
        context = getattr(exc, "context", None)
        detail = f"{context}: {problem}" if context else problem
        raise ConfigError(f"Invalid YAML in {path}{location}: {detail}") from exc


def dump_yaml(data: Any) -> str:
    """Serialize data as stable, human-readable YAML."""

    return yaml.safe_dump(
        data,
        sort_keys=False,
        allow_unicode=True,
        default_flow_style=False,
        width=100,
    )


def write_text_atomic(path: Path, content: str, *, mode: int | None = None) -> None:
    """Write text atomically; optionally enforce a file mode (e.g. 0o600)."""

    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(content)
        if mode is not None:
            os.chmod(tmp_path, mode)
        os.replace(tmp_path, path)
        if mode is not None:
            os.chmod(path, mode)
    except BaseException:
        with _suppress_oserror():
            tmp_path.unlink()
        raise


class _suppress_oserror:
    def __enter__(self) -> None:
        return None

    def __exit__(self, exc_type: object, exc: object, tb: object) -> bool:
        return isinstance(exc, OSError)


def resolve_project_path(root: Path, raw: str | Path, *, must_exist: bool = False) -> Path:
    """Resolve a configured path relative to the project root.

    Paths that escape the project root are rejected.  Absolute paths are
    accepted only when they still point inside the project root.
    """

    root_resolved = root.resolve()
    candidate = Path(raw)
    if not candidate.is_absolute():
        candidate = root_resolved / candidate
    try:
        resolved = candidate.resolve()
    except OSError as exc:
        raise ConfigError(f"Cannot resolve path {raw!r}: {exc}") from exc
    if not resolved.is_relative_to(root_resolved):
        raise PathEscapeError(
            f"Path {str(raw)!r} resolves outside the project root {root_resolved}"
        )
    if must_exist and not resolved.exists():
        raise ConfigError(f"Path does not exist: {raw} (resolved to {resolved})")
    return resolved


def find_project_root(start: Path) -> Path | None:
    """Return the nearest ancestor (or self) containing ``project.yaml``."""

    current = start.resolve()
    if current.is_file():
        current = current.parent
    for directory in (current, *current.parents):
        if (directory / "project.yaml").is_file():
            return directory
    return None
