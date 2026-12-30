# apitest

**A Python-first CLI framework for HTTP API automation testing.**

`apitest` is not a GUI/TUI and not a thin HTTP client wrapper. It is a complete, YAML-driven
API test framework: projects, collections, environments, five-scope variables, encrypted secrets,
Python lifecycle hooks (no JavaScript runtime), a cryptography toolkit, DAG scheduling with
context isolation, declarative assertions, and terminal / JSON / JUnit XML reports for CI/CD.

```text
apitest = native YAML projects + Python hooks + DAG engine + reporting + importers (Bruno/Postman)
```

## Highlights

- **Native YAML standard** (`version: "1"`) validated with strict Pydantic schemas. Unknown fields,
  duplicate YAML keys and invalid values fail with file/field locations. Configuration models are
  frozen and never rewritten during a run.
- **Five variable scopes** with strict precedence:
  `request > runtime > collection > environment > global`, nested `{{variable}}` interpolation,
  cycle/undefined detection, `.env` and OS injection, CLI overrides, source tracking and automatic
  redaction of sensitive values.
- **Encrypted secrets** (`secrets.enc`) using reviewed primitives from `cryptography`
  (PBKDF2-HMAC-SHA256 + Fernet), plus OS environment and CLI secret injection.
- **Python-only scripting**: `pre_request(ctx)`, `post_response(ctx)`, `test(ctx)`. Normal Python
  imports (`from scripts.signing import sign_request`), third-party packages and standard `assert`.
  No JavaScript runtime is bundled, invoked or emulated.
- **Crypto toolkit** exposed as `ctx.crypto` and `apitest.crypto`: MD5/SHA-1/SHA-256/SHA-384/SHA-512,
  HMAC, RSA (PKCS#1 v1.5, PSS, OAEP, PEM/DER), AES-GCM/CBC/ECB, Base64/Base64URL/Hex/URL encodings.
- **HTTP engine** built on HTTPX: all common methods, query params, headers, JSON/form/multipart/file
  bodies, cookies, Basic/Bearer/API-key/custom auth, redirects, TLS and proxy options, per-phase
  timeouts and safe retries (idempotency-aware, explicit logs).
- **DAG scheduler** with dependency validation (missing/duplicate/cycle detection), bounded
  concurrency, deterministic variable/cookie propagation, per-chain context isolation, statuses
  `PENDING/RUNNING/PASSED/FAILED/SKIPPED/CANCELLED`, run-wide timeout and `--fail-fast`.
- **Reports**: Rich terminal summary, structured JSON and JUnit XML (GitHub Actions, GitLab CI,
  Jenkins). Secrets, `Authorization`, cookies and sensitive fields are redacted everywhere.
- **Importers**: Bruno collections and Postman Collection v2.1 (+ Postman environments) convert to
  native YAML. JavaScript is extracted for manual migration, never executed or auto-translated.

## Requirements

- Python **3.12+**
- [uv](https://docs.astral.sh/uv/) for dependency and environment management

## Quick start

```bash
uv sync

uv run apitest --help
uv run apitest validate ./example
uv run apitest list ./example
uv run apitest run ./example --workers 10 --report junit --output reports/junit.xml
```

The bundled [`example/`](example/) project demonstrates secrets via `.env`/environment variables,
DAG variable passing (explicit output mapping and automatic inheritance), cookie inheritance,
Python hooks with a normal `scripts.*` import, HMAC signing via `ctx.crypto`, and declarative
assertions. It targets public `httpbin.org`, so it needs network access; the unit/integration test
suite runs against a local HTTP server.

Run a single request file:

```bash
uv run apitest run example/requests/health.yaml
```

Create a new starter project:

```bash
uv run apitest init ./my-api-tests --name "My API Tests"
uv run apitest validate ./my-api-tests
uv run apitest run ./my-api-tests
```

## CLI at a glance

| Command | Purpose |
|---|---|
| `apitest init [DIR] [--name NAME]` | Create a starter project without overwriting `project.yaml` |
| `apitest validate PATH [-e ENV]` | Validate schemas, environments, files and the dependency graph |
| `apitest list PATH [--mode MODE] [--tags A,B]` | List requests and their tags/dependencies |
| `apitest run PATH ...` | Execute a project or one request file |
| `apitest import bruno SRC -o OUT` | Convert a Bruno collection to native YAML |
| `apitest import postman COLLECTION -o OUT [-e ENV.json ...]` | Convert Postman v2.1 collection/environments |
| `apitest secrets init/set/list/delete` | Manage `secrets.enc` |

Common `run` options:

```bash
uv run apitest run ./example \
  --env development \
  --mode smoke \
  --workers 10 \
  --var base_url=https://staging.example.com \
  --secret api_secret=... \
  --report junit \
  --output reports/junit.xml
```

See [docs/cli.md](docs/cli.md) for every option, exit code and example.

### Modes and tags

Built-in modes are plain, maintainable tag filters (no hidden engine behavior):

| Mode | Required tags |
|---|---|
| `smoke` | `smoke` |
| `regression` | `regression` |
| `integration` | `integration` |
| `full` | none (all requests) |

`--tags smoke,authentication` requires **all** listed tags (AND). Combining `--mode` and `--tags`
unions the required tags. Dependencies of selected requests are included automatically so the DAG
remains executable. If no request matches, the run fails with a clear error.

## Native configuration

```yaml
# project.yaml
version: "1"
name: Example API Tests
settings:
  timeout: 30
  retry:
    attempts: 3
    delay: 1
environments:
  default: development
collections:
  - name: Authentication
    file: collections/authentication.yaml
```

```yaml
# environments/development.yaml
name: development
variables:
  base_url: https://dev.example.com
  username: test_user
secrets:
  api_secret:
    source: environment
    key: API_SECRET
```

```yaml
# collections/authentication.yaml
version: "1"
name: Authentication
requests:
  - id: login
    file: requests/login.yaml
    tags: [smoke]
```

```yaml
# requests/login.yaml
version: "1"
id: login
name: Login
tags: [smoke, authentication]

request:
  method: POST
  url: "{{base_url}}/api/login"
  headers:
    Content-Type: application/json
  body:
    username: "{{username}}"
    password: "{{api_secret}}"
  timeout: 30

scripts:
  pre_request: scripts/login.py
  post_response: scripts/login.py
  test: scripts/login.py

assertions:
  - status: 200
  - json:
      path: code
      equals: 0

extract:
  access_token: "$.data.access_token"
```

All configured paths are resolved relative to the project root and may not escape it. Unknown
fields are rejected. The format is documented in [docs/configuration.md](docs/configuration.md).

## Python hooks

```python
# scripts/login.py
from scripts.signing import build_signature   # normal Python import


def pre_request(ctx):
    ctx.request.set_header("X-Signature", build_signature(ctx))
    ctx.logger.info("request prepared")


def post_response(ctx):
    ctx.vars.set("request_id", ctx.response.headers.get("X-Request-Id", ""))


def test(ctx):
    assert ctx.response.status == 200
    assert ctx.response.json()["code"] == 0
```

Lifecycle order per request:

```text
load request -> resolve variables -> pre_request(ctx) -> build HTTP request
-> send HTTP -> receive response -> post_response(ctx) -> extract
-> test(ctx) -> declarative assertions -> result
```

Failure semantics are explicit: `pre_request` errors abort before any HTTP call; `post_response`
errors are recorded as script errors while extraction, `test` and assertions still run; an
`AssertionError` in `test` becomes a failed test assertion while any other exception is a script
error. Script errors never trigger HTTP retries. Missing scripts or missing hooks are skipped.
See [docs/scripting.md](docs/scripting.md) for the full `ctx` API.

## DAG execution

```yaml
requests:
  - id: login
    file: requests/login.yaml

  - id: get_user
    file: requests/get_user.yaml
    depends_on:
      - id: login
        outputs:
          token: access_token

  - id: health
    file: requests/health.yaml
```

- `depends_on: [login]` automatically inherits the dependency's **runtime variables** and cookies.
- `depends_on: [{id: login, outputs: {token: access_token}}]` passes only the named extracted
  outputs (mapped to the child variable name on the left).
- Multiple dependencies merge strictly in **declared order**, never completion order; later
  dependencies/mappings win conflicts. CLI `--var` overrides are protected from inheritance.
- Every task builds its own variable scopes and cookie jar from deep copies. Sibling chains never
  share mutable variables or cookies; a join merges its dependencies deterministically.
- A failed/skipped/cancelled task causes dependents to be `SKIPPED` with a reason; independent
  tasks keep running. Missing dependencies, duplicate dependency entries and cycles fail before
  execution.
- `--timeout SECONDS` cancels pending tasks and caps in-flight HTTP timeouts; `--fail-fast` cancels
  pending work after the first failure.

Full rules and conflict semantics: [docs/scheduler.md](docs/scheduler.md).

## Secrets

```bash
export APITEST_SECRETS_PASSPHRASE='use-a-strong-passphrase'   # or set *_FILE
uv run apitest secrets init
uv run apitest secrets set API_SECRET
uv run apitest secrets list
uv run apitest secrets delete API_SECRET
```

`secrets.enc` stores a Fernet token; its key is derived from the passphrase with
PBKDF2-HMAC-SHA256 (600,000 iterations, random 16-byte salt). The passphrase is never stored in
config. Precedence for a declared alias: `--secret NAME=VALUE` > declaration source
(`environment` reads the process environment and `.env`; `encrypted` reads `secrets.enc`). Resolved
secrets are automatically registered for redaction and are never printed by CLI commands, logs,
terminal output, JSON or JUnit reports. See [docs/variables.md](docs/variables.md) and
[docs/ci-cd.md](docs/ci-cd.md).

## Reports and exit codes

```bash
uv run apitest run ./example --report json  --output reports/result.json
uv run apitest run ./example --report junit --output reports/junit.xml
```

- The terminal summary (Rich) is always printed.
- `--report json` writes the full structured result plus a summary block; `--report junit` writes
  JUnit XML with `tests/failures/errors/skipped` counts, per-request assertions, durations and
  error details. Defaults when `--output` is omitted: `apitest-report.json` / `apitest-junit.xml`.
- Exit codes: `0` all requests passed; `1` any test/script/HTTP/dependency failure, run timeout,
  cancelled/skipped work, or configuration error; `2` invalid CLI usage.
- HTTP 4xx/5xx responses are data, not transport failures: an explicit `status` assertion (or test
  hook) decides pass/fail. Transport/timeout errors fail the request. A request without assertions
  or test checks passes as long as the exchange succeeded.

## Project layout

```text
apitest/
├── pyproject.toml, uv.lock
├── src/apitest/
│   ├── cli.py, config.py
│   ├── core/         # project loading, variables, secrets, request/response, assertions, results
│   ├── engine/       # DAG validation, scheduler, worker, executor, lifecycle
│   ├── http/         # HTTPX client, transport, retry, cookies, models
│   ├── scripting/    # loader, ctx API, helpers, ctx.crypto facade
│   ├── crypto/       # hash, hmac, rsa, aes, encoding, keys
│   ├── variables/    # manager, resolver, interpolation, environment/.env
│   ├── importers/    # base, bruno, postman, migration report helpers
│   ├── reporting/    # terminal, json, junit
│   └── utils/        # paths/YAML, logging, redaction
├── tests/unit, tests/integration, tests/conftest.py
├── example/          # runnable showcase project
├── examples/ci/      # GitHub Actions / GitLab CI / Jenkins samples
└── docs/
```

## Documentation

- [Architecture](docs/architecture.md)
- [Configuration reference](docs/configuration.md) — native YAML schema (`version: "1"`)
- [CLI reference](docs/cli.md)
- [Variables and secrets](docs/variables.md)
- [Python scripting API](docs/scripting.md)
- [Cryptography toolkit](docs/crypto.md)
- [DAG scheduler and isolation](docs/scheduler.md)
- [Importers: Bruno and Postman](docs/importer.md)
- [CI/CD integration](docs/ci-cd.md)

## Explicit non-goals for v0.1

- No GUI, TUI, web dashboard or interactive request builder.
- No JavaScript runtime (Node.js, Bun, Deno, QuickJS) and no automatic JavaScript-to-Python
  translation. Imported JS is extracted for manual rewriting.
- No HTTP/3, SSE or WebSocket support.
- No SM2/SM3/SM4 in the core (the crypto package is structured for extension modules).
- Declarative assertion expected values are literal configuration values (they are not interpolated
  with `{{variables}}`); compute dynamic expectations in `test(ctx)`.

## Development

```bash
uv sync
uv run pytest
```

The test suite uses only local test servers and does not require internet access.

## License

[MIT](LICENSE)
