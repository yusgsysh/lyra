"""Symmetric AES helpers: GCM (AEAD), CBC and ECB with explicit padding.

Combined ciphertext format (before Base64/hex encoding):

* GCM: ``nonce (12 bytes) || ciphertext || tag (16 bytes)``
* CBC: ``iv (16 bytes) || ciphertext``
* ECB: ``ciphertext`` (no IV)

GCM and CBC generate a fresh random nonce/IV for every call.  ECB is provided
only for legacy interoperability and emits a :class:`SecurityWarning`.
"""

from __future__ import annotations

import os
import warnings
from typing import Literal

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import padding as sym_padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from apitest.core.exceptions import CryptoError, DecodingError
from apitest.crypto.encoding import TextLike, decode_encoded, encode_bytes, to_bytes, to_text

AES_BLOCK_SIZE = 16
GCM_NONCE_SIZE = 12
_VALID_KEY_SIZES = (16, 24, 32)


class SecurityWarning(UserWarning):
    """Emitted when an insecure cryptographic option (such as AES-ECB) is used."""


def _mode_name(mode: str) -> str:
    normalized = mode.upper().replace("-", "").replace("_", "")
    if normalized not in ("GCM", "CBC", "ECB"):
        raise CryptoError(f"Unsupported AES mode {mode!r}; use GCM, CBC or ECB")
    return normalized


def _normalize_key(key: TextLike, key_format: str, key_encoding: str) -> bytes:
    fmt = key_format.lower()
    if isinstance(key, str):
        if fmt == "raw":
            raw = key.encode(key_encoding)
        elif fmt in ("base64", "base64url"):
            raw = decode_encoded(key, "base64url" if fmt == "base64url" else "base64")
        elif fmt == "hex":
            raw = decode_encoded(key, "hex")
        else:
            raise CryptoError(f"Unsupported key format {key_format!r}; use raw, base64, base64url or hex")
    elif isinstance(key, (bytes, bytearray, memoryview)):
        if fmt == "raw":
            raw = bytes(key)
        elif fmt in ("base64", "base64url"):
            raw = decode_encoded(bytes(key), "base64url" if fmt == "base64url" else "base64")
        elif fmt == "hex":
            raw = decode_encoded(bytes(key), "hex")
        else:
            raise CryptoError(f"Unsupported key format {key_format!r}; use raw, base64, base64url or hex")
    else:
        raise CryptoError(f"AES key must be str or bytes, got {type(key).__name__}")
    if len(raw) not in _VALID_KEY_SIZES:
        raise CryptoError(
            f"AES key must be 16, 24 or 32 bytes; got {len(raw)} bytes"
        )
    return raw


def _payload_bytes(data: TextLike, encoding: str) -> bytes:
    return to_bytes(data, encoding)


def _decode_ciphertext(data: TextLike, input_format: str | None) -> bytes:
    if input_format is not None:
        return decode_encoded(data, input_format)
    if isinstance(data, str):
        return decode_encoded(data, "base64")
    return to_bytes(data)


def _aad(associated_data: TextLike | None) -> bytes | None:
    return None if associated_data is None else to_bytes(associated_data)


def _pad(plaintext: bytes, padding: str) -> bytes:
    mode = padding.upper()
    if mode == "NONE":
        if len(plaintext) % AES_BLOCK_SIZE != 0:
            raise CryptoError("padding='none' requires input length to be a multiple of 16 bytes")
        return plaintext
    if mode in ("PKCS7", "PKCS5"):
        padder = sym_padding.PKCS7(AES_BLOCK_SIZE * 8).padder()
        return padder.update(plaintext) + padder.finalize()
    raise CryptoError(f"Unsupported padding {padding!r}; use PKCS7 or none")


def _unpad(padded: bytes, padding: str) -> bytes:
    mode = padding.upper()
    if mode == "NONE":
        if len(padded) % AES_BLOCK_SIZE != 0:
            raise CryptoError("Ciphertext length is not a multiple of 16 bytes")
        return padded
    if mode in ("PKCS7", "PKCS5"):
        if not padded or len(padded) % AES_BLOCK_SIZE != 0:
            raise CryptoError("Invalid padded ciphertext length")
        unpadder = sym_padding.PKCS7(AES_BLOCK_SIZE * 8).unpadder()
        try:
            return unpadder.update(padded) + unpadder.finalize()
        except ValueError as exc:
            raise CryptoError("AES decryption failed: invalid padding or key") from exc
    raise CryptoError(f"Unsupported padding {padding!r}; use PKCS7 or none")


def _ecb_warning(operation: str) -> None:
    warnings.warn(
        f"AES-ECB is insecure ({operation}): identical plaintext blocks produce identical "
        "ciphertext blocks and the mode provides no semantic security. Use AES-GCM instead.",
        SecurityWarning,
        stacklevel=3,
    )


def _block_encrypt(mode: str, key: bytes, data: bytes, padding: str) -> bytes:
    if mode == "ECB":
        _ecb_warning("encryption")
        padded = _pad(data, padding)
        encryptor = Cipher(algorithms.AES(key), modes.ECB()).encryptor()
        return encryptor.update(padded) + encryptor.finalize()
    # CBC
    iv = os.urandom(AES_BLOCK_SIZE)
    padded = _pad(data, padding)
    encryptor = Cipher(algorithms.AES(key), modes.CBC(iv)).encryptor()
    ciphertext = encryptor.update(padded) + encryptor.finalize()
    return iv + ciphertext


def _block_decrypt(mode: str, key: bytes, data: bytes, padding: str) -> bytes:
    if mode == "ECB":
        _ecb_warning("decryption")
        if not data:
            if padding.upper() == "NONE":
                return b""
            raise CryptoError("AES decryption failed: ciphertext is empty")
        if len(data) % AES_BLOCK_SIZE != 0:
            raise CryptoError("AES decryption failed: ciphertext length is not a multiple of 16 bytes")
        decryptor = Cipher(algorithms.AES(key), modes.ECB()).decryptor()
        plaintext = decryptor.update(data) + decryptor.finalize()
        return _unpad(plaintext, padding)
    # CBC
    if len(data) < AES_BLOCK_SIZE:
        raise CryptoError("AES decryption failed: ciphertext is too short to contain an IV")
    iv, ciphertext = data[:AES_BLOCK_SIZE], data[AES_BLOCK_SIZE:]
    if len(ciphertext) % AES_BLOCK_SIZE != 0:
        raise CryptoError("AES decryption failed: invalid ciphertext length")
    decryptor = Cipher(algorithms.AES(key), modes.CBC(iv)).decryptor()
    padded = decryptor.update(ciphertext) + decryptor.finalize()
    return _unpad(padded, padding)


def aes_encrypt(
    data: TextLike,
    key: TextLike,
    *,
    mode: str = "GCM",
    output: str = "base64",
    key_format: str = "raw",
    key_encoding: str = "utf-8",
    encoding: str = "utf-8",
    padding: str = "PKCS7",
    associated_data: TextLike | None = None,
) -> str | bytes:
    """Encrypt data with AES-GCM, AES-CBC or AES-ECB.

    ``key_format`` selects how ``key`` is interpreted: ``raw`` (UTF-8 for str),
    ``base64``, ``base64url`` or ``hex``.  PKCS7 padding is the default for
    CBC/ECB; pass ``padding="none"`` for pre-padded block-aligned data.
    """

    mode_name = _mode_name(mode)
    key_bytes = _normalize_key(key, key_format, key_encoding)
    if mode_name == "GCM":
        if padding.upper() not in ("PKCS7", "NONE"):
            raise CryptoError(f"Unsupported padding {padding!r}")
        nonce = os.urandom(GCM_NONCE_SIZE)
        combined = nonce + AESGCM(key_bytes).encrypt(
            nonce, _payload_bytes(data, encoding), _aad(associated_data)
        )
    else:
        if associated_data is not None:
            raise CryptoError("associated_data is only supported with AES-GCM")
        combined = _block_encrypt(mode_name, key_bytes, _payload_bytes(data, encoding), padding)
    return encode_bytes(combined, output)


def aes_decrypt(
    data: TextLike,
    key: TextLike,
    *,
    mode: str = "GCM",
    input_format: str | None = None,
    output: Literal["bytes", "text"] = "bytes",
    text_encoding: str = "utf-8",
    key_format: str = "raw",
    key_encoding: str = "utf-8",
    padding: str = "PKCS7",
    associated_data: TextLike | None = None,
) -> bytes | str:
    """Decrypt data produced by :func:`aes_encrypt`.

    Text input is Base64-decoded by default; pass ``input_format="hex"`` or
    ``input_format="raw"`` as needed.  Output is raw bytes unless
    ``output="text"``.
    """

    mode_name = _mode_name(mode)
    key_bytes = _normalize_key(key, key_format, key_encoding)
    try:
        combined = _decode_ciphertext(data, input_format)
    except DecodingError as exc:
        raise DecodingError(f"Ciphertext is not valid encoded data: {exc}") from exc
    if mode_name == "GCM":
        if padding.upper() not in ("PKCS7", "NONE"):
            raise CryptoError(f"Unsupported padding {padding!r}")
        if len(combined) < GCM_NONCE_SIZE + 16:
            raise CryptoError("AES-GCM decryption failed: ciphertext is too short")
        nonce, ciphertext = combined[:GCM_NONCE_SIZE], combined[GCM_NONCE_SIZE:]
        try:
            plaintext = AESGCM(key_bytes).decrypt(nonce, ciphertext, _aad(associated_data))
        except InvalidTag as exc:
            raise CryptoError(
                "AES-GCM decryption failed: authentication tag mismatch (wrong key, "
                "modified ciphertext or associated data)"
            ) from exc
    else:
        if associated_data is not None:
            raise CryptoError("associated_data is only supported with AES-GCM")
        plaintext = _block_decrypt(mode_name, key_bytes, combined, padding)
    if output == "bytes":
        return plaintext
    if output == "text":
        return to_text(plaintext, text_encoding)
    raise CryptoError(f"Unsupported output {output!r}; use 'bytes' or 'text'")
