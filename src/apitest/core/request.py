"""Mutable runtime request model (``ctx.request``) and config rendering."""

from __future__ import annotations

import base64
from collections.abc import Iterable, Iterator, Mapping, MutableMapping
from dataclasses import dataclass, field
from typing import Any

from apitest.config import (
    ApiKeyAuth,
    AuthConfig,
    BasicAuth,
    BearerAuth,
    BodySpec,
    CustomAuth,
    HttpRequestSpec,
    MultipartFile,
    RequestConfig,
)
from apitest.core.exceptions import RequestBuildError
from apitest.utils.redaction import Redactor
from apitest.variables.manager import VariableManager


def _scalar_text(value: Any, label: str) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    if value is None:
        return ""
    raise RequestBuildError(f"{label} must resolve to a scalar string, got {type(value).__name__}")


class MutableHeaders(MutableMapping[str, str]):
    """Case-insensitive mutable headers preserving the last-used casing."""

    def __init__(self, initial: Mapping[str, Any] | Iterable[tuple[str, Any]] | None = None) -> None:
        self._data: dict[str, tuple[str, str]] = {}
        if initial is not None:
            items = initial.items() if isinstance(initial, Mapping) else initial
            for key, value in items:
                self[key] = value

    @staticmethod
    def _normalize(key: Any, value: Any) -> tuple[str, str, str]:
        if not isinstance(key, str) or not key.strip():
            raise ValueError("Header name must be a non-empty string")
        if isinstance(value, str):
            text = value
        elif isinstance(value, bool):
            text = "true" if value else "false"
        elif isinstance(value, (int, float)):
            text = str(value)
        else:
            raise ValueError(f"Header {key!r} value must be a string or scalar")
        return key.lower(), key, text

    def __getitem__(self, key: str) -> str:
        return self._data[key.lower()][1]

    def __setitem__(self, key: str, value: str) -> None:
        lower, original, text = self._normalize(key, value)
        self._data[lower] = (original, text)

    def __delitem__(self, key: str) -> None:
        del self._data[key.lower()]

    def __iter__(self) -> Iterator[str]:
        for original, _value in self._data.values():
            yield original

    def __len__(self) -> int:
        return len(self._data)

    def __contains__(self, key: object) -> bool:
        return isinstance(key, str) and key.lower() in self._data

    def copy(self) -> MutableHeaders:
        return MutableHeaders(self._data.values())


@dataclass
class FormBody:
    fields: dict[str, str | list[str]] = field(default_factory=dict)


@dataclass
class MultipartPart:
    file: str
    filename: str | None = None
    content_type: str | None = None


@dataclass
class MultipartBody:
    fields: dict[str, str | MultipartPart | list[str | MultipartPart]] = field(default_factory=dict)


@dataclass
class RawBody:
    content: str | bytes
    content_type: str | None = None


@dataclass
class FileBody:
    path: str
    filename: str | None = None
    content_type: str | None = None


class Request:
    """Mutable request exposed to scripts as ``ctx.request``.

    Scripts may assign to properties (``ctx.request.url = ...``) or use the
    convenience methods.  JSON bodies are plain Python objects; form,
    multipart, raw and file bodies use the body classes in this module.
    """

    def __init__(
        self,
        method: str = "GET",
        url: str = "",
        *,
        headers: Mapping[str, Any] | None = None,
        params: dict[str, Any] | None = None,
        body: Any = None,
        cookies: dict[str, str] | None = None,
    ) -> None:
        self.method: str = method.upper()
        self.url: str = url
        self.headers: MutableHeaders = MutableHeaders(headers or {})
        self.params: dict[str, Any] = dict(params or {})
        self.body: Any = body
        self.cookies: dict[str, str] = dict(cookies or {})

    # -- header / parameter helpers --------------------------------------

    def set_header(self, name: str, value: Any) -> None:
        self.headers[name] = value

    def remove_header(self, name: str) -> None:
        self.headers.pop(name, None)

    def set_url(self, url: str) -> None:
        self.url = url

    def set_method(self, method: str) -> None:
        self.method = method.upper()

    def set_param(self, name: str, value: Any) -> None:
        self.params[name] = value

    def remove_param(self, name: str) -> None:
        self.params.pop(name, None)

    def set_cookie(self, name: str, value: str) -> None:
        self.cookies[name] = value

    # -- body helpers -----------------------------------------------------

    def set_body(self, body: Any) -> None:
        """Set any body; plain objects are treated as JSON."""

        self.body = body

    def set_json(self, data: Any) -> None:
        self.body = data

    def set_form(self, fields: Mapping[str, Any]) -> None:
        self.body = FormBody(fields=dict(fields))

    def set_multipart(self, fields: Mapping[str, Any]) -> None:
        self.body = MultipartBody(fields=dict(fields))

    def set_raw(self, content: str | bytes, content_type: str | None = None) -> None:
        self.body = RawBody(content=content, content_type=content_type)

    def set_file(self, path: str, content_type: str | None = None, filename: str | None = None) -> None:
        self.body = FileBody(path=path, filename=filename, content_type=content_type)


# ---------------------------------------------------------------------------
# Rendering configuration into runtime objects
# ---------------------------------------------------------------------------


def _render_text(manager: VariableManager, value: Any, label: str) -> str:
    rendered = manager.render(value)
    return _scalar_text(rendered, label)


def _render_optional_text(manager: VariableManager, value: str | None, label: str) -> str | None:
    if value is None:
        return None
    return _render_text(manager, value, label)


def _render_param(value: Any, name: str) -> Any:
    if value is None:
        return None
    if isinstance(value, list):
        return [_scalar_text(item, f"query parameter {name!r}") for item in value]
    return _scalar_text(value, f"query parameter {name!r}")


def _render_form_item(value: Any, name: str) -> str | list[str]:
    if isinstance(value, list):
        return [_scalar_text(item, f"form field {name!r}") for item in value]
    return _scalar_text(value, f"form field {name!r}")


def _render_multipart_entry(value: Any, manager: VariableManager, name: str) -> str | MultipartPart:
    if isinstance(value, MultipartFile):
        file_path = _render_text(manager, value.file, f"multipart field {name!r} file")
        filename = _render_optional_text(manager, value.filename, f"multipart field {name!r} filename")
        content_type = _render_optional_text(
            manager, value.content_type, f"multipart field {name!r} content_type"
        )
        return MultipartPart(file=file_path, filename=filename, content_type=content_type)
    return _render_text(manager, value, f"multipart field {name!r}")


def _render_multipart_field(
    value: Any, manager: VariableManager, name: str
) -> str | MultipartPart | list[str | MultipartPart]:
    if isinstance(value, list):
        return [_render_multipart_entry(item, manager, name) for item in value]
    return _render_multipart_entry(value, manager, name)


def _render_body(spec: BodySpec, manager: VariableManager) -> Any:
    if "json_" in spec.model_fields_set:
        return manager.render(spec.json_)
    if "form" in spec.model_fields_set and spec.form is not None:
        fields: dict[str, str | list[str]] = {}
        for name, value in spec.form.items():
            fields[name] = _render_form_item(manager.render(value), name)
        return FormBody(fields=fields)
    if "multipart" in spec.model_fields_set and spec.multipart is not None:
        fields: dict[str, Any] = {}
        for name, value in spec.multipart.items():
            fields[name] = _render_multipart_field(manager.render(value), manager, name)
        return MultipartBody(fields=fields)
    if "raw" in spec.model_fields_set and spec.raw is not None:
        rendered = manager.render(spec.raw)
        content = rendered if isinstance(rendered, str) else _scalar_text(
            rendered, "raw body"
        )
        content_type = _render_optional_text(manager, spec.content_type, "raw body content_type")
        return RawBody(content=content, content_type=content_type)
    if "file" in spec.model_fields_set and spec.file is not None:
        path = _render_text(manager, spec.file, "file body path")
        content_type = _render_optional_text(manager, spec.content_type, "file body content_type")
        return FileBody(path=path, content_type=content_type)
    raise RequestBuildError("Request body configuration has no payload")  # pragma: no cover


def _apply_auth(
    auth: AuthConfig,
    request: Request,
    manager: VariableManager,
    redactor: Redactor,
) -> None:
    if isinstance(auth, BasicAuth):
        username = _render_text(manager, auth.username, "basic auth username")
        password = _render_text(manager, auth.password, "basic auth password")
        encoded = base64.b64encode(f"{username}:{password}".encode("utf-8")).decode("ascii")
        header = f"Basic {encoded}"
        request.headers["Authorization"] = header
        redactor.add_sensitive(password)
        redactor.add_sensitive(encoded)
        redactor.add_sensitive(header)
    elif isinstance(auth, BearerAuth):
        token = _render_text(manager, auth.token, "bearer token")
        header = f"Bearer {token}"
        request.headers["Authorization"] = header
        redactor.add_sensitive(token)
        redactor.add_sensitive(header)
    elif isinstance(auth, ApiKeyAuth):
        key = _render_text(manager, auth.key, "API key name")
        value = _render_text(manager, auth.value, "API key value")
        if auth.in_ == "header":
            request.headers[key] = value
        else:
            request.params[key] = value
        redactor.add_sensitive(value)
    elif isinstance(auth, CustomAuth):
        for name, raw_value in auth.headers.items():
            value = _render_text(manager, raw_value, f"custom auth header {name!r}")
            request.headers[name] = value
            redactor.add_sensitive(value)
        for name, raw_value in auth.params.items():
            value = _render_text(manager, raw_value, f"custom auth param {name!r}")
            request.params[name] = value
            redactor.add_sensitive(value)
    else:  # pragma: no cover - discriminated union guards this
        raise RequestBuildError(f"Unsupported auth type: {type(auth).__name__}")


def _default_content_type(body: Any, spec: BodySpec | None) -> str | None:
    configured = spec.content_type if spec is not None else None
    if isinstance(body, FormBody):
        return configured or "application/x-www-form-urlencoded"
    if isinstance(body, RawBody):
        return body.content_type or configured or "text/plain"
    if isinstance(body, FileBody):
        return body.content_type or configured or "application/octet-stream"
    if isinstance(body, MultipartBody):
        return None  # httpx must generate the multipart boundary
    if body is not None:
        return configured or "application/json"
    return None


def render_request(
    config: RequestConfig,
    manager: VariableManager,
    *,
    redactor: Redactor | None = None,
) -> Request:
    """Resolve variables and auth for a request configuration."""

    red = redactor or manager.redactor
    spec: HttpRequestSpec = config.request
    url = _render_text(manager, spec.url, "request URL")
    params: dict[str, Any] = {}
    for name, raw in spec.params.items():
        rendered = manager.render(raw)
        params[name] = _render_param(rendered, name)
    headers: dict[str, str] = {}
    for name, raw in spec.headers.items():
        headers[name] = _render_text(manager, raw, f"header {name!r}")
    cookies: dict[str, str] = {}
    for name, raw in spec.cookies.items():
        cookies[name] = _render_text(manager, raw, f"cookie {name!r}")
    body: Any = None
    if spec.body is not None:
        body = _render_body(spec.body, manager)
    request = Request(
        spec.method,
        url,
        headers=headers,
        params=params,
        body=body,
        cookies=cookies,
    )
    default_ct = _default_content_type(body, spec.body)
    if default_ct and "Content-Type" not in request.headers:
        request.headers["Content-Type"] = default_ct
    if spec.auth is not None:
        _apply_auth(spec.auth, request, manager, red)
    return request
