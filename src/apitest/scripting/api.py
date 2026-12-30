"""Public Python scripting API.

A script file is an ordinary Python module.  It may define any subset of:

``pre_request(ctx)``
    Runs after variables are resolved and before the HTTP exchange.  Mutate
    ``ctx.request`` here.  An exception aborts the request.

``post_response(ctx)``
    Runs after the response is received and before extraction.  ``ctx.response``
    is read-only.  An exception is recorded as a script error; extraction,
    ``test`` and declarative assertions still run.

``test(ctx)``
    Runs after extraction.  Use normal ``assert`` statements.  ``AssertionError``
    is recorded as a failed test assertion; any other exception is a script
    error.  Declarative assertions run afterwards.

Scripts can import helper modules with normal Python imports, for example
``from scripts.signing import sign_payload``.  The project root is placed on
``sys.path`` for the duration of a run.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol

from apitest.config import RequestConfig
from apitest.core.context import ExecutionContext
from apitest.core.request import (
    FileBody,
    FormBody,
    MultipartBody,
    MultipartPart,
    RawBody,
    Request,
)
from apitest.core.response import Response
from apitest.core.variables import Scope
from apitest.variables.manager import VariableManager

HOOK_NAMES: tuple[str, str, str] = ("pre_request", "post_response", "test")


class ScriptHook(Protocol):
    def __call__(self, ctx: ExecutionContext) -> Any: ...


ScriptFunction = Callable[[ExecutionContext], Any]


@dataclass(frozen=True)
class AvailableHooks:
    """Description of the fixed per-request lifecycle hooks."""

    pre_request: str = "pre_request"
    post_response: str = "post_response"
    test: str = "test"


__all__ = [
    "AvailableHooks",
    "ExecutionContext",
    "FileBody",
    "FormBody",
    "HOOK_NAMES",
    "MultipartBody",
    "MultipartPart",
    "RawBody",
    "Request",
    "RequestConfig",
    "Response",
    "Scope",
    "ScriptFunction",
    "ScriptHook",
    "VariableManager",
]
