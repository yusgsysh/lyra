"""Construction helpers for the script execution context."""

from __future__ import annotations

from typing import Any

from lyra.config import RequestConfig
from lyra.core.context import ExecutionContext as ScriptContext
from lyra.core.request import Request
from lyra.core.secrets import EnvironmentAccessor, SecretManager
from lyra.core.variables import VariablesAccessor
from lyra.utils.logging import ContextLogger
from lyra.variables.manager import VariableManager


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
        redactor=variables.redactor,
    )


__all__ = ["ScriptContext", "build_script_context"]
