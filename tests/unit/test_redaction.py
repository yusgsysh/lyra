from __future__ import annotations

import logging

from lyra.utils.logging import ContextLogger, RedactingFilter
from lyra.utils.redaction import MASK, Redactor, is_sensitive_key


def test_literal_and_structured_redaction() -> None:
    redactor = Redactor()
    redactor.add_sensitive("s3cr3t-value")
    redactor.add_sensitive({"nested": ["another-secret"]})
    assert redactor.redact_text("token=s3cr3t-value&x=1") == "token=***&x=1"
    data = {
        "Authorization": "Bearer abc",
        "headers": {"cookie": "sid=1", "X-Trace": "keep"},
        "message": "leaked s3cr3t-value here",
        "items": ["ok", "another-secret"],
        "password": None,
    }
    redacted = redactor.redact_value(data)
    assert redacted["Authorization"] == MASK
    assert redacted["headers"]["cookie"] == MASK
    assert redacted["headers"]["X-Trace"] == "keep"
    assert redacted["message"] == "leaked *** here"
    assert redacted["items"] == ["ok", "***"]
    assert redacted["password"] is None


def test_sensitive_key_detection() -> None:
    for key in (
        "Authorization",
        "Proxy-Authorization",
        "Cookie",
        "Set-Cookie",
        "password",
        "api_key",
        "X-API-Key",
        "access_token",
        "client_secret",
        "session_id",
        "credentials",
    ):
        assert is_sensitive_key(key), key
    for key in ("token_count", "max_tokens", "token_type", "Content-Type", "username", "monkey"):
        assert not is_sensitive_key(key), key


def test_declared_sensitive_keys_extend_redaction() -> None:
    redactor = Redactor()
    redactor.add_sensitive_key("X-Custom-Blob")
    redactor.add_sensitive_key("custom_field")
    assert redactor.is_sensitive_key("x-custom-blob")
    assert redactor.is_sensitive_key("Custom_Field")
    assert not is_sensitive_key("custom_field")
    redacted = redactor.redact_value(
        {"Custom_Field": "secret-value", "headers": {"X-Custom-Blob": "other"}}
    )
    assert redacted == {"Custom_Field": MASK, "headers": {"X-Custom-Blob": MASK}}
    url = redactor.redact_url("https://example.test/x?custom_field=abc")
    assert "custom_field=***" in url


def test_url_redaction() -> None:
    redactor = Redactor()
    redactor.add_sensitive("hunter2")
    url = "https://user:hunter2@example.test/path?api_key=abc123&q=hello+hunter2#frag"
    redacted = redactor.redact_url(url)
    assert "hunter2" not in redacted
    assert "abc123" not in redacted
    assert "api_key=***" in redacted
    assert "user:***@" in redacted
    assert "#frag" in redacted


def test_logging_filter_and_context_logger_redact(caplog) -> None:
    redactor = Redactor()
    redactor.add_sensitive("topsecret")
    logger = logging.getLogger("lyra-test-redact")
    logger.setLevel(logging.DEBUG)
    logger.propagate = True
    handler = logging.StreamHandler()
    handler.addFilter(RedactingFilter(redactor))
    logger.addHandler(handler)
    try:
        with caplog.at_level(logging.DEBUG, logger="lyra-test-redact"):
            ctx_logger = ContextLogger(logger, redactor, prefix="task")
            ctx_logger.info("value is %s", "topsecret")
            ctx_logger.warning("Authorization: Bearer topsecret")
        assert "topsecret" not in caplog.text
        assert "***" in caplog.text
        assert "[task]" in caplog.text
    finally:
        logger.removeHandler(handler)
