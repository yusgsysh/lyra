# Python scripting

Dynamic behavior lives in ordinary Python modules. Scripts use normal imports, including helpers and
packages from the project root.

```yaml
scripts:
  pre_request: scripts/login.py
  post_response: scripts/login.py
  test: scripts/login.py
```

A file can define any subset of these hooks:

```python
def pre_request(ctx): ...
def post_response(ctx): ...
def test(ctx): ...
```

- Missing script file or missing hook function is an error by default (`ScriptLoadError`) and is
  caught by `lyra validate` as well as at runtime. Mark the reference optional to permit skipping:
  `{path: scripts/optional.py, optional: true}`.
- A hook attribute that exists but isn't callable is always a script error.
- The same file used for several hooks is loaded once per task, so hooks for one request share that
  task's module namespace while concurrent tasks get separate module instances.
- Script paths resolve from the project root and can't point outside it.
- Imported helper modules are ordinary Python modules; avoid mutable module-level globals there (or
  guard them) and keep per-request state in `ctx.data`.

## Lifecycle

For each request:

```text
1. load request config
2. resolve variables and build the mutable request (including auth)
3. pre_request(ctx)
4. build the HTTP request
5. send HTTP (retries happen here only)
6. bind read-only ctx.response
7. post_response(ctx)
8. run extract declarations
9. test(ctx)
10. run declarative assertions
11. build task result
```

What happens on failures:

| Situation | Result |
|---|---|
| `pre_request` raises | `FAILED`, category `script`, phase `pre_request`; nothing is sent |
| HTTP build or transport failure | `FAILED`, category `http` or `timeout`; `test` and assertions don't run |
| `post_response` raises | Script error recorded; extraction, `test` and assertions still run; task ends `FAILED` |
| Extraction fails | Extraction error recorded; `test` and assertions still run; task ends `FAILED` |
| `test` raises `AssertionError` | Failed assertion (`kind="test"`), not a script error; assertions still run |
| `test` raises something else | Script error; assertions still run |
| Import, syntax or top-level error | `ScriptLoadError` at the hook that loaded it |
| Declarative assertion mismatch | Failed assertion; other assertions still run |
| Missing script or hook | `ScriptLoadError`; skipped only with `optional: true` |
| No assertions and no `test` hook | `NoAssertionsError` unless `allow_no_assertions: true` |

Script errors never turn into HTTP failures and never trigger retries. Tracebacks in logs and
reports include file, line, function and exception message, but not source lines, and pass through
the redactor.

## Imports

The project root is on `sys.path` for the duration of a run:

```python
# scripts/signing.py
from scripts.crypto_helpers import build_signing_payload
from scripts.signing import generate_signature
import json
```

`scripts/__init__.py` is optional; regular and namespace packages both work. Third-party libraries
installed in the environment can be imported too. When a run closes, the loader removes its
`sys.path` entry and modules loaded from the project root so sequential runs don't share a
`scripts` package.

Hook modules run top-level code once per task and are cached for that task scope. Module globals
are not shared by concurrent tasks, though imported helper modules still follow normal Python
import caching; keep per-request state in `ctx.data`, `ctx.vars` or `ctx.request`.

## `ctx`

| Member | Purpose |
|---|---|
| `ctx.request` | Mutable `Request` (property can't be reassigned; fields can change) |
| `ctx.response` | Immutable `Response`; `None` during `pre_request` |
| `ctx.vars` | Five-scope variable accessor |
| `ctx.env` | Environment accessor with `get_secret` |
| `ctx.crypto` | `CryptoKit` (hash, HMAC, RSA, AES, encodings) |
| `ctx.logger` | Logger prefixed with task ID and redacted |
| `ctx.config` | Per-task deep copy of the frozen `RequestConfig` |
| `ctx.data` | Plain dict shared by this request's hooks |
| `ctx.mark_sensitive(value)` | Register an arbitrary value (and container leaves) with the redactor |

### `ctx.request`

Variables in the method, URL, headers, params, cookies, body and auth are rendered before
`pre_request`.

| Attribute / method | Description |
|---|---|
| `method`, `url` | Assignable strings |
| `headers` | Case-insensitive mutable mapping |
| `params` | `dict`; lists make repeated query params, `None` omitted |
| `body` | JSON value, or `FormBody`, `MultipartBody`, `RawBody`, `FileBody` |
| `cookies` | Per-request cookies (`dict[str, str]`) |
| `set_header` / `remove_header` | Header helpers |
| `set_url`, `set_method` | URL/method helpers |
| `set_param` / `remove_param` | Query helpers |
| `set_cookie` | Per-request cookie |
| `set_body` / `set_json` | JSON body from Python object |
| `set_form(fields)` | URL-encoded form |
| `set_multipart(fields)` | Multipart fields, strings and `MultipartPart` values |
| `set_raw(content, content_type=None)` | Raw text or bytes |
| `set_file(path, content_type=None, filename=None)` | File upload relative to project root |

```python
from lyra.scripting.api import MultipartPart

ctx.request.set_json({"a": 1})
ctx.request.set_form({"field": "value", "r": ["a", "b"]})
ctx.request.set_multipart({
    "title": "hello",
    "avatar": MultipartPart(file="fixtures/a.png", filename="a.png", content_type="image/png"),
})
ctx.request.set_raw("{{not_rendered}}", content_type="text/plain")
ctx.request.set_file("fixtures/blob.bin")
```

Values set in hooks are literal; templates aren't resolved again. The HTTP layer validates the final
request when building it. Invalid values give `RequestBuildError` (category `http`); a broken request
inside a hook is recorded as a script error. Multipart and file paths resolve from the project root
and must exist. Headers already include auth headers; changing them in `pre_request` overrides them.

### `ctx.response`

Frozen dataclass set before `post_response`. Assignment to `ctx.response` or its fields raises
`AttributeError` / `FrozenInstanceError`.

| Member | Description |
|---|---|
| `status` | Integer status code |
| `headers` | Read-only case-insensitive `ResponseHeaders`; duplicates joined with `", "`, `multi_items()` for raw pairs |
| `body` | Raw bytes |
| `text` | Decoded text (`Content-Type` charset, UTF-8 fallback, replacement errors) |
| `json()` | Fresh parsed JSON; raises `ResponseDecodeError` if invalid |
| `elapsed`, `elapsed_ms` | Final attempt time in seconds / milliseconds |
| `url` | Final URL after redirects |
| `reason` | Reason phrase (may be empty) |
| `http_version` | e.g. `HTTP/1.1` |
| `cookies` | Read-only cookie name/value mapping after the exchange |
| `ok` | `200 <= status < 400` |

### `ctx.vars`, `ctx.env` and `ctx.config`

```python
ctx.vars.get("token")                  # all scopes
ctx.vars.set("trace_id", "abc")        # writes Runtime by default
ctx.vars.set("flag", True, scope="request")
ctx.vars.delete("obsolete")            # Runtime by default, scope= optional
ctx.vars.has("token")
ctx.vars.origin("token")
ctx.vars.scope_of("token")
ctx.vars.describe()                    # metadata only, no values

ctx.env.get("base_url")                # environment scope only
ctx.env.get_secret("api_secret")       # resolved secret, redacted
ctx.env.has("base_url")
ctx.env.names()
```

See [variables.md](variables.md) for scope precedence and propagation. `ctx.config` holds the
original request config for this task (templates unrendered). Attributes are read-only and nested
containers are per-task copies.

### `ctx.logger`, `ctx.crypto`, `ctx.data`

`ctx.logger.debug/info/warning/error(message, *args)` writes through the `lyra` logger with a
`[task_id]` prefix. Output is redacted before emission; log level is `INFO`, or `DEBUG` with
`--verbose`. Resolved secrets, auth values and declared `sensitive_fields` are registered
automatically. For an unknown value loaded by a script, call `ctx.mark_sensitive(value)` before
logging it; avoid logging secrets otherwise.

`ctx.crypto` exposes the helpers in [crypto.md](crypto.md):

```python
def pre_request(ctx):
    payload = '{"a":1}'
    signature = ctx.crypto.hmac_sha256(message=payload, key=ctx.env.get_secret("signing_key"))
    ctx.request.set_header("X-Signature", signature)
```

`ctx.data` is a fresh dict per request shared across its hooks. It isn't reported or passed to
dependents.

## Example

```python
# scripts/signing.py
from scripts.crypto_helpers import canonical_payload


def pre_request(ctx):
    payload = canonical_payload("GET", "/headers")
    signature = ctx.crypto.hmac_sha256(message=payload, key=ctx.env.get_secret("signing_key"))
    ctx.request.set_header("X-Signature", signature)
    ctx.data["signature"] = signature


def post_response(ctx):
    echoed = ctx.response.json().get("headers", {})
    ctx.data["echo_ok"] = echoed.get("X-Signature") == ctx.data["signature"]


def test(ctx):
    assert ctx.response.status == 200
    assert ctx.data["echo_ok"] is True
```

A runnable version is in [`example/scripts/signing.py`](../example/scripts/signing.py).
