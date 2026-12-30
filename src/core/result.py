"""Execution result models shared by the scheduler, workers and reporters."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from http.cookiejar import Cookie
from typing import Any

from lyra.core.assertions import AssertionResult
from lyra.variables.manager import VariableEntry


class TaskStatus(StrEnum):
    PENDING = "PENDING"
    RUNNING = "RUNNING"
    PASSED = "PASSED"
    FAILED = "FAILED"
    SKIPPED = "SKIPPED"
    CANCELLED = "CANCELLED"


FINAL_STATUSES: frozenset[TaskStatus] = frozenset(
    {TaskStatus.PASSED, TaskStatus.FAILED, TaskStatus.SKIPPED, TaskStatus.CANCELLED}
)


class ErrorCategory(StrEnum):
    SCRIPT = "script"
    HTTP = "http"
    ASSERTION = "assertion"
    EXTRACT = "extract"
    DEPENDENCY = "dependency"
    VARIABLE = "variable"
    CONFIG = "config"
    TIMEOUT = "timeout"
    INTERNAL = "internal"
    CANCELLED = "cancelled"


@dataclass(frozen=True, slots=True)
class ErrorInfo:
    type: str
    category: str
    message: str
    phase: str | None = None
    traceback: str | None = None
    code: str | None = None
    attempts: int | None = None

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "type": self.type,
            "category": self.category,
            "message": self.message,
        }
        if self.phase:
            data["phase"] = self.phase
        if self.code:
            data["code"] = self.code
        if self.traceback:
            data["traceback"] = self.traceback
        if self.attempts is not None:
            data["attempts"] = self.attempts
        return data


@dataclass
class TaskResult:
    task_id: str
    name: str
    status: TaskStatus
    method: str = ""
    url: str = ""
    tags: list[str] = field(default_factory=list)
    request_file: str | None = None
    started_at: datetime | None = None
    duration_ms: float = 0.0
    request_duration_ms: float | None = None
    response_time_ms: float | None = None
    response_status: int | None = None
    assertions: list[AssertionResult] = field(default_factory=list)
    errors: list[ErrorInfo] = field(default_factory=list)
    attempts: int = 0
    extracted: dict[str, Any] = field(default_factory=dict)
    skip_reason: str | None = None

    # Internal DAG state.  Reporters must never serialize these directly.
    runtime: dict[str, VariableEntry] = field(default_factory=dict, repr=False)
    cookies: list[Cookie] = field(default_factory=list, repr=False)
    outputs: dict[str, Any] = field(default_factory=dict, repr=False)
    sensitive_outputs: set[str] = field(default_factory=set, repr=False)

    @property
    def passed(self) -> bool:
        return self.status is TaskStatus.PASSED

    @property
    def error(self) -> ErrorInfo | None:
        return self.errors[0] if self.errors else None

    @property
    def failed_assertions(self) -> list[AssertionResult]:
        return [item for item in self.assertions if not item.passed]


@dataclass
class RunResult:
    project_name: str
    environment: str | None
    mode: str | None
    tags_filter: list[str]
    workers: int
    started_at: datetime
    duration_ms: float
    tasks: list[TaskResult]
    timed_out: bool = False
    fail_fast_triggered: bool = False
    exclude_tags_filter: list[str] = field(default_factory=list)

    @property
    def passed_count(self) -> int:
        return sum(1 for task in self.tasks if task.status is TaskStatus.PASSED)

    @property
    def failed_count(self) -> int:
        return sum(1 for task in self.tasks if task.status is TaskStatus.FAILED)

    @property
    def skipped_count(self) -> int:
        return sum(1 for task in self.tasks if task.status is TaskStatus.SKIPPED)

    @property
    def cancelled_count(self) -> int:
        return sum(1 for task in self.tasks if task.status is TaskStatus.CANCELLED)

    @property
    def total(self) -> int:
        return len(self.tasks)

    @property
    def success(self) -> bool:
        return (
            not self.timed_out
            and self.failed_count == 0
            and self.cancelled_count == 0
            and self.skipped_count == 0
            and self.passed_count == self.total
        )

    @property
    def counts(self) -> dict[str, int]:
        return {
            "total": self.total,
            "passed": self.passed_count,
            "failed": self.failed_count,
            "skipped": self.skipped_count,
            "cancelled": self.cancelled_count,
        }
