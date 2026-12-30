"""Concurrent DAG scheduler.

Tasks with no unmet dependencies run concurrently up to ``max_workers``.
Dependents of a failed/skipped/cancelled task are skipped; independent tasks
continue.  Pending tasks are marked ``CANCELLED`` when a run-wide timeout or
``fail_fast`` stops dispatch.
"""

from __future__ import annotations

import time
from collections import deque
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from datetime import datetime, timezone

from apitest.core.collection import TaskSpec
from apitest.core.result import ErrorCategory, ErrorInfo, RunResult, TaskResult, TaskStatus
from apitest.engine.dependency import DependencyGraph
from apitest.engine.executor import RunSetup
from apitest.engine.lifecycle import format_exception_brief
from apitest.engine.worker import TaskWorker
from apitest.utils.logging import ContextLogger


class Scheduler:
    def __init__(
        self,
        setup: RunSetup,
        *,
        max_workers: int = 4,
        fail_fast: bool = False,
    ) -> None:
        if max_workers < 1:
            raise ValueError("max_workers must be at least 1")
        self.setup = setup
        self.max_workers = max_workers
        self.fail_fast = fail_fast
        self.worker = TaskWorker(setup)
        self.logger = ContextLogger(setup.logger, setup.redactor)

    def _base_result(self, task: TaskSpec, status: TaskStatus, reason: str | None = None) -> TaskResult:
        return TaskResult(
            task_id=task.task_id,
            name=task.name,
            status=status,
            method=task.request.request.method,
            url=task.request.request.url,
            tags=list(task.tags),
            request_file=task.file,
            skip_reason=reason,
        )

    def run(
        self,
        tasks: list[TaskSpec],
        *,
        mode: str | None = None,
        tags_filter: list[str] | None = None,
        exclude_tags_filter: list[str] | None = None,
        deadline: float | None = None,
    ) -> RunResult:
        """Execute the task DAG and return results in configuration order."""

        started_wall = datetime.now(timezone.utc)
        started_mono = time.monotonic()
        task_ids = [task.task_id for task in tasks]
        by_id = {task.task_id: task for task in tasks}
        graph = DependencyGraph(task_ids, {task.task_id: task.depends_on for task in tasks})
        statuses: dict[str, TaskStatus] = {task_id: TaskStatus.PENDING for task_id in task_ids}
        results: dict[str, TaskResult] = {}
        indegree = dict(graph.indegree)
        remaining: set[str] = set(task_ids)
        ready: deque[str] = deque(
            task_id for task_id in graph.order if indegree[task_id] == 0
        )
        futures: dict[Future[TaskResult], str] = {}
        deadline_hit = False
        fail_fast_hit = False
        effective_workers = max(1, min(self.max_workers, len(tasks))) if tasks else 1

        def log_result(result: TaskResult) -> None:
            if result.status is TaskStatus.PASSED:
                self.logger.info("PASS   %s (%.1f ms)", result.task_id, result.duration_ms)
            elif result.status is TaskStatus.FAILED:
                detail = ""
                if result.errors:
                    detail = f": {result.errors[0].type}: {result.errors[0].message}"
                elif result.failed_assertions:
                    detail = f": {result.failed_assertions[0].message}"
                self.logger.error("FAIL   %s (%.1f ms)%s", result.task_id, result.duration_ms, detail)
            elif result.status is TaskStatus.SKIPPED:
                self.logger.warning("SKIP   %s: %s", result.task_id, result.skip_reason or "dependency failed")
            elif result.status is TaskStatus.CANCELLED:
                self.logger.warning("CANCEL %s: %s", result.task_id, result.skip_reason or "cancelled")

        def mark_skipped(task_id: str, reason: str) -> None:
            task = by_id[task_id]
            result = self._base_result(task, TaskStatus.SKIPPED, reason)
            results[task_id] = result
            statuses[task_id] = TaskStatus.SKIPPED
            remaining.discard(task_id)
            log_result(result)

        def notify_dependents(finished_id: str) -> None:
            """Release dependents after a task reaches a final state without running."""

            stack = [finished_id]
            while stack:
                current = stack.pop()
                for dependent_id in graph.dependents[current]:
                    indegree[dependent_id] -= 1
                    if indegree[dependent_id] != 0 or statuses[dependent_id] is not TaskStatus.PENDING:
                        continue
                    if deadline_hit or fail_fast_hit:
                        continue  # stopping branch cancels all pending work
                    bad = [
                        f"'{dep.id}' {statuses[dep.id].value}"
                        for dep in by_id[dependent_id].depends_on
                        if statuses[dep.id] is not TaskStatus.PASSED
                    ]
                    if bad:
                        mark_skipped(
                            dependent_id,
                            "Skipped because dependency " + ", ".join(bad),
                        )
                        stack.append(dependent_id)
                    else:
                        ready.append(dependent_id)

        with ThreadPoolExecutor(
            max_workers=effective_workers, thread_name_prefix="apitest"
        ) as executor:
            while remaining or futures:
                now = time.monotonic()
                if deadline is not None and now >= deadline and not deadline_hit:
                    deadline_hit = True

                stopping = deadline_hit or fail_fast_hit
                if stopping:
                    ready.clear()
                    cancel_reason = (
                        "Run timeout exceeded" if deadline_hit else "Cancelled after failure (fail-fast)"
                    )
                    for task_id in task_ids:
                        if statuses[task_id] is TaskStatus.PENDING:
                            result = self._base_result(by_id[task_id], TaskStatus.CANCELLED, cancel_reason)
                            results[task_id] = result
                            statuses[task_id] = TaskStatus.CANCELLED
                            remaining.discard(task_id)
                            log_result(result)
                else:
                    while ready and len(futures) < effective_workers:
                        task_id = ready.popleft()
                        if statuses[task_id] is not TaskStatus.PENDING:
                            continue
                        task = by_id[task_id]
                        dependency_results = {
                            dep.id: results[dep.id] for dep in task.depends_on
                        }
                        statuses[task_id] = TaskStatus.RUNNING
                        self.logger.info("RUN    %s", task_id)
                        future = executor.submit(
                            self.worker.run,
                            task,
                            dependency_results,
                            deadline=deadline,
                        )
                        futures[future] = task_id

                if not futures:
                    if not remaining:
                        break
                    # Should be unreachable for a validated DAG; avoid an infinite loop.
                    for task_id in task_ids:
                        if statuses[task_id] is TaskStatus.PENDING:
                            result = self._base_result(
                                by_id[task_id], TaskStatus.CANCELLED, "Scheduler made no progress"
                            )
                            results[task_id] = result
                            statuses[task_id] = TaskStatus.CANCELLED
                            remaining.discard(task_id)
                    break

                timeout: float | None = None
                if deadline is not None and not deadline_hit:
                    timeout = max(0.0, deadline - time.monotonic())
                done, _ = wait(
                    set(futures.keys()),
                    timeout=timeout,
                    return_when=FIRST_COMPLETED,
                )
                if not done:
                    continue

                for future in done:
                    task_id = futures.pop(future)
                    remaining.discard(task_id)
                    try:
                        result = future.result()
                    except BaseException as exc:  # pragma: no cover - defensive
                        task = by_id[task_id]
                        result = TaskResult(
                            task_id=task_id,
                            name=task.name,
                            status=TaskStatus.FAILED,
                            method=task.request.request.method,
                            url=task.request.request.url,
                            tags=list(task.tags),
                            request_file=task.file,
                            errors=[
                                ErrorInfo(
                                    type=type(exc).__name__,
                                    category=ErrorCategory.INTERNAL.value,
                                    message=f"{type(exc).__name__}: {exc}",
                                    phase="worker",
                                    traceback=format_exception_brief(exc),
                                )
                            ],
                        )
                    results[task_id] = result
                    statuses[task_id] = result.status
                    log_result(result)
                    if result.status is TaskStatus.FAILED and self.fail_fast:
                        fail_fast_hit = True
                    notify_dependents(task_id)

        ordered = [results[task_id] for task_id in task_ids]
        return RunResult(
            project_name=self.setup.loaded.name,
            environment=self.setup.loaded.environment_name,
            mode=mode,
            tags_filter=list(tags_filter or []),
            exclude_tags_filter=list(exclude_tags_filter or []),
            workers=self.max_workers,
            started_at=started_wall,
            duration_ms=(time.monotonic() - started_mono) * 1000.0,
            tasks=ordered,
            timed_out=deadline_hit,
            fail_fast_triggered=fail_fast_hit,
        )
