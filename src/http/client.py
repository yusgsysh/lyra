"""High-level HTTP client: request building, retries, logging and response mapping."""

from __future__ import annotations

import json
import mimetypes
import time
import uuid
from collections.abc import Mapping
from dataclasses import dataclass, field
from http.cookiejar import Cookie
from pathlib import Path
from typing import Any, BinaryIO
from urllib.parse import urlencode

import httpx
from lyra.core.exceptions import HTTPTransportError, RequestBuildError
from lyra.core.request import (
    FileBody,
    FormBody,
    MultipartBody,
    MultipartPart,
    RawBody,
    Request,
)
from lyra.core.response import Response, ResponseHeaders
from lyra.http.cookies import cookie_dict, cookie_list
from lyra.http.models import HTTPClientConfig, HTTPResult
from lyra.http.transport import build_client, classify_transport_error
from lyra.utils.logging import ContextLogger
from lyra.utils.paths import resolve_project_path
from lyra.utils.redaction import Redactor


def _query_text(value: Any, name: str) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    raise RequestBuildError(f"Query parameter {name!r} has unsupported value type {type(value).__name__}")


def _format_params(params: dict[str, Any]) -> list[tuple[str, str]]:
    pairs: list[tuple[str, str]] = []
    for name, value in params.items():
        if value is None:
            continue
        if isinstance(value, list):
            for item in value:
                if item is None:
                    continue
                pairs.append((str(name), _query_text(item, name)))
        else:
            pairs.append((str(name), _query_text(value, name)))
    return pairs


def _open_body_file(
    root: Path,
    raw_path: str,
    label: str,
    *,
    max_bytes: int | None = None,
    used_bytes: int = 0,
) -> tuple[BinaryIO, int]:
    try:
        path = resolve_project_path(root, raw_path, must_exist=True)
    except Exception as exc:
        raise RequestBuildError(f"{label}: {exc}") from exc
    if not path.is_file():
        raise RequestBuildError(f"{label}: {raw_path!r} is not a regular file")
    try:
        size = path.stat().st_size
    except OSError as exc:
        raise RequestBuildError(f"{label}: cannot stat {raw_path!r}: {exc}") from exc
    if max_bytes is not None and used_bytes + size > max_bytes:
        raise RequestBuildError(
            f"{label}: upload size {used_bytes + size} bytes exceeds "
            f"max_upload_bytes={max_bytes}"
        )
    try:
        handle = path.open("rb")
    except OSError as exc:
        raise RequestBuildError(f"{label}: cannot open {raw_path!r}: {exc}") from exc
    return handle, size


def _ensure_content_type(headers: dict[str, str], value: str | None) -> None:
    if value is None:
        return
    if not any(key.lower() == "content-type" for key in headers):
        headers["Content-Type"] = value


def _drop_header(headers: dict[str, str], name: str) -> None:
    for key in [key for key in headers if key.lower() == name.lower()]:
        del headers[key]


def _encode_body(
    request: Request,
    root: Path,
    headers: dict[str, str],
    handles: list[BinaryIO],
    *,
    max_upload_bytes: int | None = None,
) -> dict[str, Any]:
    """Return keyword arguments for ``httpx.Client.build_request``.

    File bodies and multipart attachments are streamed from open binary handles
    (tracked in ``handles`` so the caller closes them after each attempt).
    """

    body = request.body
    if body is None:
        return {}
    if isinstance(body, FormBody):
        pairs: list[tuple[str, str]] = []
        for name, value in body.fields.items():
            items = value if isinstance(value, list) else [value]
            for item in items:
                pairs.append((str(name), _query_text(item, name)))
        _ensure_content_type(headers, "application/x-www-form-urlencoded")
        return {"content": urlencode(pairs).encode("utf-8")}
    if isinstance(body, MultipartBody):
        # HTTPX must generate the boundary itself.
        _drop_header(headers, "Content-Type")
        fields: dict[str, str | list[str]] = {}
        files: list[tuple[str, tuple[str, BinaryIO, str]]] = []
        file_bytes = 0
        for name, value in body.fields.items():
            items = value if isinstance(value, list) else [value]
            for item in items:
                if isinstance(item, MultipartPart):
                    handle, size = _open_body_file(
                        root,
                        item.file,
                        f"multipart field {name!r}",
                        max_bytes=max_upload_bytes,
                        used_bytes=file_bytes,
                    )
                    handles.append(handle)
                    file_bytes += size
                    filename = item.filename or Path(item.file).name
                    content_type = (
                        item.content_type
                        or mimetypes.guess_type(filename)[0]
                        or "application/octet-stream"
                    )
                    files.append((str(name), (filename, handle, content_type)))
                else:
                    text_value = _query_text(item, name)
                    if name in fields:
                        existing = fields[name]
                        if isinstance(existing, list):
                            existing.append(text_value)
                        else:
                            fields[name] = [existing, text_value]
                    else:
                        fields[name] = text_value
        if files:
            return {"data": fields, "files": files}
        # HTTPX treats an empty `files` list as a plain form.  Encode text-only
        # multipart bodies explicitly so the declared multipart mode is honored.
        boundary = "lyra-" + uuid.uuid4().hex
        chunks: list[bytes] = []
        for name, value in fields.items():
            items = value if isinstance(value, list) else [value]
            escaped_name = (
                name.replace("\\", "\\\\").replace('"', '\\"').replace("\r", "").replace("\n", "")
            )
            for item in items:
                chunks.append(
                    (
                        f"--{boundary}\r\n"
                        f'Content-Disposition: form-data; name="{escaped_name}"\r\n\r\n'
                        f"{item}\r\n"
                    ).encode()
                )
        chunks.append(f"--{boundary}--\r\n".encode("ascii"))
        headers["Content-Type"] = f"multipart/form-data; boundary={boundary}"
        return {"content": b"".join(chunks)}
    if isinstance(body, RawBody):
        content = body.content.encode("utf-8") if isinstance(body.content, str) else bytes(body.content)
        _ensure_content_type(headers, body.content_type or "text/plain")
        return {"content": content}
    if isinstance(body, FileBody):
        handle, _size = _open_body_file(
            root,
            body.path,
            "file body",
            max_bytes=max_upload_bytes,
        )
        handles.append(handle)
        filename = body.filename or Path(body.path).name
        content_type = (
            body.content_type
            or mimetypes.guess_type(filename)[0]
            or "application/octet-stream"
        )
        _ensure_content_type(headers, content_type)
        # A binary file object is streamed by HTTPX and gets Content-Length from fileno().
        return {"content": handle}
    # Plain Python values are JSON.
    try:
        payload = json.dumps(body, ensure_ascii=False).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise RequestBuildError(f"Request body is not JSON serializable: {exc}") from exc
    _ensure_content_type(headers, "application/json")
    return {"content": payload}


@dataclass
class PreparedRequest:
    """One replayable HTTPX request plus file handles owned by this attempt."""

    request: httpx.Request
    _handles: list[BinaryIO] = field(default_factory=list)

    def close(self) -> None:
        for handle in self._handles:
            try:
                handle.close()
            except OSError:  # pragma: no cover - defensive
                pass
        self._handles.clear()

    def __enter__(self) -> PreparedRequest:
        return self

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        self.close()


def prepare_httpx_request(
    client: httpx.Client,
    request: Request,
    root: Path,
    *,
    max_upload_bytes: int | None = None,
) -> PreparedRequest:
    """Build a fresh HTTPX request; callers must close it after sending."""

    if not isinstance(request.url, str) or not request.url.strip():
        raise RequestBuildError("Request URL is empty")
    if not isinstance(request.method, str) or not request.method.strip():
        raise RequestBuildError("Request method is empty")
    if not isinstance(request.headers, Mapping):
        raise RequestBuildError("Request headers must be a mapping")
    if not isinstance(request.params, Mapping):
        raise RequestBuildError("Request params must be a mapping")
    if not isinstance(request.cookies, Mapping):
        raise RequestBuildError("Request cookies must be a mapping")
    headers = {str(key): str(value) for key, value in request.headers.items()}
    params = _format_params(dict(request.params))
    handles: list[BinaryIO] = []
    try:
        kwargs = _encode_body(
            request,
            root,
            headers,
            handles,
            max_upload_bytes=max_upload_bytes,
        )
        cookies = {str(k): str(v) for k, v in request.cookies.items()} if request.cookies else None
        try:
            httpx_request = client.build_request(
                request.method.upper(),
                request.url,
                params=params or None,
                headers=headers,
                cookies=cookies,
                **kwargs,
            )
        except RequestBuildError:
            raise
        except httpx.InvalidURL as exc:
            raise RequestBuildError(f"Invalid request URL: {exc}") from exc
        except (httpx.HTTPError, ValueError, TypeError) as exc:
            raise RequestBuildError(f"Failed to build HTTP request: {exc}") from exc
    except BaseException:
        for handle in handles:
            try:
                handle.close()
            except OSError:  # pragma: no cover - defensive
                pass
        raise
    return PreparedRequest(httpx_request, handles)


def build_httpx_request(
    client: httpx.Client,
    request: Request,
    root: Path,
    *,
    max_upload_bytes: int | None = None,
) -> httpx.Request:
    """Convert the mutable runtime request into an HTTPX request.

    Prefer :func:`prepare_httpx_request` when uploading files so handles are
    closed deterministically after the request is sent.
    """

    prepared = prepare_httpx_request(
        client,
        request,
        root,
        max_upload_bytes=max_upload_bytes,
    )
    prepared.request.extensions["lyra_prepared_handles"] = prepared._handles
    return prepared.request


class HTTPClient:
    """Per-task HTTP client.  Create one per task execution for isolation."""

    def __init__(
        self,
        config: HTTPClientConfig,
        *,
        root: Path,
        cookies: list[Cookie] | None,
        logger: ContextLogger,
        redactor: Redactor,
    ) -> None:
        self.config = config
        self.root = root
        self.logger = logger
        self.redactor = redactor
        self.client = build_client(config, cookies or [])
        self._closed = False

    def __enter__(self) -> HTTPClient:
        return self

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        self.close()

    def close(self) -> None:
        if not self._closed:
            self._closed = True
            self.client.close()

    def snapshot_cookies(self) -> list[Cookie]:
        return cookie_list(self.client.cookies)

    def cookie_dict(self) -> dict[str, str]:
        return cookie_dict(self.client.cookies)

    def send(self, request: Request, *, deadline: float | None = None) -> HTTPResult:
        """Send a request with retries; each attempt rebuilds the request object."""

        method = request.method.upper()
        allowed = self.config.retry.allowed_attempts(method)
        safe_url = self.redactor.redact_url(request.url)
        total_start = time.monotonic()
        last_error: HTTPTransportError | None = None

        for attempt in range(1, allowed + 1):
            remaining: float | None = None
            if deadline is not None:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise HTTPTransportError(
                        f"Run timeout exceeded before {method} request could be sent",
                        kind="run_timeout",
                        attempts=attempt - 1,
                    )
                timeout_conf = self.config.timeout.capped(remaining)
            else:
                timeout_conf = self.config.timeout
            self.logger.debug(
                "HTTP %s %s (attempt %d/%d)", method, safe_url, attempt, allowed
            )
            attempt_start = time.monotonic()
            # Rebuild the HTTPX request for every attempt.  This keeps retries
            # replayable (including file uploads opened fresh from disk).
            with prepare_httpx_request(
                self.client,
                request,
                self.root,
                max_upload_bytes=self.config.max_upload_bytes,
            ) as prepared:
                httpx_request = prepared.request
                httpx_request.extensions["timeout"] = timeout_conf.to_httpx().as_dict()
                try:
                    response = self.client.send(
                        httpx_request,
                        follow_redirects=self.config.follow_redirects,
                    )
                except httpx.HTTPError as exc:
                    kind, retryable, message = classify_transport_error(exc)
                    can_retry = retryable and attempt < allowed
                    if can_retry and deadline is not None and deadline - time.monotonic() <= 0:
                        can_retry = False
                    if can_retry:
                        wait = self.config.retry.delay_for(attempt)
                        if deadline is not None:
                            wait = min(wait, max(deadline - time.monotonic(), 0.0))
                        self.logger.warning(
                            "Retrying %s %s in %.3gs (next attempt %d/%d): %s",
                            method, safe_url, wait, attempt + 1, allowed, message,
                        )
                        if wait > 0:
                            time.sleep(wait)
                        continue
                    prefix = f"HTTP request failed after {attempt} attempt(s)" if attempt > 1 else "HTTP request failed"
                    last_error = HTTPTransportError(
                        f"{prefix}: {message}",
                        kind=kind,
                        attempts=attempt,
                        cause_type=type(exc).__name__,
                    )
                    last_error.__cause__ = exc
                    raise last_error from exc
                attempt_elapsed = max(time.monotonic() - attempt_start, 0.0)
                # Persist Set-Cookie headers even if the transport already did.
                self.client.cookies.extract_cookies(response)
                if response.status_code in self.config.retry.retry_statuses and attempt < allowed:
                    remaining_budget = (
                        None if deadline is None else deadline - time.monotonic()
                    )
                    if remaining_budget is None or remaining_budget > 0:
                        wait = self.config.retry.delay_for(attempt)
                        if remaining_budget is not None:
                            wait = min(wait, max(remaining_budget, 0.0))
                        self.logger.warning(
                            "Retrying %s %s after HTTP %d in %.3gs (next attempt %d/%d)",
                            method, safe_url, response.status_code, wait, attempt + 1, allowed,
                        )
                        if wait > 0:
                            time.sleep(wait)
                        continue
                measured = max(time.monotonic() - total_start, 0.0)
                if response.elapsed is not None:
                    response_elapsed = max(response.elapsed.total_seconds(), 0.0)
                else:
                    response_elapsed = attempt_elapsed
                headers = ResponseHeaders(response.headers.multi_items())
                result = Response(
                    status=response.status_code,
                    headers=headers,
                    body=response.content,
                    elapsed=response_elapsed,
                    url=str(response.url),
                    reason=response.reason_phrase,
                    http_version=response.http_version,
                    cookies=self.cookie_dict(),
                )
                self.logger.debug(
                    "HTTP %s %s -> %d in %.1f ms (attempts: %d)",
                    method, safe_url, response.status_code, measured * 1000, attempt,
                )
                return HTTPResult(
                    response=result,
                    attempts=attempt,
                    duration_ms=measured * 1000,
                    response_time_ms=response_elapsed * 1000,
                )

        # The loop either returns or raises; this is only a defensive fallback.
        raise last_error or HTTPTransportError("HTTP request failed")  # pragma: no cover
