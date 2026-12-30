"""DAG validation: missing dependencies, duplicates, cycles, topology."""

from __future__ import annotations

import heapq
from collections.abc import Mapping, Sequence

from lyra.core.collection import DependencySpec
from lyra.core.exceptions import CycleError, DependencyError, MissingDependencyError


class DependencyGraph:
    """Validated directed acyclic graph of task dependencies."""

    def __init__(
        self,
        task_ids: Sequence[str],
        dependencies: Mapping[str, Sequence[DependencySpec]],
    ) -> None:
        self.task_ids: list[str] = list(task_ids)
        self.dependencies: dict[str, list[DependencySpec]] = {
            task_id: list(dependencies.get(task_id, [])) for task_id in self.task_ids
        }
        self.dependents: dict[str, list[str]] = {task_id: [] for task_id in self.task_ids}
        self.indegree: dict[str, int] = {task_id: 0 for task_id in self.task_ids}
        self._validate_and_build()
        self.order: list[str] = self._topological_order()

    def _validate_and_build(self) -> None:
        known = set(self.task_ids)
        for task_id in self.task_ids:
            seen: set[str] = set()
            for dep in self.dependencies[task_id]:
                if dep.id not in known:
                    raise MissingDependencyError(
                        f"Request {task_id!r} depends on unknown request {dep.id!r}"
                    )
                if dep.id in seen:
                    raise DependencyError(
                        f"Request {task_id!r} lists dependency {dep.id!r} more than once"
                    )
                seen.add(dep.id)
                self.dependents[dep.id].append(task_id)
                self.indegree[task_id] += 1
        self._detect_cycles()

    def _detect_cycles(self) -> None:
        state: dict[str, int] = {task_id: 0 for task_id in self.task_ids}  # 0=new 1=visiting 2=done
        stack: list[str] = []

        def visit(task_id: str) -> None:
            state[task_id] = 1
            stack.append(task_id)
            for dep in self.dependencies[task_id]:
                if state[dep.id] == 1:
                    start = stack.index(dep.id)
                    cycle = [*stack[start:], dep.id]
                    raise CycleError("Circular dependency detected: " + " -> ".join(cycle))
                if state[dep.id] == 0:
                    visit(dep.id)
            stack.pop()
            state[task_id] = 2

        for task_id in self.task_ids:
            if state[task_id] == 0:
                visit(task_id)

    def _topological_order(self) -> list[str]:
        indegree = dict(self.indegree)
        position = {task_id: index for index, task_id in enumerate(self.task_ids)}
        ready = [
            (position[task_id], task_id)
            for task_id in self.task_ids
            if indegree[task_id] == 0
        ]
        heapq.heapify(ready)
        order: list[str] = []
        while ready:
            _pos, current = heapq.heappop(ready)
            order.append(current)
            for dependent in self.dependents[current]:
                indegree[dependent] -= 1
                if indegree[dependent] == 0:
                    heapq.heappush(ready, (position[dependent], dependent))
        if len(order) != len(self.task_ids):  # pragma: no cover - cycles caught earlier
            raise CycleError("Circular dependency detected in request graph")
        return order


def validate_dependencies(
    task_ids: Sequence[str],
    dependencies: Mapping[str, Sequence[DependencySpec]],
) -> list[str]:
    """Validate and return a deterministic topological order."""

    return DependencyGraph(task_ids, dependencies).order
