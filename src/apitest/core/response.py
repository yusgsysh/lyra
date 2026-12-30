"""Read-only HTTP response model exposed to scripts as ``ctx.response``."""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any

from apitest.core.exceptions import ResponseDecodeError

_CHARSET_RE = re.compile(r"charset\s*=\s*[\"']?([A-Za-z0-9._-]+)", re.IGNORECASE)


class ResponseHeaders(Mapping[str, str]):
    """Case-insensitive, immutable response header mapping.

    Duplicate header names are combined with ``", "``; ``multi_items()`` keeps
    the original separate entries.
    """

    __slots__ = ("_index", "_order", "_raw")

    def __init__(self, headers: Mapping[str, str] | Iterable[tuple[str, str]] = ()) -> None:
        items = list(headers.items()) if isinstance(headers, Mapping) else list(headers)
        raw = tuple((str(name), str(value)) for name, value in items)
        object.__setattr__(self, "_raw", raw)
        index: dict[str, tuple[str, str]] = {}
        order: list[str] = []
        for name, value in self._raw:
            key = name.lower()
            if key in index:
                original, existing = index[key]
                index[key] = (original, f"{existing}, {value}")
            else:
                index[key] = (name, value)
                order.append(key)
        object.__setattr__(self, "_index", index)
        object.__setattr__(self, "_order", tuple(order))

    def __getitem__(self, name: str) -> str:
        return self._index[name.lower()][1]

    def __iter__(self) -> Iterator[str]:
        for key in self._order:
            yield self._index[key][0]

    def __len__(self) -> int:
        return len(self._order)

    def __contains__(self, name: object) -> bool:
        return isinstance(name, str) and name.lower() in self._index

    def __setattr__(self, name: str, value: object) -> None:
        raise AttributeError("ResponseHeaders is read-only")

    def __delattr__(self, name: str) -> None:
        raise AttributeError("ResponseHeaders is read-only")

    def get(self, name: str, default: Any = None) -> Any:
        item = self._index.get(name.lower())
        return item[1] if item is not None else default

    def multi_items(self) -> list[tuple[str, str]]:
        return list(self._raw)

    def lower_items(self) -> list[tuple[str, str]]:
        return [(name.lower(), value) for name, value in self._raw]

    def __repr__(self) -> str:
        return f"ResponseHeaders({dict(self.items())!r})"


@dataclass(frozen=True, slots=True)
class Response:
    """Immutable HTTP response.

    Attributes:
        status: Numeric HTTP status code.
        headers: Case-insensitive read-only header mapping.
        body: Raw response body bytes.
        elapsed: Last-attempt response time in seconds.
        url: Final URL after redirects.
        reason: HTTP reason phrase (may be empty).
        http_version: Protocol version string, e.g. ``HTTP/1.1``.
        cookies: Read-only mapping of cookie names visible to the chain jar.
    """

    status: int
    headers: ResponseHeaders
    body: bytes
    elapsed: float
    url: str = ""
    reason: str = ""
    http_version: str = ""
    cookies: Mapping[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not isinstance(self.headers, ResponseHeaders):
            object.__setattr__(self, "headers", ResponseHeaders(self.headers))
        if not isinstance(self.body, bytes):
            object.__setattr__(self, "body", bytes(self.body))
        object.__setattr__(self, "elapsed", float(self.elapsed))
        if not isinstance(self.cookies, MappingProxyType):
            object.__setattr__(self, "cookies", MappingProxyType(dict(self.cookies)))

    @property
    def text(self) -> str:
        """Decode the body using the Content-Type charset (UTF-8 fallback)."""

        charset = "utf-8"
        content_type = self.headers.get("content-type")
        if isinstance(content_type, str):
            match = _CHARSET_RE.search(content_type)
            if match:
                charset = match.group(1)
        try:
            return self.body.decode(charset, errors="replace")
        except LookupError:
            return self.body.decode("utf-8", errors="replace")

    def json(self) -> Any:
        """Parse the body as JSON.  Raises :class:`ResponseDecodeError` on failure."""

        try:
            return json.loads(self.text)
        except json.JSONDecodeError as exc:
            raise ResponseDecodeError(f"Response body is not valid JSON: {exc}") from exc

    @property
    def elapsed_ms(self) -> float:
        return self.elapsed * 1000.0

    @property
    def ok(self) -> bool:
        return 200 <= self.status < 400
