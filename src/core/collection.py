"""Loaded collection/task domain models shared by the project loader and engine."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from lyra.config import RequestConfig

#: Namespace prefix for qualified task-output references: ``tasks.<id>.<output>``.
OUTPUT_REFERENCE_PREFIX = "tasks."


def output_reference(task_id: str, output_name: str) -> str:
    """Return the qualified template name for an extracted task output."""

    return f"{OUTPUT_REFERENCE_PREFIX}{task_id}.{output_name}"


@dataclass(frozen=True, slots=True)
class DependencySpec:
    """A dependency on another task.

    Every dependency exposes its extracted outputs as ``tasks.<id>.<output>``
    runtime variables.  ``outputs is None`` additionally inherits all runtime
    variables automatically.  Otherwise ``outputs`` maps child variable names to
    names extracted by the dependency; an empty mapping is used for edges
    inferred from qualified output references, exposing only the qualified
    namespace.
    """

    id: str
    outputs: dict[str, str] | None = None


@dataclass
class TaskSpec:
    task_id: str
    request: RequestConfig
    collection_name: str
    collection_variables: dict[str, Any] = field(default_factory=dict)
    collection_sensitive_fields: list[str] = field(default_factory=list)
    tags: list[str] = field(default_factory=list)
    depends_on: list[DependencySpec] = field(default_factory=list)
    file: str = ""

    @property
    def name(self) -> str:
        return self.request.name
