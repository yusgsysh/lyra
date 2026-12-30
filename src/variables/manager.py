"""Five-scope variable storage with separated read precedence and write targets."""

from __future__ import annotations

import copy
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from lyra.core.exceptions import UndefinedVariableError, VariableError
from lyra.utils.redaction import Redactor
from lyra.variables.interpolation import RenderedValue
from lyra.variables.resolver import VariableResolver

_SENTINEL = object()


class Scope(StrEnum):
    REQUEST = "request"
    RUNTIME = "runtime"
    COLLECTION = "collection"
    ENVIRONMENT = "environment"
    GLOBAL = "global"


#: Highest precedence first.  This ordering is part of the public contract.
SCOPE_ORDER: tuple[Scope, ...] = (
    Scope.REQUEST,
    Scope.RUNTIME,
    Scope.COLLECTION,
    Scope.ENVIRONMENT,
    Scope.GLOBAL,
)


@dataclass(frozen=True, slots=True)
class VariableEntry:
    name: str
    value: Any
    scope: Scope
    origin: str
    sensitive: bool = False


class VariableManager:
    """Per-task variable scopes.

    Reads search ``request > runtime > collection > environment > global``.
    Writes default to the runtime scope (``set``) and never alter higher or
    lower layers implicitly.
    """

    def __init__(self, *, redactor: Redactor | None = None) -> None:
        self.redactor = redactor or Redactor()
        self._layers: dict[Scope, dict[str, VariableEntry]] = {scope: {} for scope in Scope}
        self._resolver = VariableResolver(self._find_entry, self.redactor)

    # -- layer management -------------------------------------------------

    def _coerce_scope(self, scope: Scope | str) -> Scope:
        try:
            return Scope(scope)
        except ValueError as exc:
            valid = ", ".join(item.value for item in Scope)
            raise VariableError(f"Unknown variable scope {scope!r}; expected one of: {valid}") from exc

    def set(
        self,
        name: str,
        value: Any,
        *,
        scope: Scope | str = Scope.RUNTIME,
        origin: str = "runtime",
        sensitive: bool = False,
    ) -> None:
        if not isinstance(name, str) or not name:
            raise VariableError("Variable name must be a non-empty string")
        target = self._coerce_scope(scope)
        sensitive = sensitive or self.redactor.is_sensitive_key(name)
        self._layers[target][name] = VariableEntry(
            name=name,
            value=copy.deepcopy(value),
            scope=target,
            origin=origin,
            sensitive=sensitive,
        )
        if sensitive:
            self.redactor.add_sensitive(value)

    def set_entry(self, entry: VariableEntry) -> None:
        """Insert a pre-built entry, preserving origin and sensitivity.

        Declared or heuristic sensitive field names force sensitivity even when
        the source entry was not marked, and register the value for redaction.
        """

        sensitive = entry.sensitive or self.redactor.is_sensitive_key(entry.name)
        self._layers[entry.scope][entry.name] = VariableEntry(
            name=entry.name,
            value=copy.deepcopy(entry.value),
            scope=entry.scope,
            origin=entry.origin,
            sensitive=sensitive,
        )
        if sensitive:
            self.redactor.add_sensitive(entry.value)

    def delete(self, name: str, *, scope: Scope | str | None = None) -> bool:
        if scope is None:
            target = Scope.RUNTIME
            layer = self._layers[target]
            return layer.pop(name, None) is not None
        target = self._coerce_scope(scope)
        return self._layers[target].pop(name, None) is not None

    def clear(self, scope: Scope | str | None = None) -> None:
        if scope is None:
            for layer in self._layers.values():
                layer.clear()
        else:
            self._layers[self._coerce_scope(scope)].clear()

    def entries(self, scope: Scope | str) -> dict[str, VariableEntry]:
        return dict(self._layers[self._coerce_scope(scope)])

    def runtime_export(self) -> dict[str, VariableEntry]:
        """Independent copy of the runtime layer for DAG passing."""

        return {
            name: VariableEntry(
                name=entry.name,
                value=copy.deepcopy(entry.value),
                scope=Scope.RUNTIME,
                origin=entry.origin,
                sensitive=entry.sensitive,
            )
            for name, entry in self._layers[Scope.RUNTIME].items()
        }

    # -- read access ------------------------------------------------------

    def _find_entry(self, name: str) -> VariableEntry | None:
        for scope in SCOPE_ORDER:
            entry = self._layers[scope].get(name)
            if entry is not None:
                return entry
        return None

    def find(self, name: str) -> VariableEntry | None:
        """Return the raw winning entry (unresolved)."""

        return self._find_entry(name)

    def origin(self, name: str) -> str | None:
        entry = self._find_entry(name)
        return entry.origin if entry else None

    def scope_of(self, name: str) -> Scope | None:
        entry = self._find_entry(name)
        return entry.scope if entry else None

    def has(self, name: str) -> bool:
        return self._find_entry(name) is not None

    def lookup(self, name: str) -> RenderedValue:
        return self._resolver.resolve(name)

    def get(self, name: str, default: Any = _SENTINEL, *, scope: Scope | str | None = None) -> Any:
        if scope is not None:
            target = self._coerce_scope(scope)
            entry = self._layers[target].get(name)
            if entry is None:
                if default is _SENTINEL:
                    raise UndefinedVariableError(f"Undefined variable {name!r} in scope {target.value!r}")
                return default
            if self._find_entry(name) is entry:
                return self._resolver.resolve(name).value
            scoped = VariableResolver(
                lambda child: entry if child == name else self._find_entry(child),
                self.redactor,
            )
            return scoped.lookup(name).value
        if not self.has(name):
            if default is _SENTINEL:
                raise UndefinedVariableError(f"Undefined variable {name!r}")
            return default
        return self._resolver.resolve(name).value

    def render(self, value: Any) -> Any:
        """Resolve templates in a string or nested structure."""

        return self._resolver.render(value).value

    def render_with_metadata(self, value: Any) -> RenderedValue:
        return self._resolver.render(value)

    def describe(self) -> list[dict[str, Any]]:
        """Metadata-only view of all entries (never includes raw values)."""

        rows: list[dict[str, Any]] = []
        for scope in SCOPE_ORDER:
            for name in sorted(self._layers[scope]):
                entry = self._layers[scope][name]
                rows.append(
                    {
                        "name": name,
                        "scope": entry.scope.value,
                        "origin": entry.origin,
                        "sensitive": entry.sensitive,
                    }
                )
        return rows
