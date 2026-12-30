from __future__ import annotations

import base64
import hashlib
import hmac as stdlib_hmac

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from apitest.core.exceptions import CryptoError, DecodingError, KeyLoadError
from apitest.crypto import (
    SecurityWarning,
    aes_decrypt,
    aes_encrypt,
    base64_decode,
    base64_encode,
    hash_digest,
    hex_decode,
    hex_encode,
    hmac_md5,
    hmac_sha1,
    hmac_sha256,
    hmac_sha512,
    load_private_key,
    load_public_key,
    md5,
    rsa_decrypt,
    rsa_encrypt,
    rsa_sign,
    rsa_verify,
    sha1,
    sha256,
    sha384,
    sha512,
    url_decode,
    url_encode,
)
from apitest.scripting.crypto import CryptoKit


@pytest.fixture(scope="module")
def rsa_keys() -> dict[str, bytes | str]:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem_private = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    pem_public = key.public_key().public_bytes(
        serialization.Encoding.PEM,
        serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    der_private = key.private_bytes(
        serialization.Encoding.DER,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    der_public = key.public_key().public_bytes(
        serialization.Encoding.DER,
        serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    encrypted_private = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.BestAvailableEncryption(b"key-password"),
    )
    return {
        "pem_private": pem_private,
        "pem_public": pem_public,
        "der_private": der_private,
        "der_public": der_public,
        "encrypted_private": encrypted_private,
    }


def test_hash_functions() -> None:
    assert md5("abc") == "900150983cd24fb0d6963f7d28e17f72"
    assert sha1(b"abc") == "a9993e364706816aba3e25717850c26c9cd0d89d"
    assert sha256("abc") == "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
    assert sha384("abc") == hashlib.sha384(b"abc").hexdigest()
    assert sha512("abc") == hashlib.sha512(b"abc").hexdigest()
    assert sha256("abc", output="base64") == base64.b64encode(hashlib.sha256(b"abc").digest()).decode()
    assert sha256("abc", output="bytes") == hashlib.sha256(b"abc").digest()
    assert md5("中文", encoding="utf-8") == hashlib.md5("中文".encode()).hexdigest()
    assert hash_digest("SHA-256", "abc") == sha256("abc")
    with pytest.raises(CryptoError, match="Unsupported hash"):
        hash_digest("md4", "abc")


def test_hmac_functions() -> None:
    assert (
        hmac_sha256(message="what do ya want for nothing?", key="Jefe")
        == "5bdcc146bf60754e6a042426089575c75a003f089d2739839dec58b964ec3843"
    )
    assert hmac_sha256(b"data", b"key") == stdlib_hmac.new(b"key", b"data", hashlib.sha256).hexdigest()
    assert hmac_sha1("data", "key") == stdlib_hmac.new(b"key", b"data", hashlib.sha1).hexdigest()
    assert hmac_md5("data", "key") == stdlib_hmac.new(b"key", b"data", hashlib.md5).hexdigest()
    assert hmac_sha512("data", "key") == stdlib_hmac.new(b"key", b"data", hashlib.sha512).hexdigest()
    assert hmac_sha256("中文", "密钥", output="bytes") == stdlib_hmac.new(
        "密钥".encode(), "中文".encode(), hashlib.sha256
    ).digest()
    assert hmac_sha256("data", "key", output="base64") == base64.b64encode(
        stdlib_hmac.new(b"key", b"data", hashlib.sha256).digest()
    ).decode()
    with pytest.raises(CryptoError):
        hmac_sha256("data", "")
    with pytest.raises(CryptoError):
        hmac_sha256("data", "key", output="nope")


def test_encoding_helpers() -> None:
    assert base64_encode("hello") == "aGVsbG8="
    assert base64_decode("aGVsbG8=") == "hello"
    assert base64_decode("aGVsbG8=", as_bytes=True) == b"hello"
    assert base64_encode("hello", urlsafe=True) == "aGVsbG8="
    raw = bytes([251, 255, 254])
    url_token = base64_encode(raw, urlsafe=True)
    assert base64_decode(url_token, urlsafe=True, as_bytes=True) == raw
    assert hex_encode("abc") == "616263"
    assert hex_decode("616263") == "abc"
    assert hex_decode("e4b8ade69687") == "中文"
    assert url_encode("a b&c/中") == "a%20b%26c%2F%E4%B8%AD"
    assert url_decode("a%20b%26c%2F%E4%B8%AD") == "a b&c/中"
    assert url_encode("a b+c", plus=True) == "a+b%2Bc"
    assert url_decode("a+b%2Bc", plus=True) == "a b+c"
    assert url_encode("abc", safe="/") == "abc"
    with pytest.raises(DecodingError):
        base64_decode("!!!not base64!!!")
    with pytest.raises(DecodingError):
        hex_decode("zz")
    with pytest.raises(CryptoError):
        hash_digest("sha256", "x", output="bad")


def test_rsa_sign_verify_all_paddings(rsa_keys: dict[str, bytes | str]) -> None:
    private = rsa_keys["pem_private"]
    public = rsa_keys["pem_public"]
    data = "message to sign 中文"
    for padding in ("PKCS1v15", "PSS"):
        for algorithm in ("SHA256", "SHA384", "SHA512"):
            signature = rsa_sign(data, private, algorithm=algorithm, padding=padding)
            assert isinstance(signature, str)
            assert rsa_verify(data, signature, public, algorithm=algorithm, padding=padding) is True
            assert rsa_verify(data + "x", signature, public, algorithm=algorithm, padding=padding) is False
            assert rsa_verify(data, signature[:-4] + "AAAA", public, algorithm=algorithm, padding=padding) is False
    signature = rsa_sign(data, private, output="hex")
    assert rsa_verify(data, signature, public, signature_format="hex") is True
    signature_bytes = rsa_sign(data, private, output="bytes")
    assert isinstance(signature_bytes, bytes)
    assert rsa_verify(data, signature_bytes, public) is True
    # DER keys and encrypted PEM keys
    assert rsa_verify(data, rsa_sign(data, rsa_keys["der_private"]), rsa_keys["der_public"]) is True
    encrypted_sig = rsa_sign(data, rsa_keys["encrypted_private"], password="key-password")
    assert rsa_verify(data, encrypted_sig, public) is True
    with pytest.raises(KeyLoadError):
        rsa_sign(data, rsa_keys["encrypted_private"], password="wrong")
    with pytest.raises(CryptoError):
        rsa_sign(data, private, padding="OAEP")
    with pytest.raises(CryptoError):
        rsa_sign(data, private, algorithm="MD5")


def test_rsa_encrypt_decrypt(rsa_keys: dict[str, bytes | str]) -> None:
    private = rsa_keys["pem_private"]
    public = rsa_keys["pem_public"]
    plaintext = "secret payload 中文"
    for padding in ("OAEP", "PKCS1v15"):
        ciphertext = rsa_encrypt(plaintext, public, padding=padding)
        assert isinstance(ciphertext, str) and ciphertext != plaintext
        decrypted = rsa_decrypt(ciphertext, private, padding=padding, output="text")
        assert decrypted == plaintext
    labeled = rsa_encrypt("x", public, algorithm="SHA512", label="ctx")
    assert rsa_decrypt(labeled, private, algorithm="SHA512", label="ctx") == b"x"
    with pytest.raises(CryptoError):
        rsa_decrypt(labeled, private, algorithm="SHA512", label="other")
    with pytest.raises(CryptoError):
        rsa_decrypt("not-valid-ciphertext", private)
    hexed = rsa_encrypt("hexed", public, output="hex")
    assert rsa_decrypt(hexed, private, input_format="hex", output="text") == "hexed"
    with pytest.raises(CryptoError, match="RSA encryption failed"):
        rsa_encrypt("x" * 500, public)
    with pytest.raises(CryptoError):
        rsa_encrypt("x", public, label="not-allowed", padding="PKCS1v15")
    with pytest.raises(CryptoError):
        rsa_decrypt(labeled, private, label="ctx", padding="PKCS1v15")


def test_key_loading_errors_and_public_from_private(rsa_keys: dict[str, bytes | str]) -> None:
    assert load_private_key(rsa_keys["pem_private"]) is not None
    assert load_private_key(rsa_keys["encrypted_private"], password="key-password") is not None
    assert load_public_key(rsa_keys["pem_private"]) is not None
    with pytest.raises(KeyLoadError):
        load_private_key("not a key")
    with pytest.raises(KeyLoadError):
        load_public_key("not a key")
    with pytest.raises(KeyLoadError):
        load_private_key(rsa_keys["pem_private"], key_format="BOGUS")
    with pytest.raises(CryptoError):
        load_private_key(rsa_keys["pem_private"], password=123)  # type: ignore[arg-type]


def test_aes_gcm_cbc_ecb_and_warnings() -> None:
    key = "0123456789abcdef0123456789abcdef"
    data = "confidential payload 中文"
    # GCM
    token = aes_encrypt(data, key)
    assert token != data and isinstance(token, str)
    assert aes_decrypt(token, key, output="text") == data
    assert aes_decrypt(token, key) == data.encode()
    assert aes_encrypt(data, key) != token  # fresh nonce
    aad_token = aes_encrypt(data, key, associated_data="aad")
    assert aes_decrypt(aad_token, key, associated_data="aad", output="text") == data
    with pytest.raises(CryptoError):
        aes_decrypt(aad_token, key, associated_data="wrong")
    tampered = base64.b64decode(token)
    tampered = tampered[:-1] + bytes([tampered[-1] ^ 1])
    with pytest.raises(CryptoError, match="authentication tag"):
        aes_decrypt(base64.b64encode(tampered).decode(), key)
    # CBC
    cbc = aes_encrypt(data, key, mode="CBC")
    assert aes_decrypt(cbc, key, mode="CBC", output="text") == data
    cbc_hex = aes_encrypt(data, key, mode="CBC", output="hex")
    assert aes_decrypt(cbc_hex, key, mode="CBC", input_format="hex", output="text") == data
    no_pad = b"1234567890abcdef"
    cbc_none = aes_encrypt(no_pad, key, mode="CBC", padding="none")
    assert aes_decrypt(cbc_none, key, mode="CBC", padding="none") == no_pad
    with pytest.raises(CryptoError, match="multiple of 16"):
        aes_encrypt("short", key, mode="CBC", padding="none")
    # ECB emits a security warning
    with pytest.warns(SecurityWarning, match="AES-ECB is insecure"):
        ecb = aes_encrypt(data, key, mode="ECB")
    with pytest.warns(SecurityWarning):
        assert aes_decrypt(ecb, key, mode="ECB", output="text") == data
    # Key formats
    b64_key = base64_encode(key, encoding="ascii")
    assert aes_decrypt(aes_encrypt("x", b64_key, key_format="base64"), b64_key, key_format="base64", output="text") == "x"
    hex_key = hex_encode(key, encoding="ascii")
    assert aes_decrypt(aes_encrypt("x", hex_key, key_format="hex"), hex_key, key_format="hex", output="text") == "x"
    with pytest.raises(CryptoError, match="16, 24 or 32 bytes"):
        aes_encrypt("x", "too-short-key")
    with pytest.raises(CryptoError):
        aes_encrypt("x", key, mode="XYZ")
    with pytest.raises(CryptoError):
        aes_encrypt("x", key, mode="CBC", associated_data="no")
    with pytest.raises(CryptoError):
        aes_decrypt("!!!", key)
    with pytest.raises(CryptoError):
        aes_decrypt(aes_encrypt("x", key), "ffffffffffffffffffffffffffffffff", output="nope")


def test_crypto_kit_facade(rsa_keys: dict[str, bytes | str]) -> None:
    kit = CryptoKit()
    assert kit.sha256("abc") == sha256("abc")
    assert kit.hmac_sha256(message="m", key="k") == hmac_sha256("m", "k")
    signature = kit.rsa_sign("data", rsa_keys["pem_private"])
    assert kit.rsa_verify("data", signature, rsa_keys["pem_public"]) is True
    encrypted = kit.rsa_encrypt("data", rsa_keys["pem_public"])
    assert kit.rsa_decrypt(encrypted, rsa_keys["pem_private"], output="text") == "data"
    token = kit.aes_encrypt("data", "0123456789abcdef")
    assert kit.aes_decrypt(token, "0123456789abcdef", output="text") == "data"
    assert kit.base64_encode("data") == "ZGF0YQ=="
    assert kit.base64_decode("ZGF0YQ==") == "data"
    assert kit.base64url_encode("data") == "ZGF0YQ=="
    assert kit.hex_encode("data") == "64617461"
    assert kit.url_encode("a b") == "a%20b"
    assert kit.url_decode("a%20b") == "a b"
