"""Single-request execution lifecycle and run setup."""

from __future__ import annotations

import copy
import logging
import time
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from http.cookiejar import Cookie
from pathlib import Path
from typing import Any

from lyra.config import RequestConfig
from lyra.core.assertions import AssertionResult, evaluate_assertions, extract_value
from lyra.core.collection import TaskSpec
from lyra.core.exceptions import (
    ConfigError,
    ExtractionError,
    HTTPTransportError,
    LyraError,
    RequestBuildError,
    VariableError,
)
from lyra.core.project import LoadedProject
from lyra.core.request import Request, render_request
from lyra.core.result import ErrorCategory, ErrorInfo, TaskResult, TaskStatus
from lyra.core.secrets import SecretManager
from lyra.engine.lifecycle import format_exception_brief, invoke_hook
from lyra.http.client import HTTPClient
from lyra.http.models import HTTPClientConfig, RetryPolicy, Timeout
from lyra.scripting.context import build_script_context
from lyra.scripting.loader import ScriptLoader
from lyra.utils.logging import ContextLogger, configure_logging
from lyra.utils.paths import resolve_project_path
from lyra.utils.redaction import Redactor
from lyra.variables.manager import Scope, VariableEntry, VariableManager


@dataclass
class RunSetup:
    """Everything a run needs beyond CLI filter/worker options."""

    loaded: LoadedProject
    secrets: SecretManager
    redactor: Redactor
    logger: logging.Logger
    loader: ScriptLoader
    cli_vars: dict[str, Any]

    @property
    def root(self) -> Path:
        return self.loaded.root


def build_run_setup(
    loaded: LoadedProject,
    *,
    cli_vars: dict[str, Any] | None = None,
    cli_secrets: dict[str, str] | None = None,
    redactor: Redactor | None = None,
    logger: logging.Logger | None = None,
    loader: ScriptLoader | None = None,
    verbose: bool = False,
    passphrase: str | None = None,
) -> RunSetup:
    """Resolve secrets and assemble the shared run objects.

    The caller owns ``loader`` (use ``with ScriptLoader(root) as loader``).
    If omitted, one is created and the caller should close ``setup.loader``.
    """

    redact = redactor or Redactor()
    declared_sensitive: list[str] = list(loaded.config.sensitive_fields)
    if loaded.environment is not None:
        declared_sensitive.extend(loaded.environment.sensitive_fields)
    for task in loaded.tasks:
        declared_sensitive.extend(task.request.sensitive_fields)
        declared_sensitive.extend(task.collection_sensitive_fields)
    for name in declared_sensitive:
        redact.add_sensitive_key(name)
    cli_var_values = dict(cli_vars or {})
    for name, value in cli_var_values.items():
        if redact.is_sensitive_key(name):
            redact.add_sensitive(value)
    cli_secret_values = dict(cli_secrets or {})
    run_logger = logger or configure_logging(redact, verbose=verbose)
    script_loader = loader or ScriptLoader(loaded.root)
    declarations = loaded.environment.secrets if loaded.environment is not None else {}
    secrets = SecretManager.load(
        root=loaded.root,
        declarations=declarations,
        cli_secrets=cli_secret_values,
        dotenv=loaded.dotenv,
        secrets_file=loaded.secrets_file,
        redactor=redact,
        passphrase=passphrase,
    )
    return RunSetup(
        loaded=loaded,
        secrets=secrets,
        redactor=redact,
        logger=run_logger,
        loader=script_loader,
        cli_vars=cli_var_values,
    )


def _error_from_exception(
    exc: BaseException,
    *,
    phase: str,
    category: ErrorCategory,
    include_traceback: bool = False,
) -> ErrorInfo:
    if isinstance(exc, LyraError):
        message = exc.message
        code = exc.code
    else:
        message = f"{type(exc).__name__}: {exc}"
        code = None
    return ErrorInfo(
        type=type(exc).__name__,
        category=category.value,
        message=message,
        phase=phase,
        traceback=format_exception_brief(exc) if include_traceback else None,
        code=code,
    )


def _register_sensitive_request_values(request: Request, redactor: Redactor) -> None:
    """Register credential-like final request header/query/cookie values.

    This catches secrets configured directly in headers (e.g. a hard-coded
    Authorization value) so they are masked if they appear in logs or reports.
    """

    for name, value in request.headers.items():
        if redactor.is_sensitive_key(name):
            redactor.add_sensitive(value)
    for name, value in request.params.items():
        if not redactor.is_sensitive_key(name):
            continue
        if isinstance(value, list):
            for item in value:
                redactor.add_sensitive(item)
        else:
            redactor.add_sensitive(value)
    for name, value in request.cookies.items():
        if redactor.is_sensitive_key(name):
            redactor.add_sensitive(value)


class RequestExecutor:
    """Execute one request according to the fixed lifecycle."""

    def __init__(self, setup: RunSetup) -> None:
        self.setup = setup
        self.settings = setup.loaded.config.settings

    # -- context setup ----------------------------------------------------

    def _build_manager(
        self, task: TaskSpec, runtime_entries: dict[str, VariableEntry]
    ) -> VariableManager:
        manager = VariableManager(redactor=self.setup.redactor)
        for name, value in self.setup.loaded.config.variables.items():
            manager.set(
                name,
                value,
                scope=Scope.GLOBAL,
                origin="global",
                sensitive=self.setup.redactor.is_sensitive_key(name),
            )
        for entry in self.setup.loaded.environment_entries.values():
            manager.set_entry(entry)
        for name, value in self.setup.secrets.values_for_environment().items():
            manager.set(
                name,
                value,
                scope=Scope.ENVIRONMENT,
                origin="secret",
                sensitive=True,
            )
        for name, value in task.collection_variables.items():
            manager.set(
                name,
                value,
                scope=Scope.COLLECTION,
                origin=f"collection:{task.collection_name}" if task.collection_name else "collection",
                sensitive=self.setup.redactor.is_sensitive_key(name),
            )
        for entry in runtime_entries.values():
            manager.set_entry(entry)
        for name, value in task.request.variables.items():
            manager.set(
                name,
                value,
                scope=Scope.REQUEST,
                origin="request",
                sensitive=self.setup.redactor.is_sensitive_key(name),
            )
        return manager

    def _client_config(self, request_config: RequestConfig) -> HTTPClientConfig:
        spec = request_config.request
        settings = self.settings
        timeout_value = spec.timeout if spec.timeout is not None else settings.timeout
        retry_value = spec.retry if spec.retry is not None else settings.retry
        follow = spec.follow_redirects if spec.follow_redirects is not None else settings.follow_redirects
        verify: bool | str = spec.verify_tls if spec.verify_tls is not None else settings.verify_tls
        if isinstance(verify, str):
            try:
                ca_path = resolve_project_path(self.setup.root, verify, must_exist=True)
            except LyraError as exc:
                raise ConfigError(f"Invalid TLS CA bundle path: {exc.message}") from exc
            if not ca_path.is_file():
                raise ConfigError(f"Invalid TLS CA bundle path: not a file: {verify}")
            verify = str(ca_path)
        proxy = spec.proxy if spec.proxy is not None else settings.proxy
        trust_env = spec.trust_env if spec.trust_env is not None else settings.trust_env
        max_upload_bytes = (
            spec.max_upload_bytes
            if spec.max_upload_bytes is not None
            else settings.max_upload_bytes
        )
        return HTTPClientConfig(
            timeout=Timeout.from_config(timeout_value),
            retry=RetryPolicy.from_config(retry_value),
            follow_redirects=follow,
            verify=verify,
            proxy=proxy or None,
            trust_env=trust_env,
            max_upload_bytes=max_upload_bytes,
        )

    def _finish(
        self,
        result: TaskResult,
        manager: VariableManager,
        started_mono: float,
        *,
        allow_no_assertions: bool = False,
    ) -> TaskResult:
        redactor = self.setup.redactor
        if result.errors:
            result.errors = [
                replace(
                    error,
                    message=redactor.redact_text(error.message),
                    traceback=(
                        redactor.redact_text(error.traceback)
                        if error.traceback
                        else None
                    ),
                )
                for error in result.errors
            ]
        if result.assertions:
            result.assertions = [
                AssertionResult(
                    kind=item.kind,
                    target=redactor.redact_text(item.target),
                    passed=item.passed,
                    message=redactor.redact_text(item.message),
                    expected=item.expected,
                    actual=item.actual,
                )
                for item in result.assertions
            ]
        result.runtime = manager.runtime_export()
        result.duration_ms = max((time.monotonic() - started_mono) * 1000.0, 0.0)
        failed_assertions = any(not item.passed for item in result.assertions)
        if (
            not result.errors
            and not failed_assertions
            and not result.assertions
            and not allow_no_assertions
        ):
            result.errors.append(
                ErrorInfo(
                    type="NoAssertionsError",
                    category=ErrorCategory.ASSERTION.value,
                    message=(
                        "No assertions were evaluated; add at least one assertion, "
                        "a test hook, or set allow_no_assertions: true"
                    ),
                    phase="assertions",
                    code="NO_ASSERTIONS",
                )
            )
        if result.errors or failed_assertions:
            result.status = TaskStatus.FAILED
        else:
            result.status = TaskStatus.PASSED
        return result

    # -- lifecycle --------------------------------------------------------

    def execute(
        self,
        task: TaskSpec,
        *,
        runtime_entries: dict[str, VariableEntry] | None = None,
        cookies: list[Cookie] | None = None,
        deadline: float | None = None,
    ) -> TaskResult:
        """Run the full lifecycle and return a TaskResult (never raises for task errors)."""

        setup = self.setup
        redactor = setup.redactor
        started_wall = datetime.now(UTC)
        started_mono = time.monotonic()
        spec = task.request.request
        result = TaskResult(
            task_id=task.task_id,
            name=task.request.name,
            status=TaskStatus.FAILED,
            method=spec.method,
            url=spec.url,
            tags=list(task.tags),
            request_file=task.file,
            started_at=started_wall,
            cookies=[copy.deepcopy(cookie) for cookie in (cookies or [])],
        )
        manager = self._build_manager(task, runtime_entries or {})

        # 1. Resolve variables and build the mutable request object.
        try:
            request = render_request(task.request, manager, redactor=redactor)
            result.method = request.method
            result.url = request.url
        except VariableError as exc:
            result.errors.append(
                _error_from_exception(exc, phase="resolve", category=ErrorCategory.VARIABLE)
            )
            return self._finish(
                result,
                manager,
                started_mono,
                allow_no_assertions=task.request.allow_no_assertions,
            )
        except LyraError as exc:
            result.errors.append(
                _error_from_exception(exc, phase="resolve", category=ErrorCategory.CONFIG)
            )
            return self._finish(
                result,
                manager,
                started_mono,
                allow_no_assertions=task.request.allow_no_assertions,
            )
        except Exception as exc:  # pragma: no cover - defensive
            result.errors.append(
                _error_from_exception(
                    exc, phase="resolve", category=ErrorCategory.INTERNAL, include_traceback=True
                )
            )
            return self._finish(
                result,
                manager,
                started_mono,
                allow_no_assertions=task.request.allow_no_assertions,
            )

        _register_sensitive_request_values(request, redactor)
        logger = ContextLogger(setup.logger, redactor, prefix=task.task_id)
        ctx = build_script_context(
            request=request,
            config=task.request,
            variables=manager,
            secrets=setup.secrets,
            logger=logger,
        )
        scripts = task.request.scripts

        # 2. pre_request hook.
        pre = invoke_hook(
            setup.loader,
            scripts.pre_request,
            "pre_request",
            ctx,
            scope=task.task_id,
        )
        if pre.error is not None:
            result.errors.append(pre.error)
            result.method = request.method
            result.url = request.url
            return self._finish(
                result,
                manager,
                started_mono,
                allow_no_assertions=task.request.allow_no_assertions,
            )
        _register_sensitive_request_values(request, redactor)

        # 3. Build and send HTTP request (retries happen inside HTTPClient).
        try:
            client_config = self._client_config(task.request)
        except LyraError as exc:
            result.errors.append(
                _error_from_exception(exc, phase="settings", category=ErrorCategory.CONFIG)
            )
            return self._finish(
                result,
                manager,
                started_mono,
                allow_no_assertions=task.request.allow_no_assertions,
            )

        result.method = request.method
        try:
            with HTTPClient(
                client_config,
                root=setup.root,
                cookies=cookies or [],
                logger=logger,
                redactor=redactor,
            ) as client:
                http_result = client.send(request, deadline=deadline)
                result.cookies = client.snapshot_cookies()
        except HTTPTransportError as exc:
            category = (
                ErrorCategory.TIMEOUT
                if exc.kind in ("run_timeout", "timeout")
                else ErrorCategory.HTTP
            )
            result.attempts = exc.attempts
            result.errors.append(
                ErrorInfo(
                    type=type(exc).__name__,
                    category=category.value,
                    message=exc.message,
                    phase="http",
                    code=exc.code,
                    attempts=exc.attempts,
                )
            )
            return self._finish(
                result,
                manager,
                started_mono,
                allow_no_assertions=task.request.allow_no_assertions,
            )
        except RequestBuildError as exc:
            result.errors.append(
                _error_from_exception(exc, phase="request", category=ErrorCategory.HTTP)
            )
            return self._finish(
                result,
                manager,
                started_mono,
                allow_no_assertions=task.request.allow_no_assertions,
            )
        except LyraError as exc:
            result.errors.append(
                _error_from_exception(exc, phase="http", category=ErrorCategory.CONFIG)
            )
            return self._finish(
                result,
                manager,
                started_mono,
                allow_no_assertions=task.request.allow_no_assertions,
            )
        except Exception as exc:  # defensive: never let one task crash the scheduler
            result.errors.append(
                _error_from_exception(
                    exc, phase="http", category=ErrorCategory.INTERNAL, include_traceback=True
                )
            )
            return self._finish(
                result,
                manager,
                started_mono,
                allow_no_assertions=task.request.allow_no_assertions,
            )

        response = http_result.response
        result.response_status = response.status
        result.request_duration_ms = http_result.duration_ms
        result.response_time_ms = (
            http_result.response_time_ms
            if http_result.response_time_ms is not None
            else response.elapsed_ms
        )
        result.attempts = http_result.attempts
        result.method = request.method
        result.url = response.url or request.url
        ctx._bind_response(response)

        # 4. post_response hook (errors are recorded; lifecycle continues).
        post = invoke_hook(
            setup.loader,
            scripts.post_response,
            "post_response",
            ctx,
            scope=task.task_id,
        )
        if post.error is not None:
            result.errors.append(post.error)

        # 5. Extract values into the runtime scope and DAG outputs.
        for name, expression in task.request.extract.items():
            try:
                value = extract_value(response, expression)
            except ExtractionError as exc:
                result.errors.append(
                    _error_from_exception(exc, phase="extract", category=ErrorCategory.EXTRACT)
                )
                continue
            except Exception as exc:
                result.errors.append(
                    _error_from_exception(
                        exc, phase="extract", category=ErrorCategory.EXTRACT, include_traceback=True
                    )
                )
                continue
            sensitive = redactor.is_sensitive_key(name)
            manager.set(
                name,
                value,
                scope=Scope.RUNTIME,
                origin=f"extract:{task.task_id}",
                sensitive=sensitive,
            )
            result.extracted[name] = copy.deepcopy(value)
            result.outputs[name] = copy.deepcopy(value)
            if sensitive:
                result.sensitive_outputs.add(name)
                redactor.add_sensitive(value)

        # 6. test hook (Python asserts become assertion results).
        test_outcome = invoke_hook(
            setup.loader,
            scripts.test,
            "test",
            ctx,
            scope=task.task_id,
        )
        if test_outcome.assertion is not None:
            result.assertions.append(test_outcome.assertion)
        if test_outcome.error is not None:
            result.errors.append(test_outcome.error)

        # 7. Declarative assertions.
        result.assertions.extend(evaluate_assertions(task.request.assertions, response))

        # 8. Final result.
        return self._finish(
            result,
            manager,
            started_mono,
            allow_no_assertions=task.request.allow_no_assertions,
        )


__all__ = ["RequestExecutor", "RunSetup", "build_run_setup"]
