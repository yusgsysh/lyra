"""Execution context passed to Python hooks as ``ctx``."""

from __future__ import annotations

from typing import Any

from apitest.config import RequestConfig
from apitest.core.request import Request
from apitest.core.response import Response
from apitest.scripting.crypto import CryptoKit
from apitest.utils.logging import ContextLogger


class ExecutionContext:
    """The ``ctx`` object available in ``pre_request``, ``post_response`` and ``test``.

    ``ctx.request`` is mutable; scripts may change its URL, method, headers,
    query parameters, cookies and body.  ``ctx.response`` is a read-only
    :class:`~apitest.core.response.Response` bound after the HTTP exchange (it
    is ``None`` during ``pre_request``).  Neither attribute can be reassigned.
    """

    __slots__ = ("_request", "_response", "vars", "env", "crypto", "logger", "config", "data")

    def __init__(
        self,
        *,
        request: Request,
        config: RequestConfig,
        vars: Any,
        env: Any,
        logger: ContextLogger,
        crypto: CryptoKit | None = None,
        data: dict[str, Any] | None = None,
    ) -> None:
        self._request = request
        self._response: Response | None = None
        self.vars = vars
        self.env = env
        self.crypto = crypto or CryptoKit()
        self.logger = logger
        self.config = config
        self.data: dict[str, Any] = data if data is not None else {}

    @property
    def request(self) -> Request:
        return self._request

    @request.setter
    def request(self, value: Request) -> None:
        raise AttributeError(
            "ctx.request cannot be reassigned; mutate its fields or use set_header()/set_url()/..."
        )

    @property
    def response(self) -> Response | None:
        return self._response

    @response.setter
    def response(self, value: Response | None) -> None:
        raise AttributeError("ctx.response is read-only")

    def _bind_response(self, response: Response) -> None:
        """Framework-internal: attach the immutable response before post hooks."""

        self._response = response
