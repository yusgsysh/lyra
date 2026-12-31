"""Pydantic schema for the native YAML configuration format (version 1).

Every configuration model forbids unknown fields and is frozen, so loading and
executing a project can never modify the configuration that was read from disk.
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Annotated, Any, Literal

from lyra.core.exceptions import ConfigError
from lyra.utils.paths import load_yaml
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    field_validator,
    model_validator,
)

ID_PATTERN = r"^[A-Za-z_][A-Za-z0-9_.-]*$"
_ID_RE = re.compile(ID_PATTERN)


class StrictModel(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        populate_by_name=True,
        frozen=True,
        protected_namespaces=(),
    )


def _require_non_empty(value: str, field: str) -> str:
    if not value.strip():
        raise ValueError(f"{field} must not be empty")
    return value


def _stringify_scalars(mapping: Any, field: str) -> Any:
    if not isinstance(mapping, Mapping):
        return mapping
    result: dict[str, Any] = {}
    for key, value in mapping.items():
        if not isinstance(key, str):
            raise ValueError(f"{field} keys must be strings")
        if value is None:
            value = ""
        if isinstance(value, (Mapping, list, tuple, set)):
            if field == "headers":
                raise ValueError(f"header {key!r} must be a scalar value")
            result[key] = value
        elif isinstance(value, bool):
            result[key] = "true" if value else "false"
        else:
            result[key] = str(value)
    return result


# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------


class TimeoutConfig(StrictModel):
    connect: float = Field(default=5.0, gt=0, allow_inf_nan=False)
    read: float = Field(default=30.0, gt=0, allow_inf_nan=False)
    write: float = Field(default=30.0, gt=0, allow_inf_nan=False)
    pool: float = Field(default=5.0, gt=0, allow_inf_nan=False)

    @field_validator("connect", "read", "write", "pool", mode="before")
    @classmethod
    def _reject_bool(cls, value: Any) -> Any:
        if isinstance(value, bool):
            raise ValueError("timeout values must be numbers")
        return value


class RetryConfig(StrictModel):
    attempts: int = Field(default=1, ge=1, le=100)
    delay: float = Field(default=0.0, ge=0, allow_inf_nan=False)
    backoff: float = Field(default=1.0, ge=1.0, allow_inf_nan=False)
    max_delay: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    retry_statuses: list[int] = Field(default_factory=list)
    retry_non_idempotent: bool = False

    @field_validator("attempts", mode="before")
    @classmethod
    def _reject_bool_attempts(cls, value: Any) -> Any:
        if isinstance(value, bool):
            raise ValueError("attempts must be an integer")
        return value

    @field_validator("retry_statuses")
    @classmethod
    def _validate_statuses(cls, value: list[int]) -> list[int]:
        for status in value:
            if status < 100 or status > 599:
                raise ValueError(f"retry_statuses entry {status} is not an HTTP status")
        return value


def _reject_bool_timeout(value: Any) -> Any:
    if isinstance(value, bool):
        raise ValueError("timeout must be a positive number or a timeout object")
    return value


def _reject_bool_max_upload(value: Any) -> Any:
    if isinstance(value, bool):
        raise ValueError("max_upload_bytes must be a positive integer or null")
    return value


def _normalize_ssl_options(data: Any) -> Any:
    """Map the ``ignore_ssl_errors`` switch onto the canonical ``verify_tls`` field."""

    if not isinstance(data, Mapping) or "ignore_ssl_errors" not in data:
        return data
    ignore = data["ignore_ssl_errors"]
    if ignore is None:
        return data
    if not isinstance(ignore, bool):
        raise ValueError("ignore_ssl_errors must be a boolean")
    verify = data.get("verify_tls")
    if ignore and verify not in (None, False):
        raise ValueError("ignore_ssl_errors cannot be combined with verify_tls")
    if not ignore and verify not in (None, True):
        raise ValueError("ignore_ssl_errors cannot be combined with verify_tls")
    result = dict(data)
    result["verify_tls"] = not ignore
    return result


def _normalize_sensitive_fields(value: list[str]) -> list[str]:
    result: list[str] = []
    for item in value:
        if not isinstance(item, str) or not item.strip():
            raise ValueError("sensitive_fields entries must be non-empty strings")
        cleaned = item.strip()
        if cleaned not in result:
            result.append(cleaned)
    return result


class Settings(StrictModel):
    timeout: float | TimeoutConfig = 30.0
    retry: RetryConfig = Field(default_factory=RetryConfig)
    follow_redirects: bool = True
    verify_tls: bool | str = True
    ignore_ssl_errors: bool = False
    proxy: str | None = None
    trust_env: bool = False
    max_upload_bytes: int | None = Field(default=100 * 1024 * 1024, ge=1)
    workers: int = Field(default=4, ge=1)
    env_file: str = ".env"
    secrets_file: str = "secrets.enc"

    _validate_timeout = field_validator("timeout", mode="before")(_reject_bool_timeout)
    _validate_max_upload = field_validator("max_upload_bytes", mode="before")(
        _reject_bool_max_upload
    )

    @field_validator("timeout", mode="after")
    @classmethod
    def _validate_timeout_finite(cls, value: float | TimeoutConfig) -> float | TimeoutConfig:
        if isinstance(value, (int, float)) and (not math.isfinite(value) or value <= 0):
            raise ValueError("timeout must be a finite number greater than 0")
        return value

    @field_validator("workers", mode="before")
    @classmethod
    def _reject_bool_workers(cls, value: Any) -> Any:
        if isinstance(value, bool):
            raise ValueError("workers must be an integer")
        return value

    @model_validator(mode="before")
    @classmethod
    def _normalize_ssl(cls, value: Any) -> Any:
        return _normalize_ssl_options(value)


# ---------------------------------------------------------------------------
# Secrets and environments
# ---------------------------------------------------------------------------


class SecretRef(StrictModel):
    source: Literal["environment", "encrypted"] = "encrypted"
    key: str | None = None


class EnvironmentConfig(StrictModel):
    version: Literal["1"] = "1"
    name: str = Field(min_length=1)
    description: str | None = None
    variables: dict[str, Any] = Field(default_factory=dict)
    secrets: dict[str, SecretRef] = Field(default_factory=dict)
    inject_env: dict[str, str] = Field(default_factory=dict)
    env_file: str | None = None
    sensitive_fields: list[str] = Field(default_factory=list)

    @field_validator("inject_env", mode="before")
    @classmethod
    def _normalize_inject_env(cls, value: Any) -> Any:
        if value is None:
            return {}
        if isinstance(value, list):
            result: dict[str, str] = {}
            for item in value:
                if not isinstance(item, str) or not item:
                    raise ValueError("inject_env list entries must be non-empty strings")
                result[item] = item
            return result
        return value

    @field_validator("secrets")
    @classmethod
    def _validate_secret_names(cls, value: dict[str, SecretRef]) -> dict[str, SecretRef]:
        for name in value:
            if not _ID_RE.match(name):
                raise ValueError(f"secret name {name!r} is not a valid identifier")
        return value

    @field_validator("sensitive_fields")
    @classmethod
    def _validate_sensitive_fields(cls, value: list[str]) -> list[str]:
        return _normalize_sensitive_fields(value)


# ---------------------------------------------------------------------------
# Request body
# ---------------------------------------------------------------------------


class MultipartFile(StrictModel):
    file: str = Field(min_length=1)
    filename: str | None = None
    content_type: str | None = None


MultipartEntry = str | MultipartFile


def _normalize_multipart_value(value: Any) -> Any:
    if isinstance(value, Mapping):
        return dict(value)
    if isinstance(value, list):
        return [_normalize_multipart_value(item) for item in value]
    if value is None:
        raise ValueError("multipart values must not be null")
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


class BodySpec(StrictModel):
    """Exactly one payload kind: json, form, multipart, raw or file."""

    json_: Any = Field(default=None, alias="json")
    form: dict[str, str | list[str]] | None = None
    multipart: dict[str, MultipartEntry | list[MultipartEntry]] | None = None
    raw: str | None = None
    file: str | None = None
    content_type: str | None = None

    @field_validator("form", mode="before")
    @classmethod
    def _normalize_form(cls, value: Any) -> Any:
        if value is None:
            return None
        if not isinstance(value, Mapping):
            raise ValueError("form body must be a mapping")
        result: dict[str, str | list[str]] = {}
        for key, item in value.items():
            if not isinstance(key, str):
                raise ValueError("form keys must be strings")
            if isinstance(item, list):
                result[key] = [_form_scalar(sub) for sub in item]
            else:
                result[key] = _form_scalar(item)
        return result

    @field_validator("multipart", mode="before")
    @classmethod
    def _normalize_multipart(cls, value: Any) -> Any:
        if value is None:
            return None
        if not isinstance(value, Mapping):
            raise ValueError("multipart body must be a mapping")
        result: dict[str, Any] = {}
        for key, item in value.items():
            if not isinstance(key, str):
                raise ValueError("multipart keys must be strings")
            if isinstance(item, list):
                result[key] = [_normalize_multipart_value(sub) for sub in item]
            else:
                result[key] = _normalize_multipart_value(item)
        return result

    @model_validator(mode="after")
    def _exactly_one_payload(self) -> BodySpec:
        payload_fields = [name for name in ("json_", "form", "multipart", "raw", "file") if name in self.model_fields_set]
        if len(payload_fields) != 1:
            raise ValueError(
                "body must specify exactly one of: json, form, multipart, raw, file"
            )
        size = len([name for name in ("form", "multipart", "raw", "file") if name in self.model_fields_set and getattr(self, name) is None])
        if size:
            raise ValueError("body payload fields must not be null")
        if self.raw is not None and not isinstance(self.raw, str):
            raise ValueError("raw body must be a string")
        if self.file is not None and not self.file.strip():
            raise ValueError("file body path must not be empty")
        return self


def _form_scalar(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (Mapping, list, tuple, set)):
        raise ValueError("form values must be scalar or a list of scalars")
    return str(value)


_BODY_TAGS = frozenset({"json", "form", "multipart", "raw", "file", "content_type"})
_BODY_PAYLOAD_TAGS = frozenset({"json", "form", "multipart", "raw", "file"})


def _normalize_body(value: Any) -> Any:
    if value is None:
        return None
    if isinstance(value, Mapping) and value and set(value) <= _BODY_TAGS and (set(value) & _BODY_PAYLOAD_TAGS):
        return dict(value)
    # Shorthand: a bare mapping/list/scalar is a JSON body.
    return {"json": value}


# ---------------------------------------------------------------------------
# Authentication
# ---------------------------------------------------------------------------


class BasicAuth(StrictModel):
    type: Literal["basic"]
    username: str = ""
    password: str = ""


class BearerAuth(StrictModel):
    type: Literal["bearer"]
    token: str = Field(min_length=1)


class ApiKeyAuth(StrictModel):
    type: Literal["api_key"]
    key: str = Field(min_length=1)
    value: str = Field(min_length=1)
    in_: Literal["header", "query"] = Field(default="header", alias="in")


class CustomAuth(StrictModel):
    type: Literal["custom"]
    headers: dict[str, str] = Field(default_factory=dict)
    params: dict[str, str] = Field(default_factory=dict)

    @field_validator("headers", "params", mode="before")
    @classmethod
    def _coerce(cls, value: Any, info: Any) -> Any:
        return _stringify_scalars(value or {}, info.field_name)

    @model_validator(mode="after")
    def _non_empty(self) -> CustomAuth:
        if not self.headers and not self.params:
            raise ValueError("custom auth requires at least one header or param")
        return self


AuthConfig = Annotated[
    BasicAuth | BearerAuth | ApiKeyAuth | CustomAuth,
    Field(discriminator="type"),
]


# ---------------------------------------------------------------------------
# Assertions
# ---------------------------------------------------------------------------


def _single_operator(fields_set: set[str], operators: tuple[str, ...], owner: str) -> None:
    present = [name for name in operators if name in fields_set]
    if len(present) != 1:
        raise ValueError(f"{owner} assertion must specify exactly one operator, got {present or 'none'}")


_JSON_OPERATORS = (
    "equals", "not_equals", "exists", "contains", "matches", "in_",
    "gt", "gte", "lt", "lte", "type",
)
_HEADER_OPERATORS = ("equals", "not_equals", "exists", "contains", "matches", "in_")
_JSON_TYPES = ("string", "number", "boolean", "array", "object", "null")


class JsonAssertion(StrictModel):
    path: str = "$"
    equals: Any = None
    not_equals: Any = None
    exists: bool | None = None
    contains: Any = None
    matches: str | None = None
    in_: list[Any] | None = Field(default=None, alias="in")
    gt: float | None = None
    gte: float | None = None
    lt: float | None = None
    lte: float | None = None
    type: Literal["string", "number", "boolean", "array", "object", "null"] | None = None

    @model_validator(mode="after")
    def _validate(self) -> JsonAssertion:
        _single_operator(set(self.model_fields_set), _JSON_OPERATORS, "json")
        if "matches" in self.model_fields_set and self.matches is not None:
            try:
                re.compile(self.matches)
            except re.error as exc:
                raise ValueError(f"invalid regular expression: {exc}") from exc
        return self


class HeaderAssertion(StrictModel):
    name: str = Field(min_length=1)
    equals: Any = None
    not_equals: Any = None
    exists: bool | None = None
    contains: Any = None
    matches: str | None = None
    in_: list[Any] | None = Field(default=None, alias="in")

    @model_validator(mode="after")
    def _validate(self) -> HeaderAssertion:
        _single_operator(set(self.model_fields_set), _HEADER_OPERATORS, "header")
        if "matches" in self.model_fields_set and self.matches is not None:
            try:
                re.compile(self.matches)
            except re.error as exc:
                raise ValueError(f"invalid regular expression: {exc}") from exc
        return self


class ResponseTimeAssertion(StrictModel):
    less_than: float | None = Field(default=None, gt=0)
    greater_than: float | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def _validate(self) -> ResponseTimeAssertion:
        if self.less_than is None and self.greater_than is None:
            raise ValueError("response_time requires less_than and/or greater_than (milliseconds)")
        return self


class AssertionSpec(StrictModel):
    status: int | None = Field(default=None, ge=100, le=599)
    json_: JsonAssertion | None = Field(default=None, alias="json")
    header: HeaderAssertion | None = None
    response_time: ResponseTimeAssertion | None = None

    @model_validator(mode="after")
    def _exactly_one(self) -> AssertionSpec:
        present = [name for name in ("status", "json_", "header", "response_time") if getattr(self, name) is not None]
        if len(present) != 1:
            raise ValueError(
                "each assertion must be exactly one of: status, json, header, response_time"
            )
        return self


# ---------------------------------------------------------------------------
# Request
# ---------------------------------------------------------------------------


class ScriptRef(StrictModel):
    """Reference to a hook script; ``optional`` allows a missing file or hook."""

    path: str
    optional: bool = False

    @field_validator("path")
    @classmethod
    def _non_empty_path(cls, value: str) -> str:
        return _require_non_empty(value, "script path")


class ScriptsConfig(StrictModel):
    pre_request: ScriptRef | None = None
    post_response: ScriptRef | None = None
    test: ScriptRef | None = None

    @field_validator("pre_request", "post_response", "test", mode="before")
    @classmethod
    def _coerce_script_ref(cls, value: Any, info: Any) -> Any:
        if value is None:
            return None
        if isinstance(value, str):
            return {"path": value}
        if isinstance(value, Mapping):
            data = dict(value)
            if "path" not in data and "file" in data:
                data["path"] = data.pop("file")
            return data
        return value


ParamScalar = str | int | float | bool


class HttpRequestSpec(StrictModel):
    method: str = "GET"
    url: str = Field(min_length=1)
    params: dict[str, ParamScalar | list[ParamScalar] | None] = Field(default_factory=dict)
    headers: dict[str, str] = Field(default_factory=dict)
    body: BodySpec | None = None
    auth: AuthConfig | None = None
    timeout: float | TimeoutConfig | None = None
    retry: RetryConfig | None = None
    follow_redirects: bool | None = None
    verify_tls: bool | str | None = None
    ignore_ssl_errors: bool | None = None
    proxy: str | None = None
    trust_env: bool | None = None
    max_upload_bytes: int | None = Field(default=None, ge=1)
    cookies: dict[str, str] = Field(default_factory=dict)

    _validate_timeout = field_validator("timeout", mode="before")(_reject_bool_timeout)
    _validate_max_upload = field_validator("max_upload_bytes", mode="before")(
        _reject_bool_max_upload
    )

    @field_validator("timeout", mode="after")
    @classmethod
    def _validate_timeout_finite(cls, value: float | TimeoutConfig | None) -> float | TimeoutConfig | None:
        if isinstance(value, (int, float)) and (not math.isfinite(value) or value <= 0):
            raise ValueError("timeout must be a finite number greater than 0")
        return value

    @model_validator(mode="before")
    @classmethod
    def _normalize_ssl(cls, value: Any) -> Any:
        return _normalize_ssl_options(value)

    @field_validator("method", mode="before")
    @classmethod
    def _normalize_method(cls, value: Any) -> Any:
        if not isinstance(value, str):
            raise ValueError("method must be a string")
        method = value.strip().upper()
        allowed = {"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"}
        if method not in allowed:
            raise ValueError(f"unsupported HTTP method {value!r}; allowed: {', '.join(sorted(allowed))}")
        return method

    @field_validator("url")
    @classmethod
    def _validate_url(cls, value: str) -> str:
        return _require_non_empty(value, "url")

    @field_validator("headers", mode="before")
    @classmethod
    def _normalize_headers(cls, value: Any) -> Any:
        return _stringify_scalars(value or {}, "headers")

    @field_validator("cookies", mode="before")
    @classmethod
    def _normalize_cookies(cls, value: Any) -> Any:
        return _stringify_scalars(value or {}, "cookies")

    @field_validator("body", mode="before")
    @classmethod
    def _normalize_body(cls, value: Any) -> Any:
        return _normalize_body(value)


class RequestConfig(StrictModel):
    version: Literal["1"]
    id: str = Field(pattern=ID_PATTERN)
    name: str = Field(min_length=1)
    description: str | None = None
    tags: list[str] = Field(default_factory=list)
    variables: dict[str, Any] = Field(default_factory=dict)
    request: HttpRequestSpec
    scripts: ScriptsConfig = Field(default_factory=ScriptsConfig)
    assertions: list[AssertionSpec] = Field(default_factory=list)
    allow_no_assertions: bool = False
    sensitive_fields: list[str] = Field(default_factory=list)
    extract: dict[str, str] = Field(default_factory=dict)

    @field_validator("tags")
    @classmethod
    def _normalize_tags(cls, value: list[str]) -> list[str]:
        seen: list[str] = []
        for tag in value:
            cleaned = tag.strip().lower()
            if not cleaned:
                raise ValueError("tags must not be empty")
            if cleaned not in seen:
                seen.append(cleaned)
        return seen

    @field_validator("sensitive_fields")
    @classmethod
    def _validate_sensitive_fields(cls, value: list[str]) -> list[str]:
        return _normalize_sensitive_fields(value)

    @field_validator("extract")
    @classmethod
    def _validate_extract(cls, value: dict[str, str]) -> dict[str, str]:
        for name, expression in value.items():
            if not _ID_RE.match(name):
                raise ValueError(f"extract target {name!r} is not a valid identifier")
            if name.startswith("tasks."):
                raise ValueError(
                    f"extract target {name!r} uses the reserved 'tasks.' prefix"
                )
            if not isinstance(expression, str) or not expression.strip():
                raise ValueError(f"extract expression for {name!r} must be a non-empty string")
        return value


# ---------------------------------------------------------------------------
# Collection and project
# ---------------------------------------------------------------------------


class DependencyRef(StrictModel):
    id: str = Field(pattern=ID_PATTERN)
    outputs: dict[str, str]

    @model_validator(mode="after")
    def _validate_outputs(self) -> DependencyRef:
        if not self.outputs:
            raise ValueError("depends_on object form requires a non-empty outputs mapping")
        for child_name, source_name in self.outputs.items():
            if not _ID_RE.match(child_name):
                raise ValueError(f"dependency output target {child_name!r} is not a valid identifier")
            if not isinstance(source_name, str) or not source_name:
                raise ValueError(f"dependency output source for {child_name!r} must be non-empty")
        return self


DependencySpecValue = str | DependencyRef


class CollectionRequestRef(StrictModel):
    id: str = Field(pattern=ID_PATTERN)
    file: str = Field(min_length=1)
    depends_on: list[DependencySpecValue] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)
    enabled: bool = True

    @field_validator("tags")
    @classmethod
    def _normalize_tags(cls, value: list[str]) -> list[str]:
        return [tag.strip().lower() for tag in value if tag.strip()]


class CollectionConfig(StrictModel):
    version: Literal["1"]
    name: str = Field(min_length=1)
    description: str | None = None
    tags: list[str] = Field(default_factory=list)
    variables: dict[str, Any] = Field(default_factory=dict)
    sensitive_fields: list[str] = Field(default_factory=list)
    requests: list[CollectionRequestRef] = Field(default_factory=list)

    @field_validator("tags")
    @classmethod
    def _normalize_tags(cls, value: list[str]) -> list[str]:
        seen: list[str] = []
        for tag in value:
            cleaned = tag.strip().lower()
            if cleaned and cleaned not in seen:
                seen.append(cleaned)
        return seen

    @field_validator("sensitive_fields")
    @classmethod
    def _validate_sensitive_fields(cls, value: list[str]) -> list[str]:
        return _normalize_sensitive_fields(value)

    @model_validator(mode="after")
    def _unique_request_ids(self) -> CollectionConfig:
        seen: set[str] = set()
        for entry in self.requests:
            if entry.id in seen:
                raise ValueError(f"duplicate request id {entry.id!r} in collection {self.name!r}")
            seen.add(entry.id)
        return self


class CollectionRef(StrictModel):
    name: str = Field(min_length=1)
    file: str = Field(min_length=1)


class EnvironmentsConfig(StrictModel):
    default: str | None = None
    directory: str = "environments"
    files: dict[str, str] = Field(default_factory=dict)


class ProjectConfig(StrictModel):
    version: Literal["1"]
    name: str = Field(min_length=1)
    description: str | None = None
    infer_dependencies: bool = True
    settings: Settings = Field(default_factory=Settings)
    variables: dict[str, Any] = Field(default_factory=dict)
    sensitive_fields: list[str] = Field(default_factory=list)
    environments: EnvironmentsConfig = Field(default_factory=EnvironmentsConfig)
    collections: list[CollectionRef] = Field(default_factory=list)

    @field_validator("sensitive_fields")
    @classmethod
    def _validate_sensitive_fields(cls, value: list[str]) -> list[str]:
        return _normalize_sensitive_fields(value)

    @model_validator(mode="after")
    def _unique_collections(self) -> ProjectConfig:
        seen: set[str] = set()
        for collection in self.collections:
            if collection.name in seen:
                raise ValueError(f"duplicate collection name {collection.name!r}")
            seen.add(collection.name)
        return self


# ---------------------------------------------------------------------------
# Loading helpers
# ---------------------------------------------------------------------------


def format_validation_error(exc: ValidationError, location: str) -> str:
    lines: list[str] = []
    for error in exc.errors():
        loc_parts = []
        for part in error.get("loc", ()):
            if isinstance(part, int):
                loc_parts.append(f"[{part}]")
            else:
                if loc_parts:
                    loc_parts.append(f".{part}")
                else:
                    loc_parts.append(str(part))
        loc = "".join(loc_parts) or "<root>"
        message = error.get("msg", "invalid value")
        lines.append(f"  {location}: {loc}: {message}")
    return "Invalid configuration:\n" + "\n".join(lines)


def _load_model(path: Path, model: type[Any], *, location: str | None = None) -> Any:
    data = load_yaml(path)
    if not isinstance(data, Mapping):
        raise ConfigError(f"{location or path}: top-level YAML value must be a mapping")
    try:
        return model.model_validate(data)
    except ValidationError as exc:
        raise ConfigError(format_validation_error(exc, location or str(path))) from exc


def load_project_config(path: Path) -> ProjectConfig:
    return _load_model(path, ProjectConfig)


def load_environment_config(path: Path, *, expected_name: str | None = None) -> EnvironmentConfig:
    config: EnvironmentConfig = _load_model(path, EnvironmentConfig)
    if expected_name is not None and config.name != expected_name:
        raise ConfigError(
            f"{path}: environment name {config.name!r} does not match expected {expected_name!r}"
        )
    return config


def load_collection_config(path: Path) -> CollectionConfig:
    return _load_model(path, CollectionConfig)


def load_request_config(path: Path) -> RequestConfig:
    return _load_model(path, RequestConfig)
