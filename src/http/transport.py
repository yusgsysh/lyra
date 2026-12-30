"""HTTPX client construction and transport-level helpers."""

from __future__ import annotations

from http.cookiejar import Cookie

import httpx

from lyra.http.cookies import cookies_from_list
from lyra.http.models import HTTPClientConfig


def build_client(config: HTTPClientConfig, cookies: list[Cookie] | None = None) -> httpx.Client:
    """Build an isolated HTTPX client for one execution chain/task."""

    return httpx.Client(
        timeout=config.timeout.to_httpx(),
        follow_redirects=config.follow_redirects,
        verify=config.verify,
        proxy=config.proxy,
        cookies=cookies_from_list(cookies or []),
        headers={"User-Agent": config.user_agent},
        trust_env=config.trust_env,
    )


def classify_transport_error(exc: httpx.HTTPError) -> tuple[str, bool, str]:
    """Return ``(kind, retryable, human_message)`` for an HTTPX exception."""

    if isinstance(exc, httpx.TimeoutException):
        return "timeout", True, f"request timed out ({type(exc).__name__})"
    if isinstance(exc, httpx.TooManyRedirects):
        return "too_many_redirects", False, "too many redirects"
    if isinstance(exc, httpx.ProxyError):
        return "proxy", False, f"proxy error: {exc}"
    if isinstance(exc, httpx.UnsupportedProtocol):
        return "unsupported_protocol", False, f"unsupported protocol: {exc}"
    if isinstance(exc, httpx.InvalidURL):
        return "invalid_url", False, f"invalid URL: {exc}"
    if isinstance(exc, httpx.ConnectError):
        text = str(exc).upper()
        if "SSL" in text or "CERTIFICATE" in text or "TLS" in text:
            return "tls", False, f"TLS connection error: {exc}"
        return "connect", True, f"connection error: {exc}"
    if isinstance(exc, httpx.RemoteProtocolError):
        return "protocol", True, f"remote protocol error: {exc}"
    if isinstance(exc, httpx.LocalProtocolError):
        return "protocol", False, f"local protocol error: {exc}"
    if isinstance(exc, httpx.NetworkError):
        return "network", True, f"network error: {exc}"
    if isinstance(exc, httpx.TransportError):
        return "transport", True, f"transport error: {exc}"
    return "http", False, f"HTTP error: {exc}"
