"""PEM / DER loading for RSA private keys, public keys and certificates."""

from __future__ import annotations

from typing import Literal

from cryptography import x509
from cryptography.exceptions import UnsupportedAlgorithm
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from apitest.core.exceptions import KeyLoadError
from apitest.crypto.encoding import TextLike, to_bytes

KeyFormat = Literal["auto", "PEM", "DER"]


def _key_bytes(key: TextLike, key_format: str) -> tuple[bytes, str]:
    data = to_bytes(key)
    fmt = key_format.upper()
    if fmt == "AUTO":
        fmt = "PEM" if b"-----BEGIN" in data else "DER"
    if fmt not in ("PEM", "DER"):
        raise KeyLoadError(f"Unsupported key format {key_format!r}; use PEM, DER or auto")
    return data, fmt


def _password_bytes(password: str | bytes | None) -> bytes | None:
    if password is None:
        return None
    if isinstance(password, str):
        return password.encode("utf-8")
    if isinstance(password, (bytes, bytearray)):
        return bytes(password)
    raise KeyLoadError("Key password must be str, bytes or None")


def _load_private_rsa(key: TextLike, fmt: str, password: bytes | None) -> rsa.RSAPrivateKey:
    if fmt == "PEM":
        loaded = serialization.load_pem_private_key(key, password=password)
    else:
        loaded = serialization.load_der_private_key(key, password=password)
    if not isinstance(loaded, rsa.RSAPrivateKey):
        raise KeyLoadError(f"Expected an RSA private key, got {type(loaded).__name__}")
    return loaded


def _load_public_rsa(key: TextLike, fmt: str, password: bytes | None) -> rsa.RSAPublicKey:
    # A private key is also accepted for convenience; derive its public half.
    try:
        loaded = _load_private_rsa(key, fmt, password)
    except Exception:
        loaded = None
    if loaded is not None:
        return loaded.public_key()

    try:
        if fmt == "PEM":
            public = serialization.load_pem_public_key(key)
        else:
            public = serialization.load_der_public_key(key)
    except (ValueError, TypeError, UnsupportedAlgorithm):
        # Fall back to an X.509 certificate carrying the public key.
        try:
            cert = (
                x509.load_pem_x509_certificate(key)
                if fmt == "PEM"
                else x509.load_der_x509_certificate(key)
            )
        except Exception as cert_exc:
            raise KeyLoadError(
                f"Failed to load {fmt} public key or certificate"
            ) from cert_exc
        public = cert.public_key()

    if not isinstance(public, rsa.RSAPublicKey):
        raise KeyLoadError(f"Expected an RSA public key, got {type(public).__name__}")
    return public


def load_private_key(
    key: TextLike,
    *,
    password: str | bytes | None = None,
    key_format: str = "auto",
) -> rsa.RSAPrivateKey:
    """Load an RSA private key from PEM or DER (optionally encrypted PEM)."""

    data, fmt = _key_bytes(key, key_format)
    try:
        return _load_private_rsa(data, fmt, _password_bytes(password))
    except KeyLoadError:
        raise
    except (ValueError, TypeError, UnsupportedAlgorithm) as exc:
        raise KeyLoadError(f"Failed to load {fmt} RSA private key: {exc}") from exc


def load_public_key(
    key: TextLike,
    *,
    key_format: str = "auto",
    password: str | bytes | None = None,
) -> rsa.RSAPublicKey:
    """Load an RSA public key from PEM/DER, a certificate, or a private key."""

    data, fmt = _key_bytes(key, key_format)
    try:
        return _load_public_rsa(data, fmt, _password_bytes(password))
    except KeyLoadError:
        raise
    except (ValueError, TypeError, UnsupportedAlgorithm) as exc:
        raise KeyLoadError(f"Failed to load {fmt} RSA public key: {exc}") from exc
