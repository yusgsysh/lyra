"""Secret redaction shared by logs and every report format.

Two complementary mechanisms are used:

* **Exact value masking** - any value registered with :meth:`add_sensitive`
  (resolved secrets, passwords, bearer tokens, cookie values, ...) is replaced
  wherever it appears in text, including inside larger strings.
* **Key-based masking** - dictionary entries and values whose key looks like a
  credential (``Authorization``, ``Cookie``, ``password``, ``token`` ...) are
  always replaced with ``***``, even if the value was never registered.
"""

from __future__ import annotations

import re
import threading
from collections.abc import Mapping
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

MASK = "***"

_SENSITIVE_KEY_RE = re.compile(
    r"(authorization|cookie|password|passwd|pwd|secret|"
    r"token(?!s\b|_?(?:count|limit|ttl|type|length|len|expires?|expiry))|"
    r"api[-_]?key|access[-_]?key|private[-_]?key|client[-_]?secret|"
    r"credential|x-api-key|session[-_]?id|"
    # Bare forms: 'key' and 'auth' as standalone words (Google-style ?key=...,
    # 'Auth' headers).  Lookarounds avoid 'sort_key', 'keyspace', 'author'.
    r"(?<![a-z_-])key(?![a-z_-])|(?<![a-z_-])auth(?![a-z_-]))",
    re.IGNORECASE,
)


def is_sensitive_key(key: object) -> bool:
    """Return True when a field/header/query name is credential-like."""

    return isinstance(key, str) and bool(_SENSITIVE_KEY_RE.search(key))


class Redactor:
    """Thread-safe registry and replacer for sensitive values."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._secrets: set[str] = set()
        self._sensitive_keys: set[str] = set()

    def add_sensitive_key(self, key: str) -> None:
        """Declare a field/header/parameter name as sensitive."""

        if isinstance(key, str) and key.strip():
            with self._lock:
                self._sensitive_keys.add(key.strip().lower())

    def is_sensitive_key(self, key: object) -> bool:
        """Return True for built-in credential patterns or declared fields."""

        if not isinstance(key, str):
            return False
        if is_sensitive_key(key):
            return True
        with self._lock:
            return key.strip().lower() in self._sensitive_keys

    def add_sensitive(self, value: Any) -> None:
        """Register a value (or the leaves of a container) for masking."""

        if value is None:
            return
        if isinstance(value, Mapping):
            for item in value.values():
                self.add_sensitive(item)
            return
        if isinstance(value, (list, tuple, set, frozenset)):
            for item in value:
                self.add_sensitive(item)
            return
        if isinstance(value, (bytes, bytearray)):
            text = bytes(value).decode("utf-8", errors="replace")
        else:
            text = str(value)
        if not text:
            return
        with self._lock:
            self._secrets.add(text)

    def add_sensitive_values(self, values: Any) -> None:
        self.add_sensitive(values)

    @property
    def secret_count(self) -> int:
        with self._lock:
            return len(self._secrets)

    def _snapshot(self) -> list[str]:
        with self._lock:
            # Longest first so a secret containing another is masked wholly.
            return sorted(self._secrets, key=len, reverse=True)

    def redact_text(self, text: str) -> str:
        """Mask every registered secret and sensitive key=value pair in text."""

        result = text
        for secret in self._snapshot():
            if secret in result:
                result = result.replace(secret, MASK)
        return result

    def redact_value(self, value: Any, *, key: str | None = None) -> Any:
        """Recursively redact structured data for reporting."""

        if key is not None and self.is_sensitive_key(key):
            if value is None:
                return None
            return MASK
        if isinstance(value, Mapping):
            return {str(k): self.redact_value(v, key=str(k)) for k, v in value.items()}
        if isinstance(value, (list, tuple, set, frozenset)):
            return [self.redact_value(item, key=key) for item in value]
        if isinstance(value, (bytes, bytearray)):
            return self.redact_text(bytes(value).decode("utf-8", errors="replace"))
        if isinstance(value, str):
            return self.redact_text(value)
        return value

    def redact_url(self, url: str) -> str:
        """Mask URL userinfo and credential-like query parameters."""

        try:
            parts = urlsplit(url)
        except ValueError:
            return self.redact_text(url)
        netloc = parts.netloc
        if "@" in netloc:
            userinfo, host = netloc.rsplit("@", 1)
            if ":" in userinfo:
                user, _password = userinfo.split(":", 1)
                netloc = f"{user}:{MASK}@{host}"
            else:
                netloc = f"{MASK}@{host}"
        query = parts.query
        if query:
            pairs = parse_qsl(query, keep_blank_values=True)
            redacted_pairs = [
                (k, MASK if self.is_sensitive_key(k) else self.redact_text(v)) for k, v in pairs
            ]
            query = urlencode(redacted_pairs, doseq=True, safe="*")
        fragment = parts.fragment
        if fragment:
            # OAuth implicit-style flows put access tokens in the fragment
            # (#access_token=...); apply the same key-based masking as queries.
            frag_pairs = parse_qsl(fragment, keep_blank_values=True)
            if frag_pairs:
                redacted_frag = [
                    (k, MASK if self.is_sensitive_key(k) else self.redact_text(v))
                    for k, v in frag_pairs
                ]
                fragment = urlencode(redacted_frag, doseq=True, safe="*")
            else:
                fragment = self.redact_text(fragment)
        rebuilt = urlunsplit((parts.scheme, netloc, parts.path, query, fragment))
        return self.redact_text(rebuilt)

    def redact_target(self, target: str, value: Any) -> Any:
        """Redact an assertion actual value based on both key and JSON path."""

        if self.is_sensitive_key(target):
            return MASK
        return self.redact_value(value)
