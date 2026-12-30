"""RSA signing, verification, encryption and decryption.

Signing and encryption are deliberately separate operations:

* Signatures use PKCS#1 v1.5 or PSS and are verified with the public key.
* Encryption uses PKCS#1 v1.5 or OAEP and is decrypted with the private key.
"""

from __future__ import annotations

from typing import Literal

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding as asym_padding

from apitest.core.exceptions import CryptoError, DecodingError
from apitest.crypto.encoding import TextLike, decode_encoded, encode_bytes, to_bytes, to_text
from apitest.crypto.keys import load_private_key, load_public_key

_HASHES: dict[str, type[hashes.HashAlgorithm]] = {
    "SHA1": hashes.SHA1,
    "SHA224": hashes.SHA224,
    "SHA256": hashes.SHA256,
    "SHA384": hashes.SHA384,
    "SHA512": hashes.SHA512,
}


def _hash_algorithm(name: str) -> hashes.HashAlgorithm:
    key = name.upper().replace("-", "").replace("_", "")
    if key not in _HASHES:
        supported = ", ".join(_HASHES)
        raise CryptoError(f"Unsupported digest algorithm {name!r}; supported: {supported}")
    return _HASHES[key]()


def _padding_mode(padding: str, *, allowed: tuple[str, ...], operation: str) -> str:
    normalized = padding.upper().replace("-", "").replace("_", "").replace(".", "")
    if normalized in ("PKCS1V15", "PKCS1"):
        name = "PKCS1v15"
    elif normalized == "PSS":
        name = "PSS"
    elif normalized == "OAEP":
        name = "OAEP"
    else:
        name = padding.upper()
    if name not in allowed:
        raise CryptoError(
            f"Padding {padding!r} is not supported for RSA {operation}; allowed: {', '.join(allowed)}"
        )
    return name


def _oaep_padding(algorithm: str, label: str | bytes | None) -> asym_padding.OAEP:
    hash_alg = _hash_algorithm(algorithm)
    label_bytes = None if label is None else to_bytes(label)
    return asym_padding.OAEP(
        mgf=asym_padding.MGF1(algorithm=hash_alg),
        algorithm=hash_alg,
        label=label_bytes,
    )


def _pss_padding(algorithm: str, salt_length: int | None) -> asym_padding.PSS:
    hash_alg = _hash_algorithm(algorithm)
    if salt_length is None:
        length: int = asym_padding.PSS.DIGEST_LENGTH
    elif salt_length == -1:
        length = asym_padding.PSS.MAX_LENGTH
    elif salt_length >= 0:
        length = salt_length
    else:
        raise CryptoError("pss_salt_length must be a non-negative integer or -1 for maximum")
    return asym_padding.PSS(mgf=asym_padding.MGF1(algorithm=hash_alg), salt_length=length)


def _signature_decoder(signature: TextLike, signature_format: str | None) -> bytes:
    if signature_format is not None:
        return decode_encoded(signature, signature_format)
    if isinstance(signature, str):
        return decode_encoded(signature, "base64")
    return to_bytes(signature)


def rsa_sign(
    data: TextLike,
    private_key: TextLike,
    *,
    algorithm: str = "SHA256",
    padding: str = "PKCS1v15",
    output: str = "base64",
    password: str | bytes | None = None,
    key_format: str = "auto",
    pss_salt_length: int | None = None,
    encoding: str = "utf-8",
) -> str | bytes:
    """Sign ``data`` with an RSA private key.

    Returns base64 text by default; use ``output="hex"`` or ``output="bytes"``
    for other representations.  PSS salt length defaults to the digest length.
    """

    mode = _padding_mode(padding, allowed=("PKCS1v15", "PSS"), operation="signing")
    key = load_private_key(private_key, password=password, key_format=key_format)
    payload = to_bytes(data, encoding)
    hash_alg = _hash_algorithm(algorithm)
    if mode == "PKCS1v15":
        pad = asym_padding.PKCS1v15()
    else:
        pad = _pss_padding(algorithm, pss_salt_length)
    try:
        signature = key.sign(payload, pad, hash_alg)
    except ValueError as exc:
        raise CryptoError(f"RSA signing failed: {exc}") from exc
    return encode_bytes(signature, output)


def rsa_verify(
    data: TextLike,
    signature: TextLike,
    public_key: TextLike,
    *,
    algorithm: str = "SHA256",
    padding: str = "PKCS1v15",
    signature_format: str | None = None,
    key_format: str = "auto",
    password: str | bytes | None = None,
    pss_salt_length: int | None = None,
    encoding: str = "utf-8",
) -> bool:
    """Verify an RSA signature.  Returns ``False`` for an invalid signature."""

    mode = _padding_mode(padding, allowed=("PKCS1v15", "PSS"), operation="verification")
    key = load_public_key(public_key, key_format=key_format, password=password)
    payload = to_bytes(data, encoding)
    signature_bytes = _signature_decoder(signature, signature_format)
    hash_alg = _hash_algorithm(algorithm)
    if mode == "PKCS1v15":
        pad: asym_padding.AsymmetricPadding = asym_padding.PKCS1v15()
    else:
        pad = _pss_padding(algorithm, pss_salt_length)
    try:
        key.verify(signature_bytes, payload, pad, hash_alg)
    except InvalidSignature:
        return False
    return True


def rsa_encrypt(
    data: TextLike,
    public_key: TextLike,
    *,
    padding: str = "OAEP",
    algorithm: str = "SHA256",
    label: str | bytes | None = None,
    output: str = "base64",
    key_format: str = "auto",
    password: str | bytes | None = None,
    encoding: str = "utf-8",
) -> str | bytes:
    """Encrypt data with an RSA public key using OAEP or PKCS#1 v1.5."""

    mode = _padding_mode(padding, allowed=("OAEP", "PKCS1v15"), operation="encryption")
    key = load_public_key(public_key, key_format=key_format, password=password)
    payload = to_bytes(data, encoding)
    if mode == "OAEP":
        pad: asym_padding.AsymmetricPadding = _oaep_padding(algorithm, label)
    else:
        if label is not None:
            raise CryptoError("label is only supported with OAEP padding")
        pad = asym_padding.PKCS1v15()
    try:
        ciphertext = key.encrypt(payload, pad)
    except ValueError as exc:
        raise CryptoError(f"RSA encryption failed: {exc}") from exc
    return encode_bytes(ciphertext, output)


def rsa_decrypt(
    data: TextLike,
    private_key: TextLike,
    *,
    padding: str = "OAEP",
    algorithm: str = "SHA256",
    label: str | bytes | None = None,
    input_format: str | None = None,
    output: Literal["bytes", "text"] = "bytes",
    text_encoding: str = "utf-8",
    password: str | bytes | None = None,
    key_format: str = "auto",
) -> bytes | str:
    """Decrypt RSA ciphertext.

    Text input is Base64-decoded by default.  Use ``input_format="hex"`` or
    ``input_format="raw"`` for other representations.  Output is bytes unless
    ``output="text"``.
    """

    mode = _padding_mode(padding, allowed=("OAEP", "PKCS1v15"), operation="decryption")
    key = load_private_key(private_key, password=password, key_format=key_format)
    if input_format is not None:
        ciphertext = decode_encoded(data, input_format)
    elif isinstance(data, str):
        try:
            ciphertext = decode_encoded(data, "base64")
        except DecodingError as exc:
            raise DecodingError(f"Ciphertext is not valid base64: {exc}") from exc
    else:
        ciphertext = to_bytes(data)
    if mode == "OAEP":
        pad: asym_padding.AsymmetricPadding = _oaep_padding(algorithm, label)
    else:
        if label is not None:
            raise CryptoError("label is only supported with OAEP padding")
        pad = asym_padding.PKCS1v15()
    try:
        plaintext = key.decrypt(ciphertext, pad)
    except ValueError as exc:
        raise CryptoError("RSA decryption failed: invalid ciphertext, key or padding") from exc
    if output == "bytes":
        return plaintext
    if output == "text":
        return to_text(plaintext, text_encoding)
    raise CryptoError(f"Unsupported output {output!r}; use 'bytes' or 'text'")
