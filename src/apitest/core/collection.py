"""Loaded collection/task domain models shared by the project loader and engine."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from apitest.config import RequestConfig


@dataclass(frozen=True, slots=True)
class DependencySpec:
    """A dependency on another task.

    ``outputs is None`` means automatic inheritance of the dependency's runtime
    variables and cookies.  Otherwise ``outputs`` maps child variable names to
    names extracted by the dependency.
    """

    id: str
    outputs: dict[str, str] | None = None


@dataclass
class TaskSpec:
    task_id: str
    request: RequestConfig
    collection_name: str
    collection_variables: dict[str, Any] = field(default_factory=dict)
    tags: list[str] = field(default_factory=list)
    depends_on: list[DependencySpec] = field(default_factory=list)
    file: str = ""

    @property
    def name(self) -> str:
        return self.request.name
