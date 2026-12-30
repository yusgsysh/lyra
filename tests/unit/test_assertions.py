from __future__ import annotations

import dataclasses
import json

import pytest

from apitest.config import AssertionSpec
from apitest.core.assertions import (
    evaluate_assertion,
    evaluate_assertions,
    extract_value,
    lookup_json_path,
)
from apitest.core.exceptions import ExtractionError, ResponseDecodeError
from apitest.core.response import Response, ResponseHeaders


def make_response(
    status: int = 200,
    body: object | None = None,
    *,
    raw_body: bytes | None = None,
    headers: dict[str, str] | list[tuple[str, str]] | None = None,
    elapsed: float = 0.05,
    cookies: dict[str, str] | None = None,
) -> Response:
    if raw_body is not None:
        content = raw_body
    elif isinstance(body, str):
        content = body.encode()
    else:
        content = json.dumps({"id": 1} if body is None else body).encode()
    return Response(
        status=status,
        headers=ResponseHeaders(headers or {"Content-Type": "application/json; charset=utf-8"}),
        body=content,
        elapsed=elapsed,
        url="http://example.test/x",
        reason="OK",
        http_version="HTTP/1.1",
        cookies=cookies or {},
    )


def check(assertion: dict, response: Response):
    spec = AssertionSpec.model_validate(assertion)
    return evaluate_assertion(spec, response)


def test_status_assertion() -> None:
    response = make_response(201)
    assert check({"status": 201}, response).passed is True
    failed = check({"status": 200}, response)
    assert failed.passed is False
    assert failed.expected == 200 and failed.actual == 201
    assert "200" in failed.message and "201" in failed.message


def test_json_path_syntax() -> None:
    data = {
        "data": {
            "id": 42,
            "items": [{"name": "a"}, {"name": "b"}],
            "odd.key": "dot",
        }
    }
    assert lookup_json_path(data, "$.data.id") == (True, 42)
    assert lookup_json_path(data, "data.items[1].name") == (True, "b")
    assert lookup_json_path(data, "$['data']['odd.key']") == (True, "dot")
    assert lookup_json_path(data, "$") == (True, data)
    assert lookup_json_path(data, "data.items[-1].name") == (True, "b")
    assert lookup_json_path(data, "data.missing") == (False, None)
    assert lookup_json_path(data, "data.items[5]") == (False, None)
    assert lookup_json_path(data, "data.id.nope") == (False, None)
    for bad in ("data..id", "data[", "data['x]", "$data"):
        with pytest.raises(ValueError):
            lookup_json_path(data, bad)


def test_json_equals_exists_and_types() -> None:
    response = make_response(
        body={
            "code": 0,
            "name": "demo",
            "active": True,
            "nothing": None,
            "items": [1, "two", {"three": 3}],
            "nested": {"token": "abc"},
            "empty": "",
        }
    )
    for assertion in (
        {"json": {"path": "code", "equals": 0}},
        {"json": {"path": "active", "equals": True}},
        {"json": {"path": "nothing", "equals": None}},
        {"json": {"path": "nothing", "exists": True}},
        {"json": {"path": "missing", "exists": False}},
        {"json": {"path": "items", "equals": [1, "two", {"three": 3}]}},
        {"json": {"path": "code", "not_equals": 1}},
        {"json": {"path": "name", "contains": "em"}},
        {"json": {"path": "items", "contains": {"three": 3}}},
        {"json": {"path": "nested", "contains": "token"}},
        {"json": {"path": "name", "matches": "^d.mo$"}},
        {"json": {"path": "code", "in": [0, 1]}},
        {"json": {"path": "code", "gte": 0}},
        {"json": {"path": "code", "lte": 0}},
        {"json": {"path": "items", "type": "array"}},
        {"json": {"path": "active", "type": "boolean"}},
        {"json": {"path": "nothing", "type": "null"}},
        {"json": {"path": "nested", "type": "object"}},
    ):
        result = check(assertion, response)
        assert result.passed, (assertion, result)

    failing = [
        {"json": {"path": "code", "equals": False}},  # bool is not int
        {"json": {"path": "active", "equals": 1}},
        {"json": {"path": "missing", "equals": None}},
        {"json": {"path": "missing", "not_equals": 1}},
        {"json": {"path": "missing", "contains": "x"}},
        {"json": {"path": "name", "contains": "zzz"}},
        {"json": {"path": "items", "contains": 9}},
        {"json": {"path": "name", "matches": "^x"}},
        {"json": {"path": "code", "in": [2, 3]}},
        {"json": {"path": "code", "gt": 0}},
        {"json": {"path": "code", "lt": 0}},
        {"json": {"path": "name", "gt": 0}},
        {"json": {"path": "name", "type": "number"}},
        {"json": {"path": "empty", "exists": False}},
        {"json": {"path": "items[0]", "equals": "1"}},
    ]
    for assertion in failing:
        assert not check(assertion, response).passed, assertion


def test_json_assertion_on_non_json_response_fails_cleanly() -> None:
    response = make_response(raw_body=b"<html>not json</html>", headers={"Content-Type": "text/html"})
    result = check({"json": {"path": "a", "exists": False}}, response)
    assert result.passed is False
    assert "not valid JSON" in result.message


def test_header_assertions() -> None:
    response = make_response(headers=[("Content-Type", "application/json; charset=utf-8"), ("X-Trace", "abc-123")])
    assert check({"header": {"name": "content-type", "contains": "application/json"}}, response).passed
    assert check({"header": {"name": "X-Trace", "equals": "abc-123"}}, response).passed
    assert check({"header": {"name": "X-Trace", "matches": r"abc-\d+"}}, response).passed
    assert check({"header": {"name": "X-Trace", "in": ["abc-123", "other"]}}, response).passed
    assert check({"header": {"name": "X-Missing", "exists": False}}, response).passed
    assert not check({"header": {"name": "X-Missing", "equals": "x"}}, response).passed
    assert not check({"header": {"name": "X-Trace", "exists": False}}, response).passed
    assert not check({"header": {"name": "X-Trace", "contains": "zzz"}}, response).passed
    result = check({"header": {"name": "X-Trace", "equals": "wrong"}}, response)
    assert result.actual == "abc-123" and result.expected == "wrong"


def test_response_time_and_multiple_assertions() -> None:
    response = make_response(elapsed=0.250)
    assert check({"response_time": {"less_than": 300}}, response).passed
    assert not check({"response_time": {"less_than": 200}}, response).passed
    assert check({"response_time": {"greater_than": 200}}, response).passed
    assert check({"response_time": {"greater_than": 200, "less_than": 300}}, response).passed
    failed = check({"response_time": {"less_than": 100, "greater_than": 500}}, response)
    assert not failed.passed
    assert failed.actual == 250.0

    results = evaluate_assertions(
        [
            AssertionSpec.model_validate({"status": 200}),
            AssertionSpec.model_validate({"status": 500}),
            AssertionSpec.model_validate({"header": {"name": "content-type", "exists": True}}),
        ],
        response,
    )
    assert [r.passed for r in results] == [True, False, True]
    # A failure in the middle does not stop the rest from being evaluated.


def test_extraction_forms() -> None:
    response = make_response(
        body={"data": {"access_token": "tok", "items": [{"id": 7}]}, "n": 1},
        headers={"X-Request-Id": "req-1", "Content-Type": "application/json"},
        cookies={"sid": "cookie-val"},
    )
    assert extract_value(response, "status") == 200
    assert extract_value(response, "header:X-Request-Id") == "req-1"
    assert extract_value(response, "header:x-request-id") == "req-1"
    assert extract_value(response, "cookie:sid") == "cookie-val"
    assert extract_value(response, "$.data.access_token") == "tok"
    assert extract_value(response, "data.items[0].id") == 7
    assert extract_value(response, "json:data.access_token") == "tok"
    assert extract_value(response, "json")["n"] == 1
    assert "access_token" in extract_value(response, "text")
    with pytest.raises(ExtractionError, match="not found"):
        extract_value(response, "$.data.missing")
    with pytest.raises(ExtractionError, match="header"):
        extract_value(response, "header:X-Missing")
    with pytest.raises(ExtractionError, match="cookie"):
        extract_value(response, "cookie:missing")
    with pytest.raises(ExtractionError, match="empty"):
        extract_value(response, "  ")
    plain = make_response(raw_body=b"plain", headers={"Content-Type": "text/plain"})
    with pytest.raises(ExtractionError, match="not valid JSON"):
        extract_value(plain, "$.x")


def test_response_is_read_only() -> None:
    response = make_response(body={"value": 1})
    with pytest.raises(dataclasses.FrozenInstanceError):
        response.status = 500  # type: ignore[misc]
    with pytest.raises(TypeError):
        response.headers["X"] = "y"  # type: ignore[index]
    with pytest.raises(AttributeError):
        response.headers._index = {}  # type: ignore[attr-defined]
    with pytest.raises(TypeError):
        response.cookies["a"] = "b"  # type: ignore[index]
    parsed = response.json()
    parsed["value"] = 999
    assert response.json()["value"] == 1
    assert response.text == '{"value": 1}'
    assert response.ok is True
    with pytest.raises(ResponseDecodeError):
        make_response(raw_body=b"nope").json()


def test_response_headers_case_insensitive_and_multi() -> None:
    headers = ResponseHeaders([("Set-Cookie", "a=1"), ("set-cookie", "b=2"), ("X-Test", "ok")])
    assert headers["SET-COOKIE"] == "a=1, b=2"
    assert headers.get("x-test") == "ok"
    assert "X-TEST" in headers
    assert headers.multi_items() == [("Set-Cookie", "a=1"), ("set-cookie", "b=2"), ("X-Test", "ok")]
    assert list(headers) == ["Set-Cookie", "X-Test"]
