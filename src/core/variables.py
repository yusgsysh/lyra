"""Script-facing variable API (``ctx.vars``) and public re-exports."""

from __future__ import annotations

from typing import Any

from lyra.variables.manager import SCOPE_ORDER, Scope, VariableEntry, VariableManager

__all__ = [
    "SCOPE_ORDER",
    "Scope",
    "VariableEntry",
    "VariableManager",
    "VariablesAccessor",
]

_SENTINEL = object()


class VariablesAccessor:
    """``ctx.vars``: read through all scopes, write to a chosen scope.

    ``get`` searches request > runtime > collection > environment > global.
    ``set`` defaults to the runtime scope and accepts an explicit ``scope``.
    ``delete`` defaults to the runtime scope.
    """

    def __init__(self, manager: VariableManager) -> None:
        self._manager = manager

    def get(self, name: str, default: Any = None, *, scope: str | Scope | None = None) -> Any:
        value = self._manager.get(name, _SENTINEL, scope=scope)
        return default if value is _SENTINEL else value

    def set(self, name: str, value: Any, *, scope: str | Scope = Scope.RUNTIME) -> None:
        """Write a variable.  Default target is Runtime; origin is ``script``."""

        # Declared and credential-looking names are stored as sensitive so logs
        # and reports redact the value automatically.
        self._manager.set(
            name,
            value,
            scope=scope,
            origin="script",
            sensitive=self._manager.redactor.is_sensitive_key(name),
        )

    def delete(self, name: str, *, scope: str | Scope | None = None) -> bool:
        """Delete from Runtime by default, or from the explicitly named scope."""

        return self._manager.delete(name, scope=scope)

    def has(self, name: str) -> bool:
        return self._manager.has(name)

    def origin(self, name: str) -> str | None:
        """Return the origin label of the variable that currently wins."""

        return self._manager.origin(name)

    def scope_of(self, name: str) -> str | None:
        scope = self._manager.scope_of(name)
        return scope.value if scope else None

    def describe(self) -> list[dict[str, Any]]:
        """Metadata for every defined variable (values are omitted)."""

        return self._manager.describe()
