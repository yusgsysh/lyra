"""Encoding helpers: Base64, Base64 URL-safe, Hex and URL percent-encoding."""

from __future__ import annotations

import base64
import binascii
from typing import Literal
from urllib.parse import quote, quote_plus, unquote, unquote_plus

from apitest.core.exceptions import CryptoError, DecodingError

TextLike = str | bytes | bytearray | memoryview
OutputFormat = Literal["base64", "base64url", "hex", "bytes"]


def to_bytes(data: TextLike, encoding: str = "utf-8") -> bytes:
    """Convert str/bytes-like input to bytes using ``encoding`` for text."""

    if isinstance(data, str):
        return data.encode(encoding)
    if isinstance(data, (bytes, bytearray, memoryview)):
        return bytes(data)
    raise CryptoError(f"Expected str or bytes-like input, got {type(data).__name__}")


def to_text(data: TextLike, encoding: str = "utf-8", *, errors: str = "strict") -> str:
    if isinstance(data, str):
        return data
    if isinstance(data, (bytes, bytearray, memoryview)):
        try:
            return bytes(data).decode(encoding, errors=errors)
        except (UnicodeDecodeError, LookupError) as exc:
            raise DecodingError(f"Cannot decode bytes as {encoding}: {exc}") from exc
    raise CryptoError(f"Expected str or bytes-like input, got {type(data).__name__}")


def encode_bytes(data: bytes, output: str) -> str | bytes:
    """Encode raw bytes as base64, base64url, hex, or return bytes unchanged."""

    fmt = output.lower()
    if fmt == "bytes":
        return data
    if fmt == "hex":
        return data.hex()
    if fmt == "base64":
        return base64.b64encode(data).decode("ascii")
    if fmt in ("base64url", "base64-url", "base64_urlsafe", "urlsafe"):
        return base64.urlsafe_b64encode(data).decode("ascii")
    raise CryptoError(f"Unsupported output format {output!r}; use base64, base64url, hex or bytes")


def decode_encoded(data: TextLike, input_format: str) -> bytes:
    """Decode a base64/base64url/hex/raw value into bytes."""

    fmt = input_format.lower()
    if fmt in ("raw", "bytes"):
        return to_bytes(data)
    if isinstance(data, (bytes, bytearray, memoryview)):
        try:
            text = bytes(data).decode("ascii")
        except UnicodeDecodeError as exc:
            raise DecodingError(f"{input_format} input must contain ASCII characters") from exc
    else:
        text = data
    if fmt == "hex":
        try:
            return bytes.fromhex(text)
        except ValueError as exc:
            raise DecodingError(f"Invalid hex input: {exc}") from exc
    if fmt == "base64":
        try:
            return base64.b64decode(text, validate=True)
        except (binascii.Error, ValueError) as exc:
            raise DecodingError(f"Invalid base64 input: {exc}") from exc
    if fmt in ("base64url", "base64-url", "base64_urlsafe", "urlsafe"):
        padded = text + "=" * (-len(text) % 4)
        try:
            return base64.urlsafe_b64decode(padded.encode("ascii"))
        except (binascii.Error, ValueError, UnicodeEncodeError) as exc:
            raise DecodingError(f"Invalid base64url input: {exc}") from exc
    raise CryptoError(
        f"Unsupported input format {input_format!r}; use base64, base64url, hex or raw"
    )


def base64_encode(data: TextLike, *, encoding: str = "utf-8", urlsafe: bool = False) -> str:
    raw = to_bytes(data, encoding)
    encoder = base64.urlsafe_b64encode if urlsafe else base64.b64encode
    return encoder(raw).decode("ascii")


def base64_decode(
    data: TextLike,
    *,
    encoding: str = "utf-8",
    urlsafe: bool = False,
    as_bytes: bool = False,
) -> str | bytes:
    text = to_text(data, "ascii")
    padded = text + "=" * (-len(text) % 4)
    try:
        if urlsafe:
            raw = base64.urlsafe_b64decode(padded.encode("ascii"))
        else:
            raw = base64.b64decode(padded, validate=True)
    except (binascii.Error, ValueError, UnicodeEncodeError) as exc:
        raise DecodingError(f"Invalid base64 input: {exc}") from exc
    return raw if as_bytes else to_text(raw, encoding)


def hex_encode(data: TextLike, *, encoding: str = "utf-8") -> str:
    return to_bytes(data, encoding).hex()


def hex_decode(data: TextLike, *, encoding: str = "utf-8", as_bytes: bool = False) -> str | bytes:
    raw = decode_encoded(data, "hex")
    return raw if as_bytes else to_text(raw, encoding)


def url_encode(data: TextLike, *, encoding: str = "utf-8", safe: str = "", plus: bool = False) -> str:
    text = to_text(data, encoding)
    return quote_plus(text, safe=safe, encoding=encoding) if plus else quote(text, safe=safe, encoding=encoding)


def url_decode(data: str, *, encoding: str = "utf-8", plus: bool = False) -> str:
    if not isinstance(data, str):
        raise CryptoError("url_decode expects a string")
    return unquote_plus(data, encoding=encoding) if plus else unquote(data, encoding=encoding)
