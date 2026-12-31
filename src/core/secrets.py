"""Encrypted secret storage and per-run secret resolution.

``secrets.enc`` is a JSON envelope containing a Fernet token (AES-128-CBC +
HMAC-SHA256, from ``cryptography``) whose key is derived from a passphrase with
PBKDF2-HMAC-SHA256.  The passphrase is never stored in the project.
"""

from __future__ import annotations

import base64
import getpass
import json
import os
import stat
import sys
import threading
import warnings
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC
from lyra.config import SecretRef
from lyra.core.exceptions import (
    SecretNotFoundError,
    SecretsDecryptError,
    SecretsError,
    SecretsFileError,
)
from lyra.core.variables import VariableManager
from lyra.crypto.aes import SecurityWarning
from lyra.utils.paths import write_text_atomic
from lyra.utils.redaction import Redactor
from lyra.variables.manager import Scope

PASSPHRASE_ENV = "LYRA_SECRETS_PASSPHRASE"
PASSPHRASE_FILE_ENV = "LYRA_SECRETS_PASSPHRASE_FILE"
DEFAULT_SECRETS_FILE = "secrets.enc"
PBKDF2_ITERATIONS = 600_000
_ENVELOPE_VERSION = 1


def _b64encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii")


def _b64decode(text: str) -> bytes:
    try:
        return base64.urlsafe_b64decode(text.encode("ascii"))
    except Exception as exc:
        raise SecretsFileError("Malformed base64 in secrets file") from exc


def resolve_passphrase(
    explicit: str | None = None,
    *,
    prompt: bool = False,
    confirm: bool = False,
) -> str:
    """Resolve the secrets passphrase from argument, environment, or prompt."""

    if explicit:
        return explicit
    env_value = os.environ.get(PASSPHRASE_ENV)
    if env_value:
        return env_value
    file_name = os.environ.get(PASSPHRASE_FILE_ENV)
    if file_name:
        try:
            text = Path(file_name).read_text(encoding="utf-8").strip()
        except OSError as exc:
            raise SecretsError(f"Cannot read passphrase file {file_name!r}: {exc}") from exc
        if text:
            return text
    if prompt and sys.stdin.isatty():
        first = getpass.getpass("Secrets passphrase: ")
        if not first:
            raise SecretsError("Passphrase must not be empty")
        if confirm:
            second = getpass.getpass("Confirm passphrase: ")
            if first != second:
                raise SecretsError("Passphrases do not match")
        return first
    raise SecretsError(
        f"No secrets passphrase provided. Set {PASSPHRASE_ENV} "
        f"(or {PASSPHRASE_FILE_ENV}) and try again."
    )


def _derive_key(passphrase: str, salt: bytes, iterations: int) -> bytes:
    kdf = PBKDF2HMAC(
        algorithm=hashes.SHA256(),
        length=32,
        salt=salt,
        iterations=iterations,
    )
    return base64.urlsafe_b64encode(kdf.derive(passphrase.encode("utf-8")))


def _validate_iterations(iterations: Any) -> int:
    if not isinstance(iterations, int) or isinstance(iterations, bool):
        raise SecretsFileError("Invalid KDF iteration count in secrets file")
    if iterations < 100_000 or iterations > 5_000_000:
        raise SecretsFileError("Unsupported KDF iteration count in secrets file")
    return iterations


def _warn_if_world_readable(path: Path) -> None:
    """Warn when the secrets file is readable by group/other (weakened backup, bad sync)."""

    try:
        mode = stat.S_IMODE(path.stat().st_mode)
    except OSError:  # pragma: no cover - stat just succeeded moments ago
        return
    if mode & 0o044:
        warnings.warn(
            f"Secrets file {path} is readable by group/other (mode {oct(mode)}). "
            "Restore 0600 permissions: chmod 600 " + str(path),
            SecurityWarning,
            stacklevel=3,
        )


class SecretsStore:
    """Load, modify and persist an encrypted secrets file."""

    def __init__(
        self,
        path: Path,
        passphrase: str,
        values: dict[str, str],
        *,
        salt: bytes,
        iterations: int,
    ) -> None:
        self.path = path
        self._passphrase = passphrase
        self._values = dict(values)
        self._salt = salt
        self._iterations = iterations
        self._lock = threading.RLock()

    # -- construction -----------------------------------------------------

    @classmethod
    def create(
        cls,
        path: Path,
        passphrase: str,
        *,
        iterations: int = PBKDF2_ITERATIONS,
        overwrite: bool = False,
    ) -> SecretsStore:
        path = Path(path)
        if path.exists() and not overwrite:
            raise SecretsFileError(
                f"Secrets file already exists: {path}. Use 'lyra secrets set' to modify it."
            )
        if not passphrase:
            raise SecretsError("Passphrase must not be empty")
        salt = os.urandom(16)
        store = cls(path, passphrase, {}, salt=salt, iterations=iterations)
        store.save()
        return store

    @classmethod
    def load(cls, path: Path, passphrase: str) -> SecretsStore:
        path = Path(path)
        if not path.is_file():
            raise SecretsFileError(
                f"Secrets file not found: {path}. Run 'lyra secrets init' first."
            )
        _warn_if_world_readable(path)
        try:
            envelope = json.loads(path.read_text(encoding="utf-8"))
        except OSError as exc:
            raise SecretsFileError(f"Cannot read secrets file {path}: {exc}") from exc
        except json.JSONDecodeError as exc:
            raise SecretsFileError(f"Secrets file {path} is not valid JSON: {exc}") from exc
        if not isinstance(envelope, dict):
            raise SecretsFileError(f"Secrets file {path} has an invalid structure")
        if envelope.get("version") != _ENVELOPE_VERSION:
            raise SecretsFileError(
                f"Unsupported secrets file version: {envelope.get('version')!r}"
            )
        if envelope.get("kdf") != "pbkdf2-sha256" or envelope.get("cipher") != "fernet":
            raise SecretsFileError("Unsupported KDF or cipher in secrets file")
        salt = _b64decode(str(envelope.get("salt", "")))
        iterations = _validate_iterations(envelope.get("iterations"))
        token = envelope.get("data")
        if not isinstance(token, str) or not token:
            raise SecretsFileError("Secrets file is missing encrypted data")
        key = _derive_key(passphrase, salt, iterations)
        try:
            plaintext = Fernet(key).decrypt(token.encode("ascii"))
        except (InvalidToken, ValueError) as exc:
            raise SecretsDecryptError(
                f"Failed to decrypt secrets file {path}: invalid passphrase or corrupted file"
            ) from exc
        try:
            decoded = json.loads(plaintext.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise SecretsFileError(f"Decrypted secrets payload is invalid: {exc}") from exc
        if not isinstance(decoded, dict) or not all(
            isinstance(k, str) and isinstance(v, str) for k, v in decoded.items()
        ):
            raise SecretsFileError("Decrypted secrets payload must map names to strings")
        return cls(path, passphrase, decoded, salt=salt, iterations=iterations)

    @classmethod
    def open(
        cls,
        path: Path,
        passphrase: str | None = None,
        *,
        prompt: bool = False,
        confirm: bool = False,
    ) -> SecretsStore:
        resolved = resolve_passphrase(passphrase, prompt=prompt, confirm=confirm)
        return cls.load(path, resolved)

    # -- operations -------------------------------------------------------

    def set(self, name: str, value: str) -> None:
        if not name or not isinstance(name, str):
            raise SecretsError("Secret name must be a non-empty string")
        if not isinstance(value, str):
            raise SecretsError("Secret value must be a string")
        with self._lock:
            self._values[name] = value

    def get(self, name: str) -> str:
        with self._lock:
            if name not in self._values:
                raise SecretNotFoundError(f"Secret {name!r} was not found in {self.path}")
            return self._values[name]

    def delete(self, name: str) -> bool:
        with self._lock:
            return self._values.pop(name, None) is not None

    def names(self) -> list[str]:
        with self._lock:
            return sorted(self._values)

    def __contains__(self, name: str) -> bool:
        with self._lock:
            return name in self._values

    def save(self) -> None:
        with self._lock:
            key = _derive_key(self._passphrase, self._salt, self._iterations)
            token = Fernet(key).encrypt(
                json.dumps(self._values, ensure_ascii=False, sort_keys=True).encode("utf-8")
            )
            envelope = {
                "version": _ENVELOPE_VERSION,
                "kdf": "pbkdf2-sha256",
                "iterations": self._iterations,
                "salt": _b64encode(self._salt),
                "cipher": "fernet",
                "data": token.decode("ascii"),
            }
            write_text_atomic(
                self.path,
                json.dumps(envelope, indent=2, sort_keys=True) + "\n",
                mode=0o600,
            )


class SecretManager:
    """Immutable, per-run view of usable secrets.

    Resolution order for a declared alias: CLI ``--secret`` override, then the
    declaration source (OS environment / ``.env`` / encrypted file).  Undeclared
    CLI secrets are also usable through ``get_secret`` and interpolation.
    """

    def __init__(
        self,
        *,
        root: Path,
        declarations: Mapping[str, SecretRef],
        cli_secrets: Mapping[str, str],
        dotenv: Mapping[str, str],
        process_env: Mapping[str, str] | None,
        secrets_file: Path,
        redactor: Redactor,
        passphrase: str | None = None,
    ) -> None:
        self.root = root
        self.declarations = dict(declarations)
        self._cli_secrets = dict(cli_secrets)
        self._dotenv = dict(dotenv)
        self._process_env = dict(os.environ if process_env is None else process_env)
        self._secrets_file = secrets_file
        self._redactor = redactor
        self._passphrase = passphrase
        self._store: SecretsStore | None = None
        self._values: dict[str, str] = {}
        self._lock = threading.RLock()
        for value in self._cli_secrets.values():
            self._redactor.add_sensitive(value)
        self._resolve_declared()

    @classmethod
    def load(
        cls,
        *,
        root: Path,
        declarations: Mapping[str, SecretRef] | None = None,
        cli_secrets: Mapping[str, str] | None = None,
        dotenv: Mapping[str, str] | None = None,
        process_env: Mapping[str, str] | None = None,
        secrets_file: Path | None = None,
        redactor: Redactor | None = None,
        passphrase: str | None = None,
    ) -> SecretManager:
        return cls(
            root=root,
            declarations=declarations or {},
            cli_secrets=cli_secrets or {},
            dotenv=dotenv or {},
            process_env=process_env,
            secrets_file=secrets_file or (root / DEFAULT_SECRETS_FILE),
            redactor=redactor or Redactor(),
            passphrase=passphrase,
        )

    def _get_store(self) -> SecretsStore:
        with self._lock:
            if self._store is not None:
                return self._store
            if self._passphrase is None:
                self._passphrase = resolve_passphrase(prompt=False)
            self._store = SecretsStore.load(self._secrets_file, self._passphrase)
            return self._store

    def _resolve_declared(self) -> None:
        for alias, ref in self.declarations.items():
            if alias in self._cli_secrets:
                value = self._cli_secrets[alias]
            elif ref.source == "environment":
                env_key = ref.key or alias
                if env_key in self._process_env:
                    value = self._process_env[env_key]
                elif env_key in self._dotenv:
                    value = self._dotenv[env_key]
                else:
                    raise SecretsError(
                        f"Secret {alias!r} requires environment variable {env_key!r}, "
                        "which is not set"
                    )
            else:
                store = self._get_store()
                value = store.get(ref.key or alias)
            self._values[alias] = value
            self._redactor.add_sensitive(value)
        for name, value in self._cli_secrets.items():
            if name not in self._values:
                self._values[name] = value
                self._redactor.add_sensitive(value)

    def get_secret(self, name: str) -> str:
        """Return a secret value; raises SecretNotFoundError if unknown."""

        with self._lock:
            if name in self._values:
                return self._values[name]
        if name in self._cli_secrets:
            return self._cli_secrets[name]
        if name in self.declarations:
            # Resolution errors for declared secrets surface during load().
            raise SecretNotFoundError(f"Secret {name!r} could not be resolved")
        # Undeclared fallback: look the name up directly in secrets.enc.
        if self._secrets_file.exists():
            store = self._get_store()
            value = store.get(name)
            self._redactor.add_sensitive(value)
            return value
        raise SecretNotFoundError(
            f"Secret {name!r} is not declared in the environment and no encrypted "
            f"secrets file exists at {self._secrets_file}"
        )

    def values_for_environment(self) -> dict[str, str]:
        """Aliases and CLI secrets exposed as sensitive environment variables."""

        with self._lock:
            return dict(self._values)

    def has_secret(self, name: str) -> bool:
        with self._lock:
            return name in self._values or name in self._cli_secrets

    @property
    def names(self) -> list[str]:
        with self._lock:
            return sorted(self._values)


class EnvironmentAccessor:
    """``ctx.env``: read environment-scope variables and resolved secrets."""

    def __init__(self, manager: VariableManager, secrets: SecretManager) -> None:
        self._manager = manager
        self._secrets = secrets

    def get(self, name: str, default: Any = None) -> Any:
        if name not in self._manager.entries(Scope.ENVIRONMENT):
            return default
        return self._manager.get(name, scope=Scope.ENVIRONMENT)

    def get_secret(self, name: str) -> str:
        """Return a secret value, masked automatically in all outputs."""

        return self._secrets.get_secret(name)

    def has(self, name: str) -> bool:
        entry = self._manager.find(name)
        return entry is not None and entry.scope is Scope.ENVIRONMENT

    def names(self) -> list[str]:
        values = set(self._manager.entries(Scope.ENVIRONMENT))
        values.update(self._secrets.names)
        return sorted(values)
