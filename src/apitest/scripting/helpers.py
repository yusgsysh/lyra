"""Small, dependency-free helpers useful in Python test scripts."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from apitest.crypto.encoding import to_bytes, to_text

__all__ = ["canonical_json", "get_json_path", "load_json_file", "to_bytes", "to_text"]

_MISSING = object()


def canonical_json(data: Any, *, ensure_ascii: bool = False) -> str:
    """Compact JSON with sorted keys - handy as a signing payload."""

    return json.dumps(
        data,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=ensure_ascii,
        default=str,
    )


def get_json_path(data: Any, path: str, default: Any = _MISSING) -> Any:
    """Extract a dot/bracket path (``data.items[0].id``) from parsed JSON."""

    from apitest.core.assertions import lookup_json_path

    found, value = lookup_json_path(data, path)
    if not found:
        if default is _MISSING:
            raise KeyError(f"JSON path {path!r} not found")
        return default
    return value


def load_json_file(path: str | Path, *, encoding: str = "utf-8") -> Any:
    """Read and parse a JSON file (for keys, fixtures, payload templates)."""

    return json.loads(Path(path).read_text(encoding=encoding))
