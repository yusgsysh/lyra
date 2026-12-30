# Python scripting API

All dynamic behavior is written in Python. There is **no JavaScript runtime** (no Node.js, Bun, Deno
or QuickJS) and no alternate import syntax: scripts are ordinary Python modules that import helpers
and third-party packages in the usual way.

```yaml
scripts:
  pre_request: scripts/login.py
  post_response: scripts/login.py
  test: scripts/login.py
```

A script file may define any subset of the three hooks:

```python
def pre_request(ctx): ...
def post_response(ctx): ...
def test(ctx): ...
```

- A missing script file is skipped (not an error).
- A script file without the named function skips that hook.
- A hook attribute that exists but is not callable is a script/load error.
- The same file can be referenced by several hooks; it is imported once per run and each hook is
  called independently.
- Script paths resolve relative to the project root and may not escape it.

## Lifecycle and ordering

For every request, the executor runs:

```text
1. load request configuration
2. resolve variables and build the mutable request (including auth)
3. pre_request(ctx)
4. build the HTTP request from ctx.request
5. send HTTP (retries happen only inside this step)
6. receive response, bind read-only ctx.response
7. post_response(ctx)
8. extract declarations (write Runtime variables + outputs)
9. test(ctx)
10. declarative assertions
11. build test result
```

### Failure semantics

| Situation | Result |
|---|---|
| `pre_request` raises (any exception, including `AssertionError`) | Task `FAILED`, error category `script`, phase `pre_request`; **no HTTP request is built or sent**, no retries |
| HTTP build/transport/extraction failure | Task `FAILED` with category `http` / `timeout` / `extract`; `test`/assertions do not run for transport/build failures; extraction failures still allow `test`/assertions to run |
| `post_response` raises | Recorded as script error (phase `post_response`); extraction, `test` and declarative assertions **still run**; task ends `FAILED` |
| `test` raises `AssertionError` | Recorded as a failed assertion (`kind="test"`), **not** a script error; declarative assertions still run; no HTTP retry |
| `test` raises any other exception | Script error (phase `test`); declarative assertions still run; no HTTP retry |
| Script import/syntax/top-level error | `ScriptLoadError` classified as script error at the hook that tried to load it; no HTTP retry |
| Declarative assertion mismatch | Failed assertion result; other assertions still evaluated |
| Missing script or missing hook | Hook skipped silently (debug-level behavior) |

Script errors are never reported as HTTP failures and never trigger HTTP retries. If `post_response`
fails and extraction/test pass, the task still fails because errors are present.

Script tracebacks shown in logs/reports contain frame file/line/function names and the exception
message, not source code lines, and pass through the run redactor.

## Normal Python imports

For the duration of a run the project root is placed on `sys.path`, so packages under the project
root are importable with standard Python syntax:

```python
# scripts/signing.py
from scripts.crypto_helpers import build_signing_payload
from scripts.crypto import rsa_sign          # a user module, not the framework package
from scripts.signing import generate_signature
import json                                   # standard library
import requests                               # any installed third-party dependency
```

```python
# scripts/crypto_helpers.py
def build_signing_payload() -> str:
    return '{"method":"GET","path":"/headers"}'
```

- Add `scripts/__init__.py` (regular package) or rely on namespace packages; both work.
- Third-party libraries available in the environment running `apitest` can be imported. When using
  `uv`, add dependencies to your environment/project so they are installed for the run.
- The loader removes its `sys.path` entry and modules loaded from the project root when the run
  closes, so sequential runs in one process do not reuse another project's `scripts` package.
- Module top-level code executes once per run. Modules are cached per run, so module-global mutable
  state is shared by concurrent tasks within that run. Keep per-request state in `ctx` (`ctx.data`,
  `ctx.vars`, `ctx.request`) rather than module globals; use files/external services if tasks must
  coordinate.
- Importing or executing JavaScript is not supported.

## The `ctx` object

`ctx` is an `ExecutionContext` instance with these public members:

| Member | Type / purpose |
|---|---|
| `ctx.request` | Mutable `Request` (read-only property; cannot be reassigned, fields are mutable) |
| `ctx.response` | Immutable `Response` after send; `None` during `pre_request`; cannot be reassigned |
| `ctx.vars` | `VariablesAccessor`: five-scope reads, explicit-scope writes |
| `ctx.env` | `EnvironmentAccessor`: environment-scope reads and `get_secret` |
| `ctx.crypto` | `CryptoKit`: hashing, HMAC, RSA, AES, encodings |
| `ctx.logger` | `ContextLogger`: `.debug/.info/.warning/.error`, prefixed with task ID, redacted |
| `ctx.config` | Per-task deep copy of the frozen `RequestConfig` (top-level fields read-only; nested values are copies) |
| `ctx.data` | Per-request `dict` shared by the three hooks of this request only |

### `ctx.request`

A mutable runtime request. Variables in the URL, headers, params, cookies, body and auth have already
been resolved when `pre_request` runs.

| Attribute / method | Description |
|---|---|
| `ctx.request.method` | `"GET"`, `"POST"`, ... (assignable) |
| `ctx.request.url` | Rendered URL string (assignable) |
| `ctx.request.headers` | Case-insensitive mutable mapping (`ctx.request.headers["X"] = "y"`, `.get`, `.pop`) |
| `ctx.request.params` | `dict[str, Any]`; values may be strings/scalars or lists for repeated params; `None` omitted |
| `ctx.request.body` | Python object for JSON, or one of `FormBody`, `MultipartBody`, `RawBody`, `FileBody` |
| `ctx.request.cookies` | Per-request cookies (`dict[str, str]`), sent only with this request |
| `set_header(name, value)` / `remove_header(name)` | Header helpers |
| `set_url(url)` / `set_method(method)` | URL/method helpers |
| `set_param(name, value)` / `remove_param(name)` | Query parameter helpers |
| `set_cookie(name, value)` | Per-request cookie helper |
| `set_body(obj)` / `set_json(obj)` | Set a JSON body (plain Python object) |
| `set_form(fields)` | Set URL-encoded form fields |
| `set_multipart(fields)` | Set multipart fields (plain strings and `MultipartPart` values) |
| `set_raw(content, content_type=None)` | Set raw text/bytes body |
| `set_file(path, content_type=None, filename=None)` | Upload a file (path relative to project root) |

Body classes (also exported from `apitest.scripting.api`):

```python
from apitest.scripting.api import FormBody, MultipartBody, MultipartPart, RawBody, FileBody

ctx.request.set_json({"a": 1})                       # JSON body
ctx.request.set_form({"field": "value", "r": ["a", "b"]})
ctx.request.set_multipart({
    "title": "hello",
    "avatar": MultipartPart(file="fixtures/a.png", filename="a.png", content_type="image/png"),
})
ctx.request.set_raw("text {{not_rendered}}", content_type="text/plain")   # script values are literal
ctx.request.set_file("fixtures/blob.bin")
```

- Values set by scripts are not re-interpolated; templates are resolved only in step 2.
- `pre_request` can change the method, URL, query, headers, cookies and body. The HTTP layer
  validates the final values; invalid mapping types raise `RequestBuildError` (category `http`), and
  breaking the request inside a hook counts as a script error.
- Multipart and file body paths are resolved relative to the project root and must exist.
- `ctx.request.headers` is initialized with rendered headers and auth headers (Basic/Bearer/API key/
  custom). Script changes override them, e.g. `ctx.request.set_header("X-Signature", sig)`.

### `ctx.response`

Created by the HTTP layer and bound before `post_response`. It is a frozen dataclass; headers and
cookies are immutable mappings; `json()` returns a fresh parsed object on each call.

| Member | Description |
|---|---|
| `status` | Integer HTTP status |
| `headers` | `ResponseHeaders`: case-insensitive read-only mapping; duplicate names joined with `", "`; `multi_items()` returns original pairs |
| `body` | Raw `bytes` |
| `text` | Decoded body string using the `Content-Type` charset (UTF-8 fallback; replacement errors) |
| `json()` | Parse JSON; raises `ResponseDecodeError` on invalid JSON |
| `elapsed` | Seconds for the final HTTP attempt (float) |
| `elapsed_ms` | `elapsed * 1000` |
| `url` | Final URL after redirects |
| `reason` | HTTP reason phrase (may be empty) |
| `http_version` | e.g. `"HTTP/1.1"` |
| `cookies` | Read-only mapping of cookie names to values from the request's cookie jar after the exchange |
| `ok` | `200 <= status < 400` |

```python
def post_response(ctx):
    response = ctx.response
    assert response.status == 200
    data = response.json()
    ctx.vars.set("request_id", response.headers.get("X-Request-Id", ""))
    try:
        response.status = 500        # raises FrozenInstanceError (an AttributeError)
    except AttributeError:
        pass
    # response.headers["X"] = "y"    -> TypeError (immutable mapping)
```

`ctx.response` is `None` in `pre_request`. Assigning `ctx.response = ...` or `ctx.request = ...`
raises `AttributeError`.

### `ctx.vars` and `ctx.env`

```python
def pre_request(ctx):
    token = ctx.vars.get("token")                  # request > runtime > collection > env > global
    ctx.vars.set("trace_id", "abc")                # default write target: Runtime scope
    ctx.vars.set("local_flag", True, scope="request")  # explicit scope
    ctx.vars.delete("obsolete")                    # defaults to Runtime; scope= optional
    ctx.vars.has("token")
    ctx.vars.origin("token")                       # e.g. "cli", "script", "environment:yaml", "dep:login"
    ctx.vars.scope_of("token")                     # "request", "runtime", ...
    ctx.vars.describe()                            # metadata rows; never includes values

def post_response(ctx):
    base = ctx.env.get("base_url")                 # environment scope only; default None
    secret = ctx.env.get_secret("api_secret")      # resolved secret (always redacted)
    ctx.env.has("base_url")
    ctx.env.names()
```

- `ctx.vars.get(name, default=None)` searches all five scopes. `ctx.vars.set(name, value,
  scope="runtime")` writes only to the given scope (`request`, `runtime`, `collection`,
  `environment`, `global`). Only the Runtime layer, extracted outputs and cookies are propagated
  along DAG edges; other scopes stay local to the task.
- `ctx.env.get` reads only the environment scope (including `.env`/inject/YAML values and secret
  aliases). `ctx.env.get_secret(name)` resolves CLI secrets, declared aliases, or an undeclared name
  directly from `secrets.enc` (loading it lazily if needed); missing secrets raise
  `SecretNotFoundError`.
- Variables named like credentials (`password`, `token`, `secret`, `api_key`, `authorization`,
  `cookie`, etc.) written through `ctx.vars.set` are marked sensitive automatically.
- See [variables.md](variables.md) for precedence, interpolation, sensitivity and DAG flow.

### `ctx.logger`

`ctx.logger.debug/info/warning/error(message, *args)` write through the run-controlled `apitest`
logger with a `[task_id]` prefix. Values are redacted before emission; never log secrets expecting
them to be masked only by luck - the redactor masks registered secrets and key patterns, but do not
debug-print credentials deliberately. Log level is `INFO` by default, `DEBUG` with `--verbose` in the
CLI. In library/test use, configure the `apitest` logger as needed.

### `ctx.crypto`

A stateless `CryptoKit` facade; see [crypto.md](crypto.md) for every method and parameter.

```python
def pre_request(ctx):
    payload = '{"a":1}'
    signature = ctx.crypto.hmac_sha256(message=payload, key=ctx.env.get_secret("signing_key"))
    ctx.request.set_header("X-Signature", signature)
    ctx.request.set_header("X-Digest", ctx.crypto.sha256(payload))
```

### `ctx.config`

A per-task deep copy of the frozen `RequestConfig` for the current request: `ctx.config.id`,
`.name`, `.tags`, `.request.method`, `.request.url`, `.assertions`, `.extract`, `.scripts`, etc. It
holds the original configuration values (templates not rendered). Model attributes cannot be
reassigned; because nested containers are per-task copies, any accidental mutation cannot affect
other tasks or the loaded project.

### `ctx.data`

A plain `dict` created per request execution and shared by that request's `pre_request`,
`post_response` and `test` calls. It is not visible to other requests, is not serialized into
reports, and is not propagated through the DAG. Use it for intermediate values between hooks:

```python
def pre_request(ctx):
    ctx.data["nonce"] = "abc"

def test(ctx):
    assert ctx.data["nonce"] == "abc"
```

## Complete example

```python
# scripts/signing.py
from __future__ import annotations

from scripts.crypto_helpers import canonical_payload


def pre_request(ctx) -> None:
    payload = canonical_payload("GET", "/headers")
    signature = ctx.crypto.hmac_sha256(message=payload, key=ctx.env.get_secret("signing_key"))
    ctx.request.set_header("X-Signature", signature)
    ctx.request.set_header("X-Request-Id", "demo-request")
    ctx.data["signature"] = signature
    ctx.logger.info("request signed")


def post_response(ctx) -> None:
    echoed = ctx.response.json().get("headers", {})
    ctx.data["echo_ok"] = echoed.get("X-Signature") == ctx.data["signature"]
    ctx.vars.set("request_id", ctx.response.headers.get("X-Request-Id", ""))


def test(ctx) -> None:
    assert ctx.response.status == 200
    assert ctx.data["echo_ok"] is True, "server did not echo the expected signature"
    assert ctx.vars.get("request_id") == "demo-request"
```

```yaml
scripts:
  pre_request: scripts/signing.py
  post_response: scripts/signing.py
  test: scripts/signing.py
```

The repository's [`example/scripts/signing.py`](../example/scripts/signing.py) is a runnable version
of this pattern.
