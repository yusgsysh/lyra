"""``ctx.crypto``: a thin, stateless facade over :mod:`apitest.crypto`."""

from __future__ import annotations

from typing import Any

from apitest.crypto import aes as _aes
from apitest.crypto import encoding as _encoding
from apitest.crypto import hash as _hash
from apitest.crypto import hmac as _hmac
from apitest.crypto import rsa as _rsa
from apitest.crypto.encoding import TextLike


class CryptoKit:
    """Cryptography helpers exposed to scripts as ``ctx.crypto``.

    All functions accept ``str`` or bytes.  Digest/HMAC functions return hex
    text by default.  RSA signatures and ciphertexts are Base64 text by default
    and AES ciphertexts are Base64 text by default.  Use ``output=`` (and
    ``input_format=`` / ``signature_format=``) for other encodings.
    """

    # -- hashing ----------------------------------------------------------

    def md5(self, data: TextLike, *, encoding: str = "utf-8", output: str = "hex") -> str | bytes:
        return _hash.md5(data, encoding=encoding, output=output)

    def sha1(self, data: TextLike, *, encoding: str = "utf-8", output: str = "hex") -> str | bytes:
        return _hash.sha1(data, encoding=encoding, output=output)

    def sha256(self, data: TextLike, *, encoding: str = "utf-8", output: str = "hex") -> str | bytes:
        return _hash.sha256(data, encoding=encoding, output=output)

    def sha384(self, data: TextLike, *, encoding: str = "utf-8", output: str = "hex") -> str | bytes:
        return _hash.sha384(data, encoding=encoding, output=output)

    def sha512(self, data: TextLike, *, encoding: str = "utf-8", output: str = "hex") -> str | bytes:
        return _hash.sha512(data, encoding=encoding, output=output)

    def hash(
        self, algorithm: str, data: TextLike, *, encoding: str = "utf-8", output: str = "hex"
    ) -> str | bytes:
        return _hash.hash_digest(algorithm, data, encoding=encoding, output=output)

    # -- HMAC -------------------------------------------------------------

    def hmac(
        self,
        algorithm: str,
        message: TextLike,
        key: TextLike,
        *,
        encoding: str = "utf-8",
        key_encoding: str | None = None,
        output: str = "hex",
    ) -> str | bytes:
        return _hmac.hmac_digest(
            algorithm, message, key, encoding=encoding, key_encoding=key_encoding, output=output
        )

    def hmac_md5(
        self, message: TextLike, key: TextLike, *, encoding: str = "utf-8",
        key_encoding: str | None = None, output: str = "hex",
    ) -> str | bytes:
        return _hmac.hmac_md5(message, key, encoding=encoding, key_encoding=key_encoding, output=output)

    def hmac_sha1(
        self, message: TextLike, key: TextLike, *, encoding: str = "utf-8",
        key_encoding: str | None = None, output: str = "hex",
    ) -> str | bytes:
        return _hmac.hmac_sha1(message, key, encoding=encoding, key_encoding=key_encoding, output=output)

    def hmac_sha256(
        self, message: TextLike, key: TextLike, *, encoding: str = "utf-8",
        key_encoding: str | None = None, output: str = "hex",
    ) -> str | bytes:
        return _hmac.hmac_sha256(message, key, encoding=encoding, key_encoding=key_encoding, output=output)

    def hmac_sha384(
        self, message: TextLike, key: TextLike, *, encoding: str = "utf-8",
        key_encoding: str | None = None, output: str = "hex",
    ) -> str | bytes:
        return _hmac.hmac_sha384(message, key, encoding=encoding, key_encoding=key_encoding, output=output)

    def hmac_sha512(
        self, message: TextLike, key: TextLike, *, encoding: str = "utf-8",
        key_encoding: str | None = None, output: str = "hex",
    ) -> str | bytes:
        return _hmac.hmac_sha512(message, key, encoding=encoding, key_encoding=key_encoding, output=output)

    # -- RSA --------------------------------------------------------------

    def rsa_sign(self, data: TextLike, private_key: TextLike, **kwargs: Any) -> str | bytes:
        """Sign data; see :func:`apitest.crypto.rsa.rsa_sign`."""

        return _rsa.rsa_sign(data, private_key, **kwargs)

    def rsa_verify(self, data: TextLike, signature: TextLike, public_key: TextLike, **kwargs: Any) -> bool:
        """Verify a signature; returns False for an invalid signature."""

        return _rsa.rsa_verify(data, signature, public_key, **kwargs)

    def rsa_encrypt(self, data: TextLike, public_key: TextLike, **kwargs: Any) -> str | bytes:
        """Encrypt with RSA-OAEP (default) or PKCS#1 v1.5."""

        return _rsa.rsa_encrypt(data, public_key, **kwargs)

    def rsa_decrypt(self, data: TextLike, private_key: TextLike, **kwargs: Any) -> bytes | str:
        """Decrypt RSA ciphertext; returns bytes unless ``output="text"``."""

        return _rsa.rsa_decrypt(data, private_key, **kwargs)

    # -- AES --------------------------------------------------------------

    def aes_encrypt(self, data: TextLike, key: TextLike, **kwargs: Any) -> str | bytes:
        """Encrypt with AES-GCM (default), CBC or ECB."""

        return _aes.aes_encrypt(data, key, **kwargs)

    def aes_decrypt(self, data: TextLike, key: TextLike, **kwargs: Any) -> bytes | str:
        """Decrypt AES ciphertext; returns bytes unless ``output="text"``."""

        return _aes.aes_decrypt(data, key, **kwargs)

    # -- encoding ---------------------------------------------------------

    def base64_encode(self, data: TextLike, *, encoding: str = "utf-8") -> str:
        return _encoding.base64_encode(data, encoding=encoding)

    def base64_decode(self, data: TextLike, *, encoding: str = "utf-8", as_bytes: bool = False) -> str | bytes:
        return _encoding.base64_decode(data, encoding=encoding, as_bytes=as_bytes)

    def base64url_encode(self, data: TextLike, *, encoding: str = "utf-8") -> str:
        return _encoding.base64_encode(data, encoding=encoding, urlsafe=True)

    def base64url_decode(self, data: TextLike, *, encoding: str = "utf-8", as_bytes: bool = False) -> str | bytes:
        return _encoding.base64_decode(data, encoding=encoding, urlsafe=True, as_bytes=as_bytes)

    def hex_encode(self, data: TextLike, *, encoding: str = "utf-8") -> str:
        return _encoding.hex_encode(data, encoding=encoding)

    def hex_decode(self, data: TextLike, *, encoding: str = "utf-8", as_bytes: bool = False) -> str | bytes:
        return _encoding.hex_decode(data, encoding=encoding, as_bytes=as_bytes)

    def url_encode(self, data: TextLike, *, safe: str = "", plus: bool = False, encoding: str = "utf-8") -> str:
        return _encoding.url_encode(data, encoding=encoding, safe=safe, plus=plus)

    def url_decode(self, data: str, *, plus: bool = False, encoding: str = "utf-8") -> str:
        return _encoding.url_decode(data, encoding=encoding, plus=plus)
