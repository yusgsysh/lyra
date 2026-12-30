"""Shared pytest fixtures: a local threaded HTTP test server and project helpers."""

from __future__ import annotations

import base64
import json
import socket
import threading
import time
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
import yaml

# Make sure local test traffic never goes through an ambient proxy.
import os

os.environ.setdefault("NO_PROXY", "127.0.0.1,localhost")
os.environ.setdefault("no_proxy", "127.0.0.1,localhost")
for _proxy_var in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
    os.environ.pop(_proxy_var, None)


class TestServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def handle_error(self, request: Any, client_address: Any) -> None:
        import sys as _sys

        exc = _sys.exc_info()[1]
        if isinstance(exc, (BrokenPipeError, ConnectionResetError)):
            return
        super().handle_error(request, client_address)

    def __init__(self, address: tuple[str, int]) -> None:
        super().__init__(address, TestHandler)
        self.state: dict[str, Any] = {
            "flaky": {},
            "retry_status": {},
            "drop": {},
            "tokens": {"secret-token", "tok-123"},
            "users": {"demo": "demo-pass"},
        }
        self.state_lock = threading.Lock()
        self.base_url = f"http://127.0.0.1:{self.server_address[1]}"


class TestHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "LyraTestServer/1.0"

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return

    # -- helpers ----------------------------------------------------------

    @property
    def state(self) -> dict[str, Any]:
        return self.server.state  # type: ignore[attr-defined]

    @property
    def state_lock(self) -> threading.Lock:
        return self.server.state_lock  # type: ignore[attr-defined]

    def _read_body(self) -> bytes:
        length = int(self.headers.get("Content-Length") or 0)
        if length:
            return self.rfile.read(length)
        if (self.headers.get("Transfer-Encoding") or "").lower() == "chunked":
            data = bytearray()
            while True:
                line = self.rfile.readline().strip()
                if not line:
                    break
                size = int(line.split(b";", 1)[0], 16)
                if size == 0:
                    self.rfile.readline()
                    break
                data.extend(self.rfile.read(size))
                self.rfile.read(2)
            return bytes(data)
        return b""

    def _query(self) -> dict[str, list[str]]:
        return parse_qs(urlsplit(self.path).query, keep_blank_values=True)

    def _cookies(self) -> dict[str, str]:
        result: dict[str, str] = {}
        raw = self.headers.get("Cookie") or ""
        for part in raw.split(";"):
            if "=" in part:
                key, value = part.split("=", 1)
                result[key.strip()] = value.strip()
        return result

    def _send_json(
        self,
        status: int,
        payload: Any,
        *,
        headers: dict[str, str] | None = None,
    ) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        if self.command != "HEAD":
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass

    def _send_bytes(
        self,
        status: int,
        body: bytes,
        content_type: str = "text/plain; charset=utf-8",
        headers: dict[str, str] | None = None,
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        if self.command != "HEAD":
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass

    def _increment(self, bucket: str, key: str) -> int:
        with self.state_lock:
            values = self.state[bucket]
            values[key] = values.get(key, 0) + 1
            return int(values[key])

    # -- dispatch ---------------------------------------------------------

    def do_GET(self) -> None:
        self._handle()

    def do_POST(self) -> None:
        self._handle()

    def do_PUT(self) -> None:
        self._handle()

    def do_PATCH(self) -> None:
        self._handle()

    def do_DELETE(self) -> None:
        self._handle()

    def do_HEAD(self) -> None:
        self._handle()

    def do_OPTIONS(self) -> None:
        self._handle()

    def _handle(self) -> None:
        parsed = urlsplit(self.path)
        path = parsed.path
        query = self._query()
        body = self._read_body()
        if "delay_ms" in query:
            try:
                time.sleep(max(int(query["delay_ms"][0]), 0) / 1000.0)
            except (ValueError, IndexError):
                pass

        if path == "/json":
            self._send_json(
                200,
                {
                    "message": "hello",
                    "code": 0,
                    "data": {
                        "id": 42,
                        "active": True,
                        "nothing": None,
                        "items": [{"name": "a"}, {"name": "b"}],
                        "access_token": "tok-json",
                    },
                },
            )
            return

        if path == "/token":
            self._send_json(200, {"access_token": "tok-123", "token_type": "Bearer"})
            return

        if path == "/login":
            try:
                payload = json.loads(body.decode("utf-8")) if body else {}
            except (UnicodeDecodeError, json.JSONDecodeError):
                self._send_json(400, {"error": "invalid json"})
                return
            username = payload.get("username")
            password = payload.get("password")
            if self.state["users"].get(username) == password:
                self._send_json(
                    200,
                    {
                        "code": 0,
                        "data": {
                            "access_token": "tok-123",
                            "user": {"id": 7, "name": "Demo User"},
                        },
                    },
                )
            else:
                self._send_json(401, {"code": 401, "message": "invalid credentials"})
            return

        if path == "/users/7":
            auth = self.headers.get("Authorization", "")
            if auth in {f"Bearer {token}" for token in self.state["tokens"]}:
                self._send_json(200, {"id": 7, "name": "Demo User"})
            else:
                self._send_json(401, {"error": "unauthorized"})
            return

        if path == "/bearer":
            auth = self.headers.get("Authorization", "")
            token = auth[7:] if auth.startswith("Bearer ") else None
            if token and token in self.state["tokens"]:
                self._send_json(200, {"authenticated": True, "token": token})
            else:
                self._send_json(401, {"authenticated": False})
            return

        if path.startswith("/basic-auth/"):
            parts = path.split("/")
            expected_user = parts[2] if len(parts) > 2 else ""
            expected_pass = parts[3] if len(parts) > 3 else ""
            expected = "Basic " + base64.b64encode(
                f"{expected_user}:{expected_pass}".encode("utf-8")
            ).decode("ascii")
            if self.headers.get("Authorization") == expected:
                self._send_json(200, {"authenticated": True, "user": expected_user})
            else:
                self._send_json(401, {"authenticated": False}, headers={"WWW-Authenticate": "Basic"})
            return

        if path.startswith("/status/"):
            try:
                code = int(path.rsplit("/", 1)[1])
            except ValueError:
                self._send_json(400, {"error": "bad status"})
                return
            if 100 <= code <= 599:
                self._send_json(code, {"status": code})
            else:
                self._send_json(400, {"error": "bad status"})
            return

        if path.startswith("/delay/"):
            try:
                milliseconds = int(path.rsplit("/", 1)[1])
            except ValueError:
                milliseconds = 0
            time.sleep(max(milliseconds, 0) / 1000.0)
            self._send_json(200, {"slept": milliseconds})
            return

        if path == "/redirect":
            self.send_response(302)
            self.send_header("Location", "/json")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return

        if path == "/redirect-loop":
            self.send_response(302)
            self.send_header("Location", "/redirect-loop")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return

        if path == "/cookies/set":
            headers: list[tuple[str, str]] = []
            for key, values in query.items():
                for value in values:
                    headers.append(("Set-Cookie", f"{key}={value}; Path=/"))
            self.send_response(302)
            for name, value in headers:
                self.send_header(name, value)
            self.send_header("Location", "/cookies")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return

        if path == "/cookies":
            self._send_json(200, {"cookies": self._cookies()})
            return

        if path == "/set-cookie":
            headers = []
            for key, values in query.items():
                for value in values:
                    headers.append(("Set-Cookie", f"{key}={value}; Path=/"))
            body = json.dumps({"cookies": self._cookies()}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            for name, value in headers:
                self.send_header(name, value)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)
            return

        if path == "/flaky":
            key = (query.get("key") or ["default"])[0]
            fail = int((query.get("fail") or ["1"])[0])
            count = self._increment("flaky", key)
            if count <= fail:
                self._send_json(503, {"attempt": count, "ok": False, "body_len": len(body)})
            else:
                self._send_json(200, {"attempt": count, "ok": True, "body_len": len(body)})
            return

        if path == "/retry-status":
            key = (query.get("key") or ["default"])[0]
            fail = int((query.get("fail") or ["1"])[0])
            status = int((query.get("status") or ["503"])[0])
            count = self._increment("retry_status", key)
            if count <= fail:
                self._send_json(status, {"attempt": count, "ok": False})
            else:
                self._send_json(200, {"attempt": count, "ok": True})
            return

        if path == "/drop":
            key = (query.get("key") or ["default"])[0]
            fail = int((query.get("fail") or ["1"])[0])
            count = self._increment("drop", key)
            if count <= fail:
                self.close_connection = True
                try:
                    self.connection.shutdown(socket.SHUT_RDWR)
                    self.connection.close()
                except OSError:
                    pass
                return
            self._send_json(200, {"attempt": count, "ok": True})
            return

        if path == "/upload":
            content_type = self.headers.get("Content-Type", "")
            self._send_json(
                200,
                {
                    "length": len(body),
                    "content_type": content_type,
                    "body": body.decode("utf-8", errors="replace"),
                },
            )
            return

        if path == "/headers":
            self._send_json(200, {"headers": dict(self.headers.items())})
            return

        if path == "/echo":
            content_type = (self.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
            parsed_json: Any = None
            form: dict[str, Any] | None = None
            text = body.decode("utf-8", errors="replace")
            if content_type == "application/json":
                try:
                    parsed_json = json.loads(text)
                except json.JSONDecodeError:
                    parsed_json = None
            elif content_type == "application/x-www-form-urlencoded":
                form = {k: v if len(v) > 1 else v[0] for k, v in parse_qs(text, keep_blank_values=True).items()}
            args: dict[str, Any] = {}
            for key, values in query.items():
                args[key] = values if len(values) > 1 else values[0]
            headers_lower = {k.lower(): v for k, v in self.headers.items()}
            self._send_json(
                200,
                {
                    "method": self.command,
                    "path": path,
                    "args": args,
                    "headers": headers_lower,
                    "data": text,
                    "json": parsed_json,
                    "form": form,
                    "cookies": self._cookies(),
                    "body_len": len(body),
                },
            )
            return

        self._send_json(404, {"error": "not found", "path": path})


@pytest.fixture()
def api_server() -> Iterator[TestServer]:
    """A fresh local HTTP server per test; yields the server (has .base_url/.state)."""

    server = TestServer(("127.0.0.1", 0))
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def dump_yaml_file(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")


@pytest.fixture()
def tls_api_server(tmp_path: Path) -> Iterator[TestServer]:
    """A local HTTPS test server using a self-signed certificate."""

    import datetime
    import ipaddress
    import ssl

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "127.0.0.1")])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=1))
        .add_extension(
            x509.SubjectAlternativeName([x509.IPAddress(ipaddress.IPv4Address("127.0.0.1"))]),
            critical=False,
        )
        .sign(key, hashes.SHA256())
    )
    cert_path = tmp_path / "server-cert.pem"
    key_path = tmp_path / "server-key.pem"
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.TraditionalOpenSSL,
            serialization.NoEncryption(),
        )
    )
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert_path, key_path)

    server = TestServer(("127.0.0.1", 0))
    server.socket = context.wrap_socket(server.socket, server_side=True)
    server.base_url = f"https://127.0.0.1:{server.server_address[1]}"
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


@pytest.fixture()
def project_factory(tmp_path: Path):
    """Return helper ``make(files: dict[str, str|dict]) -> Path`` writing a project."""

    def make(files: dict[str, Any], root: Path | None = None) -> Path:
        base = root or (tmp_path / "project")
        base.mkdir(parents=True, exist_ok=True)
        for relative, content in files.items():
            target = base / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            if isinstance(content, str):
                target.write_text(content, encoding="utf-8")
            else:
                target.write_text(yaml.safe_dump(content, sort_keys=False), encoding="utf-8")
        return base

    return make


@pytest.fixture()
def run_project():
    """Return a helper that loads and schedules a project root through the real engine.

    Usage: ``run_project(root, workers=4, cli_vars=..., mode=...) -> (result, redactor, setup)``.
    """

    import logging
    import time as _time

    from lyra.core.project import (
        load_project,
        normalize_tag_filter,
        required_tags,
        select_tasks,
    )
    from lyra.engine.executor import build_run_setup
    from lyra.engine.scheduler import Scheduler
    from lyra.scripting.loader import ScriptLoader
    from lyra.utils.redaction import Redactor

    def run(
        root,
        *,
        env=None,
        mode=None,
        tags=None,
        exclude_tags=None,
        workers=4,
        cli_vars=None,
        cli_secrets=None,
        timeout=None,
        fail_fast=False,
        passphrase=None,
        loaded=None,
    ):
        loaded = loaded or load_project(root, env_name=env)
        if mode or tags or exclude_tags:
            tasks = select_tasks(
                loaded.tasks, mode=mode, tags=tags, exclude_tags=exclude_tags
            )
        else:
            tasks = list(loaded.tasks)
        redactor = Redactor()
        logger = logging.getLogger("lyra.test.runner")
        logger.handlers.clear()
        logger.addHandler(logging.NullHandler())
        logger.propagate = False
        logger.setLevel(logging.CRITICAL)
        with ScriptLoader(loaded.root) as loader:
            setup = build_run_setup(
                loaded,
                cli_vars=cli_vars,
                cli_secrets=cli_secrets,
                redactor=redactor,
                logger=logger,
                loader=loader,
                passphrase=passphrase,
            )
            scheduler = Scheduler(setup, max_workers=workers, fail_fast=fail_fast)
            deadline = _time.monotonic() + timeout if timeout is not None else None
            result = scheduler.run(
                tasks,
                mode=mode,
                tags_filter=required_tags(mode, tags),
                exclude_tags_filter=normalize_tag_filter(exclude_tags),
                deadline=deadline,
            )
        return result, redactor, setup

    return run


@pytest.fixture()
def http_project(project_factory, api_server):
    """Build a project whose default environment points at the local test server.

    ``build(requests, extra_files=..., entries=..., env_variables=..., env_secrets=...,
    dotenv=..., settings=..., project_variables=...) -> project root``.
    """

    def build(
        requests: list[dict],
        *,
        entries: list[dict] | None = None,
        extra_files: dict[str, str] | None = None,
        env_variables: dict | None = None,
        env_secrets: dict | None = None,
        env_extra: dict | None = None,
        dotenv: str | None = None,
        settings: dict | None = None,
        project_variables: dict | None = None,
        project_extra: dict | None = None,
        env_name: str = "test",
    ) -> Path:
        files: dict[str, Any] = {}
        project: dict[str, Any] = {
            "version": "1",
            "name": "Integration Project",
            "settings": settings or {},
            "environments": {"default": env_name},
            "collections": [{"name": "Main", "file": "collections/main.yaml"}],
        }
        if project_variables:
            project["variables"] = project_variables
        if project_extra:
            project.update(project_extra)
        files["project.yaml"] = project
        env: dict[str, Any] = {
            "version": "1",
            "name": env_name,
            "variables": {"base_url": api_server.base_url, **(env_variables or {})},
        }
        if env_secrets:
            env["secrets"] = env_secrets
        if env_extra:
            env.update(env_extra)
        files[f"environments/{env_name}.yaml"] = env
        if dotenv is not None:
            files[".env"] = dotenv
        entries = entries or [{"id": r["id"], "file": f"requests/{r['id']}.yaml"} for r in requests]
        files["collections/main.yaml"] = {"version": "1", "name": "Main", "requests": entries}
        for request in requests:
            data = {**request}
            data.setdefault("version", "1")
            data.setdefault("name", data.get("name", data["id"]))
            files[f"requests/{data['id']}.yaml"] = data
        for relative, content in (extra_files or {}).items():
            files[relative] = content
        return project_factory(files)

    return build


def request_doc(request_id: str, *, method: str = "GET", url: str = "{{base_url}}/echo", **extra) -> dict:
    """Convenience builder for request YAML documents (test helper)."""

    request_extra = extra.pop("request_extra", {})
    spec: dict[str, Any] = {"method": method, "url": url, **request_extra}
    return {"id": request_id, "request": spec, **extra}


@pytest.fixture()
def make_request():
    return request_doc
