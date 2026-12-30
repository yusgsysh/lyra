# Cryptography

`apitest.crypto` is a small wrapper around [`cryptography`](https://cryptography.io/). Scripts use
it through `ctx.crypto` (a stateless `CryptoKit`) or import the functions directly.

```python
from apitest.crypto import sha256, hmac_sha256, rsa_sign, rsa_verify, aes_encrypt, aes_decrypt

ctx.crypto.sha256("abc")
ctx.crypto.hmac_sha256(message=payload, key=secret)
```

Text inputs are `str` (UTF-8 unless `encoding=` or a similar argument says otherwise) or bytes.
Bad inputs raise subclasses of `CryptoError`: `DecodingError` or `KeyLoadError`.

| Module | Contents |
|---|---|
| `hash` | `md5`, `sha1`, `sha256`, `sha384`, `sha512`, `hash_digest` |
| `hmac` | `hmac_md5`, `hmac_sha1`, `hmac_sha256`, `hmac_sha384`, `hmac_sha512`, `hmac_digest` |
| `keys` | `load_private_key`, `load_public_key` |
| `rsa` | `rsa_sign`, `rsa_verify`, `rsa_encrypt`, `rsa_decrypt` |
| `aes` | `aes_encrypt`, `aes_decrypt`, `SecurityWarning` |
| `encoding` | Base64, Base64URL, hex and URL helpers, `encode_bytes`, `decode_encoded` |

## Hashing and HMAC

```python
sha256(data, *, encoding="utf-8", output="hex")
hash_digest(algorithm, data, *, encoding="utf-8", output="hex")

hmac_sha256(message, key, *, encoding="utf-8", key_encoding=None, output="hex")
hmac_digest(algorithm, message, key, *, encoding="utf-8", key_encoding=None, output="hex")
```

- Hashes: `md5`, `sha1`, `sha256`, `sha384`, `sha512`. Algorithm names accept `SHA-256` or
  `sha256`.
- `output`: `hex` (lowercase string, default), `base64`, or `bytes`.
- For HMAC, `key_encoding` defaults to `encoding`; empty keys are rejected.
- Example: `ctx.crypto.sha256("abc")` returns
  `ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad`.

## Encoding

```python
base64_encode(data, *, encoding="utf-8", urlsafe=False) -> str
base64_decode(data, *, encoding="utf-8", urlsafe=False, as_bytes=False) -> str | bytes
hex_encode(data, *, encoding="utf-8") -> str
hex_decode(data, *, encoding="utf-8", as_bytes=False) -> str | bytes
url_encode(data, *, encoding="utf-8", safe="", plus=False) -> str
url_decode(data, *, encoding="utf-8", plus=False) -> str
```

`CryptoKit` also has `base64url_encode` and `base64url_decode`. Decoders return UTF-8 text unless
`as_bytes=True`. Base64 decoding accepts missing padding and raises `DecodingError` on invalid
input; URL-safe decoding adds padding as needed. `url_encode` behaves like `quote` (spaces become
`%20`); `plus=True` uses `quote_plus` (spaces become `+`) and `url_decode` follows the same flag.

## RSA

### Keys

```python
load_private_key(key, *, password=None, key_format="auto")
load_public_key(key, *, key_format="auto", password=None)
```

- `key_format`: `auto` (PEM if `-----BEGIN` appears, otherwise DER), `PEM` or `DER`.
- `password` can be a `str` or bytes.
- `load_public_key` also accepts a certificate containing an RSA key or an RSA private key (the
  public half is derived).
- Wrong password, non-RSA keys and bad encodings raise `KeyLoadError` without echoing key material.

### Sign and verify

```python
rsa_sign(data, private_key, *, algorithm="SHA256", padding="PKCS1v15", output="base64",
         password=None, key_format="auto", pss_salt_length=None, encoding="utf-8")

rsa_verify(data, signature, public_key, *, algorithm="SHA256", padding="PKCS1v15",
           signature_format=None, key_format="auto", password=None,
           pss_salt_length=None, encoding="utf-8") -> bool
```

- `algorithm`: `SHA1`, `SHA224`, `SHA256` (default), `SHA384`, `SHA512`.
- `padding`: `PKCS1v15` (default) or `PSS`. PSS salt length defaults to the digest length; pass an
  integer for a fixed length or `-1` for the maximum. Signer and verifier must agree.
- `output`: `base64` (default), `hex`, `bytes`.
- `rsa_verify` treats string signatures as Base64 and bytes as raw. Use
  `signature_format="base64"|"hex"|"raw"` to override. Valid signature returns `True`; bad data or
  signature returns `False`. Malformed keys or encodings raise `KeyLoadError` / `DecodingError`.

```python
sig = ctx.crypto.rsa_sign(data, private_pem, algorithm="SHA256")
assert ctx.crypto.rsa_verify(data, sig, public_pem, algorithm="SHA256") is True
```

### Encrypt and decrypt

```python
rsa_encrypt(data, public_key, *, padding="OAEP", algorithm="SHA256", label=None,
            output="base64", key_format="auto", password=None, encoding="utf-8")

rsa_decrypt(data, private_key, *, padding="OAEP", algorithm="SHA256", label=None,
            input_format=None, output="bytes", text_encoding="utf-8",
            password=None, key_format="auto")
```

- `padding`: `OAEP` (default) or `PKCS1v15`. PSS isn't valid here.
- OAEP uses MGF1 with the selected hash. `label` is optional authenticated context and must match
  on decryption; it isn't accepted with PKCS#1 v1.5.
- Encrypt output defaults to Base64; `hex` and `bytes` are available.
- Decrypt reads strings as Base64 and bytes as raw ciphertext unless `input_format` is set. Output
  defaults to bytes; `output="text"` decodes with `text_encoding`.
- Failures raise `CryptoError` with a generic reason, never partial plaintext.

Signing and encryption are separate operations: a signature proves possession of a private key, and
encryption hides data for the private-key holder. Use the matching API.

## AES

```python
aes_encrypt(data, key, *, mode="GCM", output="base64", key_format="raw",
            key_encoding="utf-8", encoding="utf-8", padding="PKCS7",
            associated_data=None)

aes_decrypt(data, key, *, mode="GCM", input_format=None, output="bytes",
            text_encoding="utf-8", key_format="raw", key_encoding="utf-8",
            padding="PKCS7", associated_data=None)
```

- `mode`: `GCM` (default), `CBC`, `ECB`.
- Keys are 16, 24 or 32 bytes. `key_format` is `raw` (text encoded with `key_encoding`), `base64`,
  `base64url` or `hex`. Invalid lengths raise `CryptoError`.
- Encrypt `output`: `base64` (default), `hex`, `bytes`.
- Decrypt `input_format`: defaults to Base64 for strings and raw for bytes; can be `base64`, `hex`
  or `raw`. Decrypt output is bytes by default, or text with `output="text"` and `text_encoding`.
- `padding`: `PKCS7` (default; `PKCS5` is an alias) or `none` for CBC/ECB. With `none`, plaintext
  length must be a multiple of 16. GCM is AEAD and ignores padding.

The encrypted blob layout before Base64/hex encoding:

| Mode | Layout |
|---|---|
| GCM | `nonce (12 random bytes) || ciphertext || tag (16 bytes)` |
| CBC | `iv (16 random bytes) || ciphertext` |
| ECB | `ciphertext` |

GCM authenticates `associated_data` (optional str/bytes) and rejects modified ciphertext, wrong
keys or mismatched AAD with an authentication error. AAD with CBC/ECB is rejected. CBC and ECB
give no authenticity check; wrong keys usually show up as padding or length errors. Prefer GCM.

ECB leaks plaintext patterns. Both ECB encryption and decryption emit
`apitest.crypto.aes.SecurityWarning` (a `UserWarning`) recommending GCM. Tests can promote it to
an error with `-W error`.

```python
token = ctx.crypto.aes_encrypt(data, key, mode="GCM", associated_data="tenant:42")
plain = ctx.crypto.aes_decrypt(token, key, mode="GCM", associated_data="tenant:42", output="text")
```

## Key handling

Load keys and secrets at runtime from files or environment variables (`ctx.env.get_secret`); don't
hard-code private keys or passphrases in YAML or scripts. The crypto helpers keep no state besides
generating random nonces and IVs from the OS random source.
