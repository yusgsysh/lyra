"""Declarative assertions and response extraction."""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from apitest.config import (
    AssertionSpec,
    HeaderAssertion,
    JsonAssertion,
    ResponseTimeAssertion,
)
from apitest.core.exceptions import ExtractionError, ResponseDecodeError
from apitest.core.response import Response

_MISSING = object()


@dataclass(frozen=True, slots=True)
class AssertionResult:
    """Outcome of one declarative assertion or Python ``test`` assertion."""

    kind: str
    target: str
    passed: bool
    message: str
    expected: Any = None
    actual: Any = None


class _PathSyntaxError(ValueError):
    pass


def _parse_json_path(path: str) -> list[str | int]:
    p = path.strip()
    if p in ("", "$"):
        return []
    tokens: list[str | int] = []
    if p.startswith("$"):
        p = p[1:]
        if p.startswith("."):
            p = p[1:]
        elif p and not p.startswith("["):
            raise _PathSyntaxError(f"Expected '.' or '[' after '$' in path {path!r}")
    elif p.startswith("."):
        p = p[1:]
    while p:
        if p[0] == ".":
            p = p[1:]
            if not p or p[0] in ".[]":
                raise _PathSyntaxError(f"Empty path segment in {path!r}")
            end = 0
            while end < len(p) and p[end] not in ".[":
                end += 1
            tokens.append(p[:end])
            p = p[end:]
        elif p[0] == "[":
            close = p.find("]")
            if close == -1:
                raise _PathSyntaxError(f"Unclosed '[' in path {path!r}")
            inner = p[1:close].strip()
            if not inner:
                raise _PathSyntaxError(f"Empty brackets in path {path!r}")
            if inner[0] in ("'", '"'):
                if len(inner) < 2 or inner[-1] != inner[0]:
                    raise _PathSyntaxError(f"Unterminated quoted key in path {path!r}")
                if inner[0] == '"':
                    try:
                        tokens.append(json.loads(inner))
                    except json.JSONDecodeError as exc:
                        raise _PathSyntaxError(f"Invalid quoted key in path {path!r}") from exc
                else:
                    tokens.append(inner[1:-1].replace("\\'", "'").replace("\\\\", "\\"))
            else:
                try:
                    tokens.append(int(inner))
                except ValueError as exc:
                    raise _PathSyntaxError(
                        f"Expected an integer index or quoted key inside [...] in {path!r}"
                    ) from exc
            p = p[close + 1 :]
            if p and p[0] not in ".[":
                raise _PathSyntaxError(f"Unexpected character after ']' in path {path!r}")
        elif p[0] == "]":
            raise _PathSyntaxError(f"Unexpected ']' in path {path!r}")
        else:
            end = 0
            while end < len(p) and p[end] not in ".[":
                end += 1
            tokens.append(p[:end])
            p = p[end:]
    return tokens


def lookup_json_path(data: Any, path: str) -> tuple[bool, Any]:
    """Look up a dot/bracket path; returns ``(found, value)``.

    ``$`` and the empty path refer to the root.  Examples: ``$.data.id``,
    ``data.items[0].name``, ``$['odd.key']``.
    """

    tokens = _parse_json_path(path)
    current = data
    for token in tokens:
        if isinstance(token, int):
            if not isinstance(current, list) or not (-len(current) <= token < len(current)):
                return False, None
            current = current[token]
        else:
            if not isinstance(current, dict) or token not in current:
                return False, None
            current = current[token]
    return True, current


def _json_type(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, (int, float)):
        return "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, list):
        return "array"
    if isinstance(value, dict):
        return "object"
    return type(value).__name__


def _json_equal(left: Any, right: Any) -> bool:
    if isinstance(left, bool) or isinstance(right, bool):
        return isinstance(left, bool) and isinstance(right, bool) and left is right
    if isinstance(left, (int, float)) and isinstance(right, (int, float)):
        return left == right
    if isinstance(left, dict) and isinstance(right, dict):
        return left.keys() == right.keys() and all(_json_equal(left[k], right[k]) for k in left)
    if isinstance(left, list) and isinstance(right, list):
        return len(left) == len(right) and all(_json_equal(a, b) for a, b in zip(left, right, strict=True))
    return type(left) is type(right) and left == right


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _operator(fields_set: frozenset[str], names: tuple[str, ...]) -> str:
    for name in names:
        if name in fields_set:
            return name
    raise AssertionError(f"No assertion operator found in {sorted(fields_set)}")  # pragma: no cover


def _compare_operator(
    op: str,
    actual: Any,
    found: bool,
    expected: Any,
    *,
    label: str,
) -> tuple[bool, str]:
    """Evaluate one operator for JSON/header assertions.

    ``label`` is a human description such as ``JSON path 'code'``.
    """

    if op == "exists":
        want = bool(expected)
        passed = found is want
        if want:
            message = f"{label} exists" if passed else f"{label} does not exist"
        else:
            message = f"{label} is absent" if passed else f"{label} unexpectedly exists"
        return passed, message
    if not found:
        return False, f"{label} was not found"
    if op == "equals":
        passed = _json_equal(actual, expected)
        return passed, (
            f"{label} equals expected value" if passed else f"{label} does not equal expected value"
        )
    if op == "not_equals":
        passed = not _json_equal(actual, expected)
        return passed, (
            f"{label} does not equal the excluded value"
            if passed
            else f"{label} equals the excluded value"
        )
    if op == "contains":
        if isinstance(actual, str):
            passed = isinstance(expected, str) and expected in actual
        elif isinstance(actual, list):
            passed = any(_json_equal(item, expected) for item in actual)
        elif isinstance(actual, dict):
            passed = isinstance(expected, str) and expected in actual
        else:
            passed = False
        return passed, (
            f"{label} contains expected value" if passed else f"{label} does not contain expected value"
        )
    if op == "matches":
        pattern = expected if isinstance(expected, str) else str(expected)
        passed = isinstance(actual, str) and re.search(pattern, actual) is not None
        return passed, (
            f"{label} matches the pattern" if passed else f"{label} does not match the pattern"
        )
    if op == "in_":
        passed = isinstance(expected, list) and any(_json_equal(actual, item) for item in expected)
        return passed, (
            f"{label} is in the expected set" if passed else f"{label} is not in the expected set"
        )
    if op in ("gt", "gte", "lt", "lte"):
        if not (_is_number(actual) and _is_number(expected)):
            return False, f"{label} cannot be compared numerically"
        comparisons = {
            "gt": actual > expected,
            "gte": actual >= expected,
            "lt": actual < expected,
            "lte": actual <= expected,
        }
        passed = bool(comparisons[op])
        words = {"gt": "greater than", "gte": "at least", "lt": "less than", "lte": "at most"}
        return passed, (
            f"{label} is {words[op]} expected value"
            if passed
            else f"{label} is not {words[op]} expected value"
        )
    if op == "type":
        expected_type = str(expected)
        actual_type = _json_type(actual)
        passed = actual_type == expected_type
        return passed, (
            f"{label} has type {actual_type}" if passed else f"{label} does not have type {expected_type}"
        )
    raise _PathSyntaxError(f"Unsupported assertion operator {op!r}")  # pragma: no cover


_JSON_OPS = (
    "equals", "not_equals", "exists", "contains", "matches", "in_", "gt", "gte", "lt", "lte", "type",
)
_HEADER_OPS = ("equals", "not_equals", "exists", "contains", "matches", "in_")


def _evaluate_json(assertion: JsonAssertion, response: Response) -> AssertionResult:
    target = assertion.path or "$"
    op = _operator(assertion.model_fields_set, _JSON_OPS)
    expected = getattr(assertion, op)
    try:
        body = response.json()
    except ResponseDecodeError:
        return AssertionResult("json", target, False, "Response body is not valid JSON", expected, None)
    try:
        found, actual = lookup_json_path(body, assertion.path)
    except _PathSyntaxError as exc:
        return AssertionResult("json", target, False, f"Invalid JSON path: {exc}", expected, None)
    passed, message = _compare_operator(op, actual, found, expected, label=f"JSON path {target!r}")
    return AssertionResult("json", target, passed, message, expected=expected, actual=actual if found else None)


def _evaluate_header(assertion: HeaderAssertion, response: Response) -> AssertionResult:
    op = _operator(assertion.model_fields_set, _HEADER_OPS)
    expected = getattr(assertion, op)
    found = assertion.name in response.headers
    actual = response.headers.get(assertion.name) if found else None
    passed, message = _compare_operator(op, actual, found, expected, label=f"Header {assertion.name!r}")
    return AssertionResult("header", assertion.name, passed, message, expected=expected, actual=actual)


def _evaluate_response_time(assertion: ResponseTimeAssertion, response: Response) -> AssertionResult:
    elapsed_ms = response.elapsed * 1000.0
    expected: dict[str, float] = {}
    failures: list[str] = []
    if assertion.less_than is not None:
        expected["less_than"] = assertion.less_than
        if not elapsed_ms < assertion.less_than:
            failures.append(f"less than {assertion.less_than:g} ms")
    if assertion.greater_than is not None:
        expected["greater_than"] = assertion.greater_than
        if not elapsed_ms > assertion.greater_than:
            failures.append(f"greater than {assertion.greater_than:g} ms")
    passed = not failures
    if passed:
        message = "Response time is within configured bounds"
    else:
        message = "Response time was not " + " and ".join(failures)
    return AssertionResult(
        "response_time",
        "response_time_ms",
        passed,
        message,
        expected=expected,
        actual=round(elapsed_ms, 3),
    )


def evaluate_assertion(assertion: AssertionSpec, response: Response) -> AssertionResult:
    """Evaluate a single declarative assertion without raising on mismatch."""

    if assertion.status is not None:
        expected = assertion.status
        actual = response.status
        passed = actual == expected
        message = (
            f"status equals {expected}" if passed else f"status expected {expected}, got {actual}"
        )
        return AssertionResult("status", "status", passed, message, expected, actual)
    if assertion.json_ is not None:
        return _evaluate_json(assertion.json_, response)
    if assertion.header is not None:
        return _evaluate_header(assertion.header, response)
    if assertion.response_time is not None:
        return _evaluate_response_time(assertion.response_time, response)
    raise AssertionError("AssertionSpec had no assertion")  # pragma: no cover


def evaluate_assertions(assertions: Sequence[AssertionSpec], response: Response) -> list[AssertionResult]:
    """Evaluate all assertions; failures are recorded, never raised."""

    results: list[AssertionResult] = []
    for assertion in assertions:
        try:
            results.append(evaluate_assertion(assertion, response))
        except Exception as exc:  # defensive: a broken assertion must not abort others
            results.append(
                AssertionResult(
                    "assertion",
                    "unknown",
                    False,
                    f"Assertion evaluation error: {type(exc).__name__}: {exc}",
                )
            )
    return results


# ---------------------------------------------------------------------------
# Extraction
# ---------------------------------------------------------------------------


def _as_json(response: Response, expression: str) -> Any:
    try:
        return response.json()
    except ResponseDecodeError as exc:
        raise ExtractionError(f"Cannot evaluate {expression!r}: response body is not valid JSON") from exc


def extract_value(response: Response, expression: str) -> Any:
    """Resolve an extract expression against a response.

    Reserved forms: ``status``, ``text``, ``json``, ``header:<name>``,
    ``cookie:<name>`` and ``json:<path>``.  Anything else is treated as a JSON
    path (``$.data.token``, ``data.items[0].id``).
    """

    expr = expression.strip()
    if not expr:
        raise ExtractionError("Extract expression must not be empty")
    lowered = expr.lower()
    if expr == "status":
        return response.status
    if expr == "text":
        return response.text
    if expr == "json":
        return _as_json(response, expression)
    if lowered.startswith("header:"):
        name = expr[len("header:") :].strip()
        if not name:
            raise ExtractionError(f"Invalid extract expression {expression!r}: missing header name")
        if name not in response.headers:
            raise ExtractionError(f"Cannot extract {expression!r}: response header {name!r} not found")
        return response.headers[name]
    if lowered.startswith("cookie:"):
        name = expr[len("cookie:") :].strip()
        if not name:
            raise ExtractionError(f"Invalid extract expression {expression!r}: missing cookie name")
        if name not in response.cookies:
            raise ExtractionError(f"Cannot extract {expression!r}: cookie {name!r} not found")
        return response.cookies[name]
    if lowered.startswith("json:"):
        path = expr[len("json:") :].strip() or "$"
    else:
        path = expr
    data = _as_json(response, expression)
    try:
        found, value = lookup_json_path(data, path)
    except _PathSyntaxError as exc:
        raise ExtractionError(f"Invalid JSON path in extract expression {expression!r}: {exc}") from exc
    if not found:
        raise ExtractionError(f"Cannot extract {expression!r}: JSON path {path!r} was not found")
    return value
