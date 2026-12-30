"""Message digest helpers (MD5, SHA-1, SHA-256, SHA-384, SHA-512)."""

from __future__ import annotations

import hashlib

from apitest.core.exceptions import CryptoError
from apitest.crypto.encoding import TextLike, encode_bytes, to_bytes

_ALGORITHMS = {
    "md5": "md5",
    "sha1": "sha1",
    "sha256": "sha256",
    "sha384": "sha384",
    "sha512": "sha512",
}


def normalize_hash_name(algorithm: str) -> str:
    key = algorithm.lower().replace("-", "").replace("_", "")
    if key not in _ALGORITHMS:
        supported = ", ".join(name.upper() for name in _ALGORITHMS)
        raise CryptoError(f"Unsupported hash algorithm {algorithm!r}; supported: {supported}")
    return _ALGORITHMS[key]


def hash_digest(
    algorithm: str,
    data: TextLike,
    *,
    encoding: str = "utf-8",
    output: str = "hex",
) -> str | bytes:
    """Compute a digest and return hex (default), base64, or raw bytes."""

    name = normalize_hash_name(algorithm)
    digest = hashlib.new(name, to_bytes(data, encoding)).digest()
    return encode_bytes(digest, output)


def md5(data: TextLike, *, encoding: str = "utf-8", output: str = "hex") -> str | bytes:
    return hash_digest("md5", data, encoding=encoding, output=output)


def sha1(data: TextLike, *, encoding: str = "utf-8", output: str = "hex") -> str | bytes:
    return hash_digest("sha1", data, encoding=encoding, output=output)


def sha256(data: TextLike, *, encoding: str = "utf-8", output: str = "hex") -> str | bytes:
    return hash_digest("sha256", data, encoding=encoding, output=output)


def sha384(data: TextLike, *, encoding: str = "utf-8", output: str = "hex") -> str | bytes:
    return hash_digest("sha384", data, encoding=encoding, output=output)


def sha512(data: TextLike, *, encoding: str = "utf-8", output: str = "hex") -> str | bytes:
    return hash_digest("sha512", data, encoding=encoding, output=output)
