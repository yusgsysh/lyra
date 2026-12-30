"""Low-level ``{{variable}}`` scanning, rendering and stringification."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any, Protocol

VARIABLE_NAME_PATTERN = r"[A-Za-z_][A-Za-z0-9_.-]*"
_TEMPLATE_RE = re.compile(r"\{\{\s*(" + VARIABLE_NAME_PATTERN + r")\s*\}\}")
_WHOLE_TEMPLATE_RE = re.compile(r"^\s*\{\{\s*(" + VARIABLE_NAME_PATTERN + r")\s*\}\}\s*$")


@dataclass(frozen=True, slots=True)
class RenderedValue:
    value: Any
    sensitive: bool = False


class Lookup(Protocol):
    def __call__(self, name: str) -> RenderedValue: ...


def extract_variable_names(value: Any) -> list[str]:
    """Return variable names referenced by a string or nested structure."""

    names: list[str] = []

    def walk(item: Any) -> None:
        if isinstance(item, str):
            for match in _TEMPLATE_RE.finditer(item):
                names.append(match.group(1))
        elif isinstance(item, dict):
            for key, sub in item.items():
                walk(key)
                walk(sub)
        elif isinstance(item, (list, tuple)):
            for sub in item:
                walk(sub)

    walk(value)
    return names


def stringify_value(value: Any) -> str:
    """Convert a resolved variable to text for mixed-string interpolation."""

    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, str):
        return value
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, (dict, list, tuple)):
        return json.dumps(value, ensure_ascii=False, default=str)
    if isinstance(value, (bytes, bytearray)):
        return bytes(value).decode("utf-8", errors="replace")
    return str(value)


def render_string(text: str, lookup: Lookup) -> RenderedValue:
    """Render templates in a string.

    * If the whole string is a single ``{{name}}`` placeholder, the variable's
      native value (number, object, list, ...) is returned unchanged.
    * Otherwise every placeholder is stringified and interpolated.
    """

    whole = _WHOLE_TEMPLATE_RE.match(text)
    if whole:
        return lookup(whole.group(1))
    sensitive = False
    pieces: list[str] = []
    last = 0
    for match in _TEMPLATE_RE.finditer(text):
        pieces.append(text[last : match.start()])
        resolved = lookup(match.group(1))
        sensitive = sensitive or resolved.sensitive
        pieces.append(stringify_value(resolved.value))
        last = match.end()
    if last == 0:
        return RenderedValue(text, False)
    pieces.append(text[last:])
    return RenderedValue("".join(pieces), sensitive)


def render_value(value: Any, lookup: Lookup) -> RenderedValue:
    """Recursively render templates inside dicts, lists, tuples and strings."""

    if isinstance(value, str):
        return render_string(value, lookup)
    if isinstance(value, dict):
        result: dict[Any, Any] = {}
        sensitive = False
        for key, item in value.items():
            rendered = render_value(item, lookup)
            result[key] = rendered.value
            sensitive = sensitive or rendered.sensitive
        return RenderedValue(result, sensitive)
    if isinstance(value, list):
        items: list[Any] = []
        sensitive = False
        for item in value:
            rendered = render_value(item, lookup)
            items.append(rendered.value)
            sensitive = sensitive or rendered.sensitive
        return RenderedValue(items, sensitive)
    if isinstance(value, tuple):
        rendered = render_value(list(value), lookup)
        return RenderedValue(tuple(rendered.value), rendered.sensitive)
    return RenderedValue(value, False)
