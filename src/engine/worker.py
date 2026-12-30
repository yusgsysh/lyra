"""Task worker: builds an isolated chain context and executes one request."""

from __future__ import annotations

import copy
import time
from datetime import datetime, timezone
from http.cookiejar import Cookie

from lyra.core.collection import TaskSpec, output_reference
from lyra.core.exceptions import DependencyOutputError
from lyra.core.result import ErrorCategory, ErrorInfo, TaskResult, TaskStatus
from lyra.engine.executor import RequestExecutor, RunSetup
from lyra.engine.lifecycle import format_exception_brief
from lyra.http.cookies import merge_cookie_lists
from lyra.variables.manager import Scope, VariableEntry


class TaskWorker:
    """Executes tasks in scheduler threads using only per-call state.

    Dependency variables are merged deterministically in the task's declared
    ``depends_on`` order, never in completion order.  Later dependencies
    override earlier ones; CLI ``--var`` overrides always win over inherited
    values.  Only Runtime variables and cookies flow along DAG edges.
    """

    def __init__(self, setup: RunSetup) -> None:
        self.setup = setup
        self.executor = RequestExecutor(setup)

    def _build_input(
        self,
        task: TaskSpec,
        dependency_results: dict[str, TaskResult],
    ) -> tuple[dict[str, VariableEntry], list[Cookie]]:
        redactor = self.setup.redactor
        cli_names = set(self.setup.cli_vars)
        runtime: dict[str, VariableEntry] = {}
        for name, value in self.setup.cli_vars.items():
            runtime[name] = VariableEntry(
                name=name,
                value=copy.deepcopy(value),
                scope=Scope.RUNTIME,
                origin="cli",
                sensitive=redactor.is_sensitive_key(name),
            )
        cookie_sources: list[list[Cookie]] = []
        for dep in task.depends_on:
            dep_result = dependency_results.get(dep.id)
            if dep_result is None or dep_result.status is not TaskStatus.PASSED:
                raise DependencyOutputError(
                    f"Dependency {dep.id!r} of request {task.task_id!r} did not pass"
                )
            cookie_sources.append(dep_result.cookies)
            if dep.outputs is None:
                # Automatic inheritance: every runtime variable from the parent.
                for name, entry in dep_result.runtime.items():
                    if name in cli_names:
                        continue
                    copied = VariableEntry(
                        name=name,
                        value=copy.deepcopy(entry.value),
                        scope=Scope.RUNTIME,
                        origin=f"dep:{dep.id}",
                        sensitive=entry.sensitive,
                    )
                    runtime[name] = copied
                    if copied.sensitive:
                        redactor.add_sensitive(copied.value)
            else:
                # Explicit mapping: child_name <- dependency output name.
                for child_name, source_name in dep.outputs.items():
                    if child_name in cli_names:
                        continue  # CLI --var is authoritative
                    if source_name not in dep_result.outputs:
                        raise DependencyOutputError(
                            f"Request {task.task_id!r} maps {child_name!r} from output "
                            f"{source_name!r} of dependency {dep.id!r}, but that output was not extracted"
                        )
                    value = copy.deepcopy(dep_result.outputs[source_name])
                    sensitive = (
                        source_name in dep_result.sensitive_outputs
                        or redactor.is_sensitive_key(child_name)
                    )
                    runtime[child_name] = VariableEntry(
                        name=child_name,
                        value=value,
                        scope=Scope.RUNTIME,
                        origin=f"dep:{dep.id}:{source_name}",
                        sensitive=sensitive,
                    )
                    if sensitive:
                        redactor.add_sensitive(value)
            # Qualified outputs are always addressable as tasks.<id>.<output>.
            for output_name, output_value in dep_result.outputs.items():
                qualified_name = output_reference(dep.id, output_name)
                if qualified_name in cli_names:
                    continue
                value = copy.deepcopy(output_value)
                sensitive = (
                    output_name in dep_result.sensitive_outputs
                    or redactor.is_sensitive_key(qualified_name)
                )
                runtime[qualified_name] = VariableEntry(
                    name=qualified_name,
                    value=value,
                    scope=Scope.RUNTIME,
                    origin=f"dep:{dep.id}:output:{output_name}",
                    sensitive=sensitive,
                )
                if sensitive:
                    redactor.add_sensitive(value)
        cookies = merge_cookie_lists(cookie_sources)
        return runtime, cookies

    def run(
        self,
        task: TaskSpec,
        dependency_results: dict[str, TaskResult],
        *,
        deadline: float | None = None,
    ) -> TaskResult:
        """Run a task; dependency mapping errors and unexpected failures are contained."""

        started_wall = datetime.now(timezone.utc)
        started_mono = time.monotonic()
        try:
            runtime, cookies = self._build_input(task, dependency_results)
        except DependencyOutputError as exc:
            return TaskResult(
                task_id=task.task_id,
                name=task.name,
                status=TaskStatus.FAILED,
                method=task.request.request.method,
                url=task.request.request.url,
                tags=list(task.tags),
                request_file=task.file,
                started_at=started_wall,
                duration_ms=(time.monotonic() - started_mono) * 1000.0,
                errors=[
                    ErrorInfo(
                        type="DependencyOutputError",
                        category=ErrorCategory.DEPENDENCY.value,
                        message=exc.message,
                        phase="dependencies",
                        code=exc.code,
                    )
                ],
            )
        except Exception as exc:  # pragma: no cover - defensive
            return TaskResult(
                task_id=task.task_id,
                name=task.name,
                status=TaskStatus.FAILED,
                method=task.request.request.method,
                url=task.request.request.url,
                tags=list(task.tags),
                request_file=task.file,
                started_at=started_wall,
                duration_ms=(time.monotonic() - started_mono) * 1000.0,
                errors=[
                    ErrorInfo(
                        type=type(exc).__name__,
                        category=ErrorCategory.INTERNAL.value,
                        message=f"{type(exc).__name__}: {exc}",
                        phase="dependencies",
                        traceback=format_exception_brief(exc),
                    )
                ],
            )
        try:
            return self.executor.execute(
                task,
                runtime_entries=runtime,
                cookies=cookies,
                deadline=deadline,
            )
        except Exception as exc:  # pragma: no cover - executor contains known errors
            return TaskResult(
                task_id=task.task_id,
                name=task.name,
                status=TaskStatus.FAILED,
                method=task.request.request.method,
                url=task.request.request.url,
                tags=list(task.tags),
                request_file=task.file,
                started_at=started_wall,
                duration_ms=(time.monotonic() - started_mono) * 1000.0,
                errors=[
                    ErrorInfo(
                        type=type(exc).__name__,
                        category=ErrorCategory.INTERNAL.value,
                        message=f"{type(exc).__name__}: {exc}",
                        phase="execute",
                        traceback=format_exception_brief(exc),
                    )
                ],
            )
        finally:
            self.setup.loader.release_scope(task.task_id)
