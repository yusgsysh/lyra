"""Script hook invocation and lifecycle error classification.

Fixed lifecycle for every request::

    load request -> resolve variables -> pre_request -> build HTTP request
    -> send -> receive response -> post_response -> extract -> test
    -> declarative assertions -> result

Hook failures are always classified as script errors (never HTTP failures) and
therefore never trigger HTTP retries.
"""

from __future__ import annotations

import traceback
from dataclasses import dataclass

from lyra.config import ScriptRef
from lyra.core.assertions import AssertionResult
from lyra.core.context import ExecutionContext
from lyra.core.exceptions import ScriptLoadError
from lyra.core.result import ErrorCategory, ErrorInfo
from lyra.scripting.loader import ScriptLoader


@dataclass(slots=True)
class HookOutcome:
    ran: bool = False
    error: ErrorInfo | None = None
    assertion: AssertionResult | None = None


def format_exception_brief(exc: BaseException, *, include_source: bool = False) -> str:
    """Concise traceback; source lines are omitted so literals cannot leak."""

    if include_source:
        return "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
    frames = traceback.extract_tb(exc.__traceback__)
    lines = [f'  File "{frame.filename}", line {frame.lineno}, in {frame.name}' for frame in frames]
    lines.append(f"{type(exc).__name__}: {exc}")
    return "\n".join(lines)


def invoke_hook(
    loader: ScriptLoader,
    script: ScriptRef | str | None,
    hook: str,
    ctx: ExecutionContext,
    *,
    scope: str | None = None,
) -> HookOutcome:
    """Load and call ``hook(ctx)`` from ``script``.

    * Required (default) missing script file or hook function -> ``ScriptLoadError``.
    * Optional references (``optional: true``) skip missing files/hooks.
    * ``AssertionError`` in ``test`` -> failed test assertion.
    * Any other exception (and AssertionError in pre/post) -> script error.
    """

    if isinstance(script, ScriptRef):
        script_path: str | None = script.path
        optional = script.optional
    else:
        script_path = script
        optional = False
    try:
        func = loader.get_hook(
            script_path,
            hook,
            optional=optional,
            scope=scope,
        )
    except ScriptLoadError as exc:
        return HookOutcome(
            ran=False,
            error=ErrorInfo(
                type="ScriptLoadError",
                category=ErrorCategory.SCRIPT.value,
                message=exc.message,
                phase=hook,
                traceback=exc.traceback,
                code=exc.code,
            ),
        )
    if func is None:
        return HookOutcome(ran=False)
    try:
        func(ctx)
    except AssertionError as exc:
        detail = str(exc).strip()
        message = detail or "AssertionError: test assertion failed"
        if hook == "test":
            return HookOutcome(
                ran=True,
                assertion=AssertionResult(
                    kind="test",
                    target="test(ctx)",
                    passed=False,
                    message=message,
                ),
            )
        return HookOutcome(
            ran=True,
            error=ErrorInfo(
                type="AssertionError",
                category=ErrorCategory.SCRIPT.value,
                message=message,
                phase=hook,
                traceback=format_exception_brief(exc),
            ),
        )
    except BaseException as exc:  # noqa: BLE001 - script failures must never crash the scheduler
        return HookOutcome(
            ran=True,
            error=ErrorInfo(
                type=type(exc).__name__,
                category=ErrorCategory.SCRIPT.value,
                message=f"{type(exc).__name__}: {exc}",
                phase=hook,
                traceback=format_exception_brief(exc),
            ),
        )
    if hook == "test":
        return HookOutcome(
            ran=True,
            assertion=AssertionResult(
                kind="test",
                target="test(ctx)",
                passed=True,
                message="Python test hook passed",
            ),
        )
    return HookOutcome(ran=True)
