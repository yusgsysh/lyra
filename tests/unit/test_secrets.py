from __future__ import annotations

import json
import stat
from pathlib import Path

import pytest

from apitest.config import SecretRef
from apitest.core.exceptions import (
    SecretNotFoundError,
    SecretsDecryptError,
    SecretsError,
    SecretsFileError,
)
from apitest.core.secrets import (
    PBKDF2_ITERATIONS,
    PASSPHRASE_ENV,
    SecretManager,
    SecretsStore,
    resolve_passphrase,
)
from apitest.utils.redaction import Redactor


def _store(path: Path) -> SecretsStore:
    return SecretsStore.create(path, "correct horse", iterations=100_000)


def test_store_roundtrip_and_file_protection(tmp_path: Path) -> None:
    path = tmp_path / "secrets.enc"
    store = _store(path)
    store.set("API_SECRET", "super-secret-value")
    store.set("OTHER", "second")
    store.save()
    raw = path.read_text()
    assert "super-secret-value" not in raw
    assert "API_SECRET" not in raw
    envelope = json.loads(raw)
    assert envelope["kdf"] == "pbkdf2-sha256"
    assert envelope["cipher"] == "fernet"
    assert envelope["iterations"] == 100_000
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    loaded = SecretsStore.load(path, "correct horse")
    assert loaded.names() == ["API_SECRET", "OTHER"]
    assert loaded.get("API_SECRET") == "super-secret-value"
    assert loaded.delete("OTHER") is True
    assert loaded.delete("OTHER") is False
    loaded.save()
    assert SecretsStore.load(path, "correct horse").names() == ["API_SECRET"]


def test_wrong_passphrase_and_tampering_fail_clearly(tmp_path: Path) -> None:
    path = tmp_path / "secrets.enc"
    store = _store(path)
    store.set("A", "b")
    store.save()
    with pytest.raises(SecretsDecryptError, match="invalid passphrase or corrupted"):
        SecretsStore.load(path, "wrong")
    envelope = json.loads(path.read_text())
    envelope["data"] = envelope["data"][:-4] + "AAAA"
    path.write_text(json.dumps(envelope))
    with pytest.raises(SecretsDecryptError):
        SecretsStore.load(path, "correct horse")
    path.write_text("{not json")
    with pytest.raises(SecretsFileError, match="not valid JSON"):
        SecretsStore.load(path, "correct horse")
    envelope = json.loads(json.dumps({"version": 99}))
    path.write_text(json.dumps(envelope))
    with pytest.raises(SecretsFileError, match="version"):
        SecretsStore.load(path, "correct horse")


def test_create_and_missing_file_errors(tmp_path: Path) -> None:
    path = tmp_path / "secrets.enc"
    SecretsStore.create(path, "pw", iterations=100_000)
    with pytest.raises(SecretsFileError, match="already exists"):
        SecretsStore.create(path, "pw", iterations=100_000)
    with pytest.raises(SecretsFileError, match="not found"):
        SecretsStore.load(tmp_path / "missing.enc", "pw")
    with pytest.raises(SecretsError):
        SecretsStore.create(tmp_path / "other.enc", "", iterations=100_000)


def test_passphrase_resolution_from_env_and_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(PASSPHRASE_ENV, raising=False)
    monkeypatch.delenv("APITEST_SECRETS_PASSPHRASE_FILE", raising=False)
    # Non-interactive without env must fail with a helpful message.
    with pytest.raises(SecretsError, match=PASSPHRASE_ENV):
        resolve_passphrase(None, prompt=False)
    monkeypatch.setenv(PASSPHRASE_ENV, "from-env")
    assert resolve_passphrase(None) == "from-env"
    monkeypatch.delenv(PASSPHRASE_ENV)
    pass_file = tmp_path / "pass.txt"
    pass_file.write_text("from-file\n")
    monkeypatch.setenv("APITEST_SECRETS_PASSPHRASE_FILE", str(pass_file))
    assert resolve_passphrase(None) == "from-file"
    assert resolve_passphrase("explicit") == "explicit"
    assert PBKDF2_ITERATIONS >= 600_000


def test_secret_manager_resolution_sources(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    store_path = tmp_path / "secrets.enc"
    store = SecretsStore.create(store_path, "pw", iterations=100_000)
    store.set("enc_alias", "encrypted-value")
    store.set("direct", "direct-value")
    store.save()
    redactor = Redactor()
    declarations = {
        "env_secret": SecretRef(source="environment", key="MY_ENV_SECRET"),
        "dotenv_secret": SecretRef(source="environment", key="DOTENV_SECRET"),
        "enc_secret": SecretRef(source="encrypted", key="enc_alias"),
    }
    manager = SecretManager.load(
        root=tmp_path,
        declarations=declarations,
        cli_secrets={"env_secret": "from-cli", "cli_only": "cli-only-value"},
        dotenv={"DOTENV_SECRET": "from-dotenv"},
        process_env={"MY_ENV_SECRET": "from-process"},
        secrets_file=store_path,
        redactor=redactor,
        passphrase="pw",
    )
    assert manager.get_secret("env_secret") == "from-cli"  # CLI override wins
    assert manager.get_secret("dotenv_secret") == "from-dotenv"
    assert manager.get_secret("enc_secret") == "encrypted-value"
    assert manager.get_secret("cli_only") == "cli-only-value"
    assert manager.get_secret("direct") == "direct-value"  # undeclared encrypted fallback
    assert manager.has_secret("enc_secret") and manager.has_secret("cli_only")
    assert set(manager.names) == {"env_secret", "dotenv_secret", "enc_secret", "cli_only"}
    for value in ("from-cli", "from-dotenv", "encrypted-value", "cli-only-value", "direct-value"):
        assert value not in redactor.redact_text(f"x={value}")
    with pytest.raises(SecretNotFoundError):
        manager.get_secret("missing")


def test_secret_manager_failure_modes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    redactor = Redactor()
    with pytest.raises(SecretsError, match="API_KEY"):
        SecretManager.load(
            root=tmp_path,
            declarations={"api": SecretRef(source="environment", key="API_KEY")},
            process_env={},
            dotenv={},
            redactor=redactor,
        )
    with pytest.raises(SecretsFileError, match="not found"):
        SecretManager.load(
            root=tmp_path,
            declarations={"enc": SecretRef(source="encrypted", key="enc")},
            process_env={},
            dotenv={},
            secrets_file=tmp_path / "nope.enc",
            redactor=redactor,
            passphrase="pw",
        )
    # Missing passphrase for an encrypted file.
    path = tmp_path / "secrets.enc"
    SecretsStore.create(path, "pw", iterations=100_000)
    monkeypatch.delenv(PASSPHRASE_ENV, raising=False)
    monkeypatch.delenv("APITEST_SECRETS_PASSPHRASE_FILE", raising=False)
    with pytest.raises(SecretsError, match=PASSPHRASE_ENV):
        SecretManager.load(
            root=tmp_path,
            declarations={"enc": SecretRef(source="encrypted", key="enc")},
            process_env={},
            dotenv={},
            secrets_file=path,
            redactor=redactor,
        )
    # Environment source resolves from .env when process env is absent.
    manager = SecretManager.load(
        root=tmp_path,
        declarations={"x": SecretRef(source="environment", key="FROM_DOTENV")},
        dotenv={"FROM_DOTENV": "dotenv-value"},
        process_env={},
        redactor=Redactor(),
    )
    assert manager.get_secret("x") == "dotenv-value"
