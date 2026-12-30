# lyra

[English](README.md) | [简体中文](README.zh-CN.md)

`lyra` runs HTTP API tests described in YAML, with plain Python for anything dynamic. It's a
single CLI tool built around YAML and Python.

## Quick start

You need Python 3.12+ and [uv](https://docs.astral.sh/uv/).

```bash
uv sync

uv run lyra --help
uv run lyra validate ./example
uv run lyra list ./example
uv run lyra run ./example --workers 10 --report junit --output reports/junit.xml
```

The bundled `example/` project calls `httpbin.org`, so running it needs network access. The test
suite spins up a local server and works offline.

To start a new project or run one request file on its own:

```bash
uv run lyra init ./my-api-tests --name "My API Tests"
uv run lyra run example/requests/health.yaml
```

## Commands

| Command | What it does |
|---|---|
| `lyra init [DIR] [--name NAME]` | Create a starter project |
| `lyra validate PATH [-e ENV]` | Check config, files, environments and dependencies |
| `lyra list PATH [--mode MODE] [--include-tags A,B] [--exclude-tags C,D]` | List requests, tags and dependencies |
| `lyra run PATH ...` | Run a project or a single request YAML |
| `lyra import bruno SRC -o OUT` | Convert a Bruno collection (`bruno.json` or OpenCollection YAML) |
| `lyra import opencollection SRC -o OUT` | Convert a Bruno OpenCollection (YAML) collection |
| `lyra import postman COLLECTION -o OUT [-e ENV.json ...]` | Convert a Postman v2.1 collection |
| `lyra secrets init\|set\|list\|delete` | Manage `secrets.enc` |

Common run flags:

```bash
uv run lyra run ./api-project \
  --env production \
  --mode smoke \
  --workers 10 \
  --var base_url=https://api.example.com \
  --report junit --output reports/junit.xml
```

Modes are just tag filters: `smoke` picks `smoke`, `regression` picks `regression`,
`integration` picks `integration`, and `full` picks everything. `--include-tags` (alias `--tags`)
requires every listed tag to be present, while `--exclude-tags` removes any request carrying a
listed tag and drops dependents that require an excluded dependency. Both accept comma-separated
values or repeated flags. Environment selection (`--env`) is independent from tag filtering. Exit
code `0` means everything passed, `1` means a test or config failure, and `2` means bad CLI usage.
All options are in [docs/cli.md](docs/cli.md).

## A small project

```yaml
# project.yaml
version: "1"
name: Example API Tests
settings:
  timeout: 30
  retry: {attempts: 3, delay: 1}
  ignore_ssl_errors: false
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
secrets:
  api_secret: {source: environment, key: API_SECRET}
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
  headers: {Content-Type: application/json}
  body: {username: "{{username}}", password: "{{api_secret}}"}
scripts:
  pre_request: scripts/login.py
  test: scripts/login.py
assertions:
  - status: 200
  - json: {path: code, equals: 0}
extract:
  access_token: "$.data.access_token"
```

Paths are resolved from the project root, and nothing outside that root is allowed. Configs are
strict: unknown fields, duplicate YAML keys and bad values are rejected with the file and field
named. `settings.ignore_ssl_errors` (default `false`) skips TLS certificate verification when set
to `true`; it can also be set per request or replaced by `verify_tls` with a CA bundle path. See
[docs/configuration.md](docs/configuration.md) for the full schema.

## Hooks

```python
# scripts/login.py
from scripts.signing import build_signature   # ordinary Python imports work


def pre_request(ctx):
    ctx.request.set_header("X-Signature", build_signature(ctx))


def post_response(ctx):
    ctx.vars.set("request_id", ctx.response.headers.get("X-Request-Id", ""))


def test(ctx):
    assert ctx.response.status == 200
    assert ctx.response.json()["code"] == 0
```

Each request goes through:

```text
resolve variables -> pre_request -> send -> post_response -> extract -> test -> assertions
```

If `pre_request` raises, no HTTP request is sent. An error in `post_response` is recorded but the
rest of the steps still run. `AssertionError` inside `test` counts as a failed assertion; any other
exception is a script error. Script errors don't trigger HTTP retries. Missing script files or hooks
are errors by default (validated by `lyra validate` and at runtime); mark a reference with
`optional: true` to allow skipping. A request must evaluate at least one assertion (including a
`test` hook) to pass; set `allow_no_assertions: true` to opt out explicitly.

Hooks get `ctx.request`, read-only `ctx.response`, `ctx.vars`, `ctx.env`, `ctx.crypto`,
`ctx.logger`, `ctx.config` and `ctx.data`. The full API is in [docs/scripting.md](docs/scripting.md).

## Dependencies, secrets and reports

```yaml
requests:
  - id: login
    file: requests/login.yaml
  - id: get_user
    file: requests/get_user.yaml
  - id: health
    file: requests/health.yaml
```

Reference another task's extracted output with `{{tasks.<id>.<output>}}`, for example
`Authorization: "Bearer {{tasks.login.access_token}}"`. References are also traced through
request, collection, environment and global variable values, and with `infer_dependencies: true`
(the default) they add the matching `depends_on` edge automatically. Unknown tasks or undeclared
outputs fail validation. Set `infer_dependencies: false` in `project.yaml` to require explicit
`depends_on` edges.

A task with `depends_on: [login]` inherits the dependency's runtime variables and cookies; dependency
outputs are always available under `tasks.<id>.<output>`. The optional `outputs` mapping
(`outputs: {token: access_token}`) still maps extracted values to plain child variables. When
several dependencies set the same variable, the last one listed in the config wins (not the last
one to finish), and CLI `--var` values are never overwritten. Every task gets its own variables,
cookies, HTTP client and `ctx.data`. If a dependency fails, its dependents are skipped while
unrelated tasks keep going.
`--timeout` is a soft deadline: it cancels pending work and caps in-flight HTTP waits, but cannot
interrupt synchronous Python hooks (use a CI/container timeout as a hard guard); `--fail-fast`
cancels pending work after the first failure.

`--report` writes `json`, `junit` or `html` in addition to the terminal summary. The HTML report is
a self-contained XHTML file built with tables and inline CSS, so it renders in browsers and Outlook.
Without `--output` it goes to `lyra-report.json`, `lyra-junit.xml` or `lyra-report.html`.

Secrets live in `secrets.enc` in the project root, encrypted with a key derived from a passphrase
(PBKDF2-HMAC-SHA256 + Fernet). The passphrase itself is never stored.

```bash
export LYRA_SECRETS_PASSPHRASE='use-a-strong-passphrase'
uv run lyra secrets init
uv run lyra secrets set API_SECRET
uv run lyra secrets list
```

Resolved secrets, auth credentials, cookies, sensitive-looking fields and fields declared with
`sensitive_fields` are redacted in logs, terminal output and all report formats; call
`ctx.mark_sensitive(value)` for values a hook loads itself. More on variables and secrets in
[docs/variables.md](docs/variables.md); scheduling details are in [docs/scheduler.md](docs/scheduler.md).

## Docs

- [Architecture](docs/architecture.md)
- [Configuration](docs/configuration.md)
- [CLI](docs/cli.md)
- [Variables & secrets](docs/variables.md)
- [Scripting API](docs/scripting.md)
- [Cryptography](docs/crypto.md)
- [DAG scheduler](docs/scheduler.md)
- [Importers](docs/importer.md)
- [CI/CD](docs/ci-cd.md)

## Development

```bash
uv sync --frozen
uv run pytest
uv build
```

## License

[MIT](LICENSE)
