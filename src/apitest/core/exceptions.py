"""Exception hierarchy for apitest.

All framework errors derive from :class:`ApitestError`.  Errors carry a stable
``code`` so reports and CI logs can classify failures without parsing prose.
"""

from __future__ import annotations


class ApitestError(Exception):
    """Base class for all expected apitest failures."""

    code = "APITEST_ERROR"

    def __init__(self, message: str, *, code: str | None = None) -> None:
        super().__init__(message)
        self.message = message
        if code is not None:
            self.code = code


# ---------------------------------------------------------------------------
# Configuration and loading
# ---------------------------------------------------------------------------


class ConfigError(ApitestError):
    code = "CONFIG_ERROR"


class ProjectNotFoundError(ConfigError):
    code = "PROJECT_NOT_FOUND"


class PathEscapeError(ConfigError):
    code = "PATH_ESCAPE"


class ValidationFailedError(ConfigError):
    code = "VALIDATION_FAILED"


class NoTasksSelectedError(ConfigError):
    code = "NO_TASKS_SELECTED"


class ImportFailedError(ConfigError):
    code = "IMPORT_FAILED"


# ---------------------------------------------------------------------------
# Variables
# ---------------------------------------------------------------------------


class VariableError(ApitestError):
    code = "VARIABLE_ERROR"


class UndefinedVariableError(VariableError):
    code = "UNDEFINED_VARIABLE"


class VariableCycleError(VariableError):
    code = "VARIABLE_CYCLE"


# ---------------------------------------------------------------------------
# Secrets
# ---------------------------------------------------------------------------


class SecretsError(ApitestError):
    code = "SECRETS_ERROR"


class SecretsFileError(SecretsError):
    code = "SECRETS_FILE_ERROR"


class SecretsDecryptError(SecretsError):
    code = "SECRETS_DECRYPT_ERROR"


class SecretNotFoundError(SecretsError):
    code = "SECRET_NOT_FOUND"


# ---------------------------------------------------------------------------
# Scripting
# ---------------------------------------------------------------------------


class ScriptError(ApitestError):
    code = "SCRIPT_ERROR"

    def __init__(
        self,
        message: str,
        *,
        hook: str | None = None,
        script: str | None = None,
        cause_type: str | None = None,
        traceback: str | None = None,
    ) -> None:
        super().__init__(message)
        self.hook = hook
        self.script = script
        self.cause_type = cause_type
        self.traceback = traceback


class ScriptLoadError(ScriptError):
    code = "SCRIPT_LOAD_ERROR"


# ---------------------------------------------------------------------------
# HTTP
# ---------------------------------------------------------------------------


class HTTPError(ApitestError):
    code = "HTTP_ERROR"


class RequestBuildError(HTTPError):
    code = "REQUEST_BUILD_ERROR"


class HTTPTransportError(HTTPError):
    code = "HTTP_TRANSPORT_ERROR"

    def __init__(
        self,
        message: str,
        *,
        kind: str = "transport",
        attempts: int = 1,
        cause_type: str | None = None,
    ) -> None:
        super().__init__(message)
        self.kind = kind
        self.attempts = attempts
        self.cause_type = cause_type


class ResponseDecodeError(ApitestError):
    code = "RESPONSE_DECODE_ERROR"


# ---------------------------------------------------------------------------
# Assertions / extraction
# ---------------------------------------------------------------------------


class AssertionConfigError(ConfigError):
    code = "ASSERTION_CONFIG_ERROR"


class ExtractionError(ApitestError):
    code = "EXTRACTION_ERROR"


# ---------------------------------------------------------------------------
# DAG scheduling
# ---------------------------------------------------------------------------


class DependencyError(ApitestError):
    code = "DEPENDENCY_ERROR"


class MissingDependencyError(DependencyError):
    code = "MISSING_DEPENDENCY"


class CycleError(DependencyError):
    code = "DEPENDENCY_CYCLE"


class DependencyOutputError(DependencyError):
    code = "DEPENDENCY_OUTPUT"


# ---------------------------------------------------------------------------
# Cryptography
# ---------------------------------------------------------------------------


class CryptoError(ApitestError):
    code = "CRYPTO_ERROR"


class DecodingError(CryptoError):
    code = "DECODING_ERROR"


class KeyLoadError(CryptoError):
    code = "KEY_LOAD_ERROR"
