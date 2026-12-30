"""Shared importer infrastructure: project writing and parsing helpers."""

from __future__ import annotations

import re
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any

from apitest.core.exceptions import ConfigError, ImportFailedError
from apitest.importers.migration import (
    ImportResult,
    MigrationItem,
    MigrationReport,
    MigrationStatus,
)
from apitest.utils.paths import dump_yaml, resolve_project_path, write_text_atomic

__all__ = [
    "BaseImporter",
    "ImportResult",
    "MigrationItem",
    "MigrationReport",
    "MigrationStatus",
    "add_yaml_file",
    "reject_unsupported_encoding",
    "safe_identifier",
    "slugify",
    "unique_slug",
    "write_imported_project",
    "yaml_text",
]


class BaseImporter(ABC):
    source_format: str = ""

    @abstractmethod
    def import_project(self, *args: Any, **kwargs: Any) -> ImportResult: ...


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------


def slugify(value: str, *, fallback: str = "item") -> str:
    slug = re.sub(r"[^A-Za-z0-9]+", "-", value.strip()).strip("-").lower()
    return slug or fallback


def unique_slug(base: str, used: set[str]) -> str:
    candidate = base
    counter = 2
    while candidate in used:
        candidate = f"{base}-{counter}"
        counter += 1
    used.add(candidate)
    return candidate


def safe_identifier(value: str, *, prefix: str = "item") -> str:
    """Create a valid request/task identifier from arbitrary text."""

    slug = slugify(value, fallback=prefix).replace("-", "_")
    if not slug:
        slug = prefix
    if not re.match(r"[A-Za-z_]", slug):
        slug = f"{prefix}_{slug}"
    return slug


def yaml_text(data: Any) -> str:
    return dump_yaml(data)


def add_yaml_file(files: dict[str, str], relative_path: str, data: Any) -> None:
    files[relative_path] = yaml_text(data)


def write_imported_project(output: str | Path, result: ImportResult) -> Path:
    """Write generated files into a new or empty output directory."""

    target = Path(output).resolve()
    if target.exists():
        if not target.is_dir():
            raise ConfigError(f"Output path exists and is not a directory: {target}")
        if any(target.iterdir()):
            raise ConfigError(
                f"Output directory is not empty: {target}. Choose a new or empty directory."
            )
    try:
        target.mkdir(parents=True, exist_ok=True)
        for relative_path, content in sorted(result.files.items()):
            resolved = resolve_project_path(target, relative_path)
            write_text_atomic(resolved, content)
    except ConfigError:
        raise
    except OSError as exc:
        raise ConfigError(f"Failed to write imported project to {target}: {exc}") from exc
    return target


def reject_unsupported_encoding(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8-sig")
    except OSError as exc:
        raise ImportFailedError(f"Cannot read {path}: {exc}") from exc
    except UnicodeDecodeError as exc:
        raise ImportFailedError(f"{path} is not valid UTF-8: {exc}") from exc
