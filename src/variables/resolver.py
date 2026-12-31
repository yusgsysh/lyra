"""Recursive, cycle-safe variable resolution."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from lyra.core.exceptions import UndefinedVariableError, VariableCycleError, VariableError
from lyra.utils.redaction import Redactor
from lyra.variables.interpolation import RenderedValue, render_value

EntryFinder = Callable[[str], Any]


class VariableResolver:
    """Resolve variable references against a source of ``VariableEntry`` objects."""

    def __init__(
        self,
        find_entry: EntryFinder,
        redactor: Redactor,
        *,
        max_depth: int = 30,
    ) -> None:
        self._find_entry = find_entry
        self._redactor = redactor
        self._max_depth = max_depth

    def lookup(self, name: str, stack: tuple[str, ...] = ()) -> RenderedValue:
        if name in stack:
            chain = " -> ".join((*stack, name))
            raise VariableCycleError(f"Circular variable reference detected: {chain}")
        if len(stack) >= self._max_depth:
            chain = " -> ".join((*stack, name))
            raise VariableError(f"Variable reference depth exceeded ({self._max_depth}): {chain}")
        entry = self._find_entry(name)
        if entry is None:
            if stack:
                context = f" (referenced by {stack[-1]!r})"
            else:
                context = ""
            raise UndefinedVariableError(f"Undefined variable {name!r}{context}")
        next_stack = (*stack, name)
        rendered = render_value(
            entry.value, lambda child: self.lookup(child, next_stack)
        )
        sensitive = bool(entry.sensitive or rendered.sensitive)
        if sensitive:
            self._redactor.add_sensitive(rendered.value)
        return RenderedValue(rendered.value, sensitive)

    def resolve(self, name: str) -> RenderedValue:
        return self.lookup(name, ())

    def render(self, value: Any) -> RenderedValue:
        rendered = render_value(value, lambda child: self.lookup(child, ()))
        if rendered.sensitive:
            self._redactor.add_sensitive(rendered.value)
        return rendered
