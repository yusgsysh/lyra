# Cryptography toolkit

Cryptography is implemented as a standalone package, `apitest.crypto`, built on
[`cryptography`](https://cryptography.io/). It is exposed to scripts as `ctx.crypto` (a stateless
`CryptoKit` facade) and can also be imported directly. Common operations are provided so business
scripts do not re-implement them; signing and encryption are deliberately separate APIs.

```python
from apitest.crypto import sha256, hmac_sha256, rsa_sign, rsa_verify, aes_encrypt, aes_decrypt
from apitest.scripting.crypto import CryptoKit

ctx.crypto.sha256("abc")
ctx.crypto.hmac_sha256(message=payload, key=secret)
```

All text inputs accept `str` (encoded UTF-8 by default; most functions accept `encoding=`/`key_encoding=`/`text_encoding=`)
or bytes-like values. Unsupported types, algorithms, formats and invalid keys raise subclasses of
`CryptoError` (`DecodingError`, `KeyLoadError`) with actionable messages.

| Module | Contents |
|---|---|
| `apitest.crypto.hash` | `md5`, `sha1`, `sha256`, `sha384`, `sha512`, `hash_digest` |
| `apitest.crypto.hmac` | `hmac_md5`, `hmac_sha1`, `hmac_sha256`, `hmac_sha384`, `hmac_sha512`, `hmac_digest` |
| `apitest.crypto.keys` | `load_private_key`, `load_public_key` |
| `apitest.crypto.rsa` | `rsa_sign`, `rsa_verify`, `rsa_encrypt`, `rsa_decrypt` |
| `apitest.crypto.aes` | `aes_encrypt`, `aes_decrypt`, `SecurityWarning` |
| `apitest.crypto.encoding` | Base64/Base64URL/Hex/URL helpers, `encode_bytes`, `decode_encoded` |

## Hashing

```python
md5(data, *, encoding="utf-8", output="hex")
sha1(data, *, encoding="utf-8", output="hex")
sha256(data, *, encoding="utf-8", output="hex")
sha384(data, *, encoding="utf-8", output="hex")
sha512(data, *, encoding="utf-8", output="hex")
hash_digest(algorithm, data, *, encoding="utf-8", output="hex")
```

- Algorithms: `md5`, `sha1`, `sha256`, `sha384`, `sha512` (case/`-`/`_` insensitive for
  `hash_digest`, e.g. `"SHA-256"`).
- `output`: `"hex"` (default lowercase string), `"base64"` (standard Base64 string), `"bytes"`.
- `data`: `str` encoded with `encoding`, or bytes.

```python
ctx.crypto.sha256("abc")
# 'ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad'
ctx.crypto.sha256("abc", output="base64")
ctx.crypto.hash("SHA-512", b"...")
```

## HMAC

```python
hmac_sha256(message, key, *, encoding="utf-8", key_encoding=None, output="hex")
hmac_md5(...) / hmac_sha1(...) / hmac_sha384(...) / hmac_sha512(...)
hmac_digest(algorithm, message, key, *, encoding="utf-8", key_encoding=None, output="hex")
```

- `key_encoding` defaults to `encoding`. Empty keys are rejected.
- `output`: `"hex"`, `"base64"`, `"bytes"`.
- HMAC-SHA-256 of `"what do ya want for nothing?"` with key `"Jefe"` gives
  `5bdcc146bf60754e6a042426089575c75a003f089d2739839dec58b964ec3843`.

```python
ctx.crypto.hmac_sha256(message=data, key=secret)                 # hex
ctx.crypto.hmac_sha512(message=data, key=secret, output="base64")
```

## Encoding helpers

```python
base64_encode(data, *, encoding="utf-8", urlsafe=False) -> str
base64_decode(data, *, encoding="utf-8", urlsafe=False, as_bytes=False) -> str | bytes
hex_encode(data, *, encoding="utf-8") -> str
hex_decode(data, *, encoding="utf-8", as_bytes=False) -> str | bytes
url_encode(data, *, encoding="utf-8", safe="", plus=False) -> str
url_decode(data, *, encoding="utf-8", plus=False) -> str
```

`CryptoKit` names the URL-safe variants explicitly:
`base64url_encode(data)`, `base64url_decode(data, *, encoding="utf-8", as_bytes=False)`.

- `base64_decode` accepts missing padding; standard decoding uses strict validation and raises
  `DecodingError` on invalid input. URL-safe decoding adds padding as needed.
- `hex_decode` raises `DecodingError` for non-hex input. Both decoders return UTF-8 text by default;
  pass `as_bytes=True` for raw bytes.
- `url_encode` uses `urllib.parse.quote` (spaces → `%20`); `plus=True` uses `quote_plus` (spaces →
  `+`). `url_decode` mirrors this via `plus`.
- Hex output is lowercase.

## RSA

### Key loading

```python
load_private_key(key, *, password=None, key_format="auto") -> RSAPrivateKey
load_public_key(key, *, key_format="auto", password=None) -> RSAPublicKey
```

- `key`: PEM or DER as `str`/bytes. `key_format`: `"auto"` (PEM if `-----BEGIN` is present, else
  DER), `"PEM"` or `"DER"`.
- `password`: optional passphrase (`str` or bytes) for encrypted private keys.
- `load_public_key` accepts a public key, a certificate containing an RSA public key, or an RSA
  private key (its public half is derived).
- Non-RSA keys, bad formats and wrong passwords raise `KeyLoadError` without echoing key material.

### Signing and verification (PKCS#1 v1.5 / PSS)

```python
rsa_sign(data, private_key, *, algorithm="SHA256", padding="PKCS1v15", output="base64",
         password=None, key_format="auto", pss_salt_length=None, encoding="utf-8") -> str | bytes

rsa_verify(data, signature, public_key, *, algorithm="SHA256", padding="PKCS1v15",
           signature_format=None, key_format="auto", password=None,
           pss_salt_length=None, encoding="utf-8") -> bool
```

- `algorithm`: `SHA1`, `SHA224`, `SHA256` (default), `SHA384`, `SHA512` (case/`-`/`_` insensitive).
- `padding`: `"PKCS1v15"` (default) or `"PSS"`. Passing `"OAEP"` to signing raises `CryptoError`.
- `output`: `"base64"` (default string), `"hex"`, or `"bytes"`.
- PSS salt length: by default `PSS.DIGEST_LENGTH` (equal to the hash length). Pass an integer for a
  fixed length, or `-1` for maximum salt length. Signer and verifier must agree.
- `rsa_verify`: `signature` strings are Base64-decoded by default and bytes are treated as raw
  signature bytes. Use `signature_format="base64"|"hex"|"raw"` to override (also applies to bytes
  input). Returns `True` for a valid signature and `False` for an invalid signature or wrong data;
  malformed keys/encodings raise `KeyLoadError`/`DecodingError`.

```python
signature = ctx.crypto.rsa_sign(data, private_pem, algorithm="SHA256")
assert ctx.crypto.rsa_verify(data, signature, public_pem, algorithm="SHA256") is True

pss_sig = ctx.crypto.rsa_sign(data, private_pem, padding="PSS", algorithm="SHA512",
                              pss_salt_length=-1, output="base64")
ctx.crypto.rsa_verify(data, pss_sig, public_pem, padding="PSS", algorithm="SHA512",
                      pss_salt_length=-1)
```

### Encryption and decryption (OAEP / PKCS#1 v1.5)

```python
rsa_encrypt(data, public_key, *, padding="OAEP", algorithm="SHA256", label=None,
            output="base64", key_format="auto", password=None, encoding="utf-8") -> str | bytes

rsa_decrypt(data, private_key, *, padding="OAEP", algorithm="SHA256", label=None,
            input_format=None, output="bytes", text_encoding="utf-8",
            password=None, key_format="auto") -> bytes | str
```

- `padding`: `"OAEP"` (default) or `"PKCS1v15"`. PSS is rejected for encryption.
- OAEP uses MGF1 with the same hash as `algorithm`; `label` (str/bytes) is optional authenticated
  context and must match on decryption. `label` with PKCS#1 v1.5 is rejected.
- `rsa_encrypt` returns Base64 text by default; `output="hex"`/`"bytes"` are available.
- `rsa_decrypt` treats `str` input as Base64 by default and bytes as raw ciphertext. Use
  `input_format="base64"|"hex"|"raw"` to force a representation. Output is `bytes` by default;
  `output="text"` decodes using `text_encoding`.
- Decryption or encryption failures (wrong key, wrong label/padding, oversized plaintext) raise
  `CryptoError` with a generic reason - never partial plaintext.

```python
ciphertext = ctx.crypto.rsa_encrypt("secret", public_pem, padding="OAEP", algorithm="SHA256")
plaintext = ctx.crypto.rsa_decrypt(ciphertext, private_pem, padding="OAEP", algorithm="SHA256",
                                   output="text")
```

**Signing is not encryption.** Signing proves possession of the private key over a message digest
and is verified with the public key; encryption hides data for the private-key holder. Use the
corresponding API for each purpose.

## AES

```python
aes_encrypt(data, key, *, mode="GCM", output="base64", key_format="raw",
            key_encoding="utf-8", encoding="utf-8", padding="PKCS7",
            associated_data=None) -> str | bytes

aes_decrypt(data, key, *, mode="GCM", input_format=None, output="bytes",
            text_encoding="utf-8", key_format="raw", key_encoding="utf-8",
            padding="PKCS7", associated_data=None) -> bytes | str
```

- `mode`: `GCM` (default), `CBC`, `ECB` (case/`-`/`_` insensitive).
- `key`: 16, 24 or 32 bytes (AES-128/192/256). With `key_format="raw"`, a `str` key is encoded using
  `key_encoding`; other formats are `"base64"`, `"base64url"` or `"hex"` (decoded to raw key bytes).
  Invalid key lengths raise `CryptoError`.
- `output` (encrypt): `"base64"` (default), `"hex"`, `"bytes"`.
- `input_format` (decrypt): `"base64"` (default for `str` input), `"hex"`, `"raw"`; bytes input is
  raw by default.
- `output="bytes"` (default decrypt) or `output="text"` (decoded with `text_encoding`).
- `padding`: `"PKCS7"` (default; `"PKCS5"` is accepted as an alias) or `"none"` for block modes
  (CBC/ECB). With `"none"`, plaintext length must be a multiple of 16 bytes; PKCS7 padding is
  applied/removed automatically otherwise. GCM is an AEAD mode and does not use padding.

### Combined ciphertext formats

| Mode | Encoding of the raw output before Base64/hex | Notes |
|---|---|---|
| GCM | `nonce (12 random bytes) || ciphertext || tag (16 bytes)` | Fresh random nonce per encryption; `associated_data` (str/bytes, optional) is authenticated but not encrypted |
| CBC | `iv (16 random bytes) || ciphertext` | Fresh random IV per encryption |
| ECB | `ciphertext` | No IV; deterministic and insecure |

- For GCM, decryption authenticates the ciphertext and AAD before returning plaintext; a wrong key,
  modified ciphertext/AAD raises `CryptoError` mentioning the authentication tag. `associated_data`
  with CBC/ECB is rejected.
- `aes_decrypt` with PKCS7 rejects bad padding or invalid ciphertext lengths with a generic
  `CryptoError`; for ECB/CBC wrong keys usually surface as padding/length errors, but CBC/ECB provide
  no authenticity - use GCM unless interoperability requires a legacy mode.

### ECB security warning

AES-ECB leaks patterns and is not semantically secure. Encrypting or decrypting in ECB mode emits
`apitest.crypto.aes.SecurityWarning` (a `UserWarning` subclass) with a message explicitly
recommending AES-GCM. In scripts this warning is emitted through Python's warning system; pytest
shows it and `-W error` can turn it into an error. It is never silently accepted.

```python
token = ctx.crypto.aes_encrypt(data, key, mode="GCM", associated_data="tenant:42")
plain = ctx.crypto.aes_decrypt(token, key, mode="GCM", associated_data="tenant:42", output="text")

token = ctx.crypto.aes_encrypt("text", "0123456789abcdef0123456789abcdef", mode="CBC")
raw = ctx.crypto.aes_decrypt(token, "0123456789abcdef0123456789abcdef", mode="CBC")  # bytes
```

## Key handling guidance

- Prefer loading keys from files/secret stores at request time; never hard-code private keys or
  passphrases in YAML/Python. Use environment variables/`ctx.env.get_secret` for key material.
- The framework does not persist keys or crypto state. `CryptoKit` is stateless aside from random
  nonce/IV generation from the OS CSPRNG.
- SM2/SM3/SM4 are intentionally not part of v0.1. The `crypto/` package is structured so extension
  modules can be added and surfaced through `CryptoKit` without touching the engine.
