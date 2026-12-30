"""HMAC helpers (MD5, SHA-1, SHA-256, SHA-384, SHA-512)."""

from __future__ import annotations

import hmac as _stdlib_hmac

from apitest.core.exceptions import CryptoError
from apitest.crypto.encoding import TextLike, encode_bytes, to_bytes
from apitest.crypto.hash import normalize_hash_name


def hmac_digest(
    algorithm: str,
    message: TextLike,
    key: TextLike,
    *,
    encoding: str = "utf-8",
    key_encoding: str | None = None,
    output: str = "hex",
) -> str | bytes:
    """Compute an HMAC and return hex (default), base64, or raw bytes."""

    name = normalize_hash_name(algorithm)
    msg_bytes = to_bytes(message, encoding)
    key_bytes = to_bytes(key, key_encoding or encoding)
    if not key_bytes:
        raise CryptoError("HMAC key must not be empty")
    digest = _stdlib_hmac.new(key_bytes, msg_bytes, name).digest()
    return encode_bytes(digest, output)


def hmac_md5(
    message: TextLike,
    key: TextLike,
    *,
    encoding: str = "utf-8",
    key_encoding: str | None = None,
    output: str = "hex",
) -> str | bytes:
    return hmac_digest("md5", message, key, encoding=encoding, key_encoding=key_encoding, output=output)


def hmac_sha1(
    message: TextLike,
    key: TextLike,
    *,
    encoding: str = "utf-8",
    key_encoding: str | None = None,
    output: str = "hex",
) -> str | bytes:
    return hmac_digest("sha1", message, key, encoding=encoding, key_encoding=key_encoding, output=output)


def hmac_sha256(
    message: TextLike,
    key: TextLike,
    *,
    encoding: str = "utf-8",
    key_encoding: str | None = None,
    output: str = "hex",
) -> str | bytes:
    return hmac_digest("sha256", message, key, encoding=encoding, key_encoding=key_encoding, output=output)


def hmac_sha384(
    message: TextLike,
    key: TextLike,
    *,
    encoding: str = "utf-8",
    key_encoding: str | None = None,
    output: str = "hex",
) -> str | bytes:
    return hmac_digest("sha384", message, key, encoding=encoding, key_encoding=key_encoding, output=output)


def hmac_sha512(
    message: TextLike,
    key: TextLike,
    *,
    encoding: str = "utf-8",
    key_encoding: str | None = None,
    output: str = "hex",
) -> str | bytes:
    return hmac_digest("sha512", message, key, encoding=encoding, key_encoding=key_encoding, output=output)
