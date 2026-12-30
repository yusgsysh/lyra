"""Construction helpers for the script execution context."""

from __future__ import annotations

from typing import Any

from apitest.config import RequestConfig
from apitest.core.context import ExecutionContext as ScriptContext
from apitest.core.request import Request
from apitest.core.secrets import EnvironmentAccessor, SecretManager
from apitest.core.variables import VariablesAccessor
from apitest.utils.logging import ContextLogger
from apitest.variables.manager import VariableManager


def build_script_context(
    *,
    request: Request,
    config: RequestConfig,
    variables: VariableManager,
    secrets: SecretManager,
    logger: ContextLogger,
    data: dict[str, Any] | None = None,
) -> ScriptContext:
    """Create the per-request ``ctx`` object with all accessors attached."""

    return ScriptContext(
        request=request,
        # Each task gets its own deep copy. The model is frozen (top-level fields
        # cannot be reassigned), and nested edits cannot affect other tasks or config.
        config=config.model_copy(deep=True),
        vars=VariablesAccessor(variables),
        env=EnvironmentAccessor(variables, secrets),
        logger=logger,
        data=data,
    )


__all__ = ["ScriptContext", "build_script_context"]
