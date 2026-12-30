# Configuration reference (native YAML, `version: "1"`)

YAML is the only native request/project configuration format. Files are parsed with PyYAML's safe
loader plus duplicate-key rejection, validated into frozen Pydantic models with `extra="forbid"`,
and never rewritten by the framework. Unknown fields produce an error with the file and field path
(for example `project.yaml: settings.unknown: Extra inputs are not permitted`).

Project/collection/request documents require `version: "1"`. Environment documents may omit
`version` (it defaults to `"1"`); any other version is rejected.

All configured file paths are resolved **relative to the project root** (the directory containing
`project.yaml`) and must stay inside it. Absolute paths are accepted only if they resolve inside the
project root. Escaping paths raise `PathEscapeError`. Missing collection/request files are errors;
missing script files are skipped at runtime by design; missing file-upload paths fail the request
with an HTTP/build error.

## `project.yaml`

```yaml
version: "1"                     # required, must be the string "1"
name: Example API Tests          # required
description: Optional text

settings:
  timeout: 30                    # number (>0) OR object {connect, read, write, pool}
  retry:
    attempts: 3                  # 1..100; total attempts including the first
    delay: 1                     # seconds before the first retry (>=0)
    backoff: 1.0                 # multiplier per failed attempt (>=1.0)
    max_delay: null              # optional cap in seconds
    retry_statuses: [502, 503]   # optional HTTP statuses that trigger transport retries
    retry_non_idempotent: false  # default: POST/PATCH are not retried
  follow_redirects: true
  verify_tls: true               # bool OR path string to a CA bundle (relative to project root)
  proxy: null                    # e.g. "http://proxy.example.test:8080"
  workers: 4                     # default maximum concurrent requests (>=1)
  env_file: .env                 # base .env file; optional, ignored if absent
  secrets_file: secrets.enc      # encrypted secrets store path relative to root

variables:                       # Global scope
  base_url: https://api.example.com

environments:
  default: development           # optional; used when --env/-e is omitted
  directory: environments        # where <name>.yaml / <name>.yml files are discovered
  files:                         # optional explicit name -> file mapping (takes precedence)
    production: config/prod.yaml

collections:                     # ordered; names must be unique
  - name: Authentication
    file: collections/authentication.yaml
```

### `settings` details

- `timeout`: a number applies to connect/read/write/pool. An object may set any of `connect`,
  `read`, `write`, `pool`; omitted fields default to `connect: 5`, `read: 30`, `write: 30`,
  `pool: 5`. All values must be `> 0`. A request `timeout` replaces the project-level timeout.
- `retry`: a request `retry` replaces the whole project-level retry block. `attempts` counts the
  first try (1 = no retry). Delays are `delay * backoff ** (failed_attempt - 1)`, capped by
  `max_delay`.
- `verify_tls`: `false` disables verification; a string points to a CA bundle file that must exist.
- `proxy`: passed to HTTPX for both HTTP and HTTPS. Ambient `NO_PROXY`/trust-env behavior still
  applies.
- `workers`: default for `--workers`; also validated by the config schema.

### `.env` and environment loading

1. `settings.env_file` (default `.env`) is parsed if it exists. Supported syntax: `KEY=VALUE`,
   optional `export`, single/double quotes, empty values, `#` comments and inline comments after
   unquoted/quoted values, `\n`, `\r`, `\t`, `\"`, `\\` escapes in double quotes.
2. If the selected environment sets `env_file`, that file **must exist** and overrides keys from the
   base `.env`.
3. Environment layer values are assembled lowest to highest, then exposed in the `environment`
   scope (also accessible via `ctx.env.get(...)`):
   - base `.env` entries
   - environment-specific `env_file` entries
   - environment `inject_env` entries copied from the OS process environment
   - environment YAML `variables`
   - resolved secret aliases and CLI `--secret` names (always marked sensitive)
4. OS environment variables are **not** injected wholesale. Use `inject_env` to copy selected names,
   or `secrets` declarations with `source: environment`.

## Environment file

```yaml
version: "1"            # optional, defaults to "1"
name: development       # required; must match the requested environment name / file stem
description: optional

variables:
  base_url: https://dev.example.com
  username: test_user

inject_env:             # list form: copy same-named OS variables
  - BUILD_NUMBER
  # or mapping form: local variable name -> OS variable name
  # ci_commit: GIT_COMMIT

secrets:
  api_secret:           # alias visible as {{api_secret}} and ctx.env.get_secret("api_secret")
    source: environment # "environment" (default lookup below) or "encrypted" (secrets.enc)
    key: API_SECRET     # OS/.env variable name (environment) or secret name in secrets.enc
  db_password:
    source: encrypted
    key: DB_PASSWORD
```

- Environment lookup: selected with `--env`, otherwise `environments.default`; if neither is set, no
  environment file is loaded (`.env`/inject/secret layers are still empty).
- Environment names must match `[A-Za-z0-9_.-]+`; `environments.files[name]` wins over
  `<directory>/<name>.yaml` (then `.yml`).
- `secrets.<alias>.source: environment`: `key or alias` is read from the OS process environment
  first, then from the effective dotenv map (base `.env` + env-specific file). Missing variables
  fail the run before any request executes.
- `secrets.<alias>.source: encrypted`: `key or alias` is read from `settings.secrets_file` using
  the passphrase from `APITEST_SECRETS_PASSPHRASE`/`APITEST_SECRETS_PASSPHRASE_FILE` (never
  prompted during `run`). Missing passphrase/file/secret fails clearly.
- Every resolved secret alias is added to the environment scope as a **sensitive** variable, so
  `{{api_secret}}`, `ctx.vars.get("api_secret")`, `ctx.env.get("api_secret")` and
  `ctx.env.get_secret("api_secret")` all work. If an environment YAML variable has the same name as
  a secret alias, the secret wins. CLI `--var` (runtime) and request variables still outrank it.

## Collection file

```yaml
version: "1"
name: Authentication
description: optional
tags: [api]                 # added to every request in this collection
variables:                  # Collection scope
  tenant: demo
requests:
  - id: login               # globally unique task id ([A-Za-z_][A-Za-z0-9_.-]*)
    file: requests/login.yaml
    tags: [smoke]           # collection-entry tags
    enabled: true           # false removes the task entirely
    depends_on:
      - setup               # string form: automatic runtime/cookie inheritance
      - id: seed            # object form: explicit output mapping (child <- source)
        outputs:
          token: access_token
```

- File paths are relative to the project root, not the collection file.
- The `id` in the collection entry is the DAG task ID (and report ID); the `id` inside the request
  YAML is the request's own identifier. Use the same value by convention.
- Effective tags = request `tags` + collection `tags` + entry `tags`, lowercased and de-duplicated.
- Duplicate task IDs across the project, duplicate request IDs within a collection, duplicate
  dependency entries, unknown dependencies and cycles are configuration errors.
- Disabled entries are skipped and are not part of the DAG (another task depending on a disabled ID
  fails validation as an unknown dependency).

## Request file

```yaml
version: "1"
id: login
name: Login
description: optional
tags: [smoke, authentication]

variables:                  # Request scope (highest variable priority)
  device: web

request:
  method: POST              # GET, POST, PUT, PATCH, DELETE, HEAD, OPTIONS (case-insensitive)
  url: "{{base_url}}/api/login"
  params:
    debug: true             # scalar or list of scalars; null values are omitted
    tag: [a, b]             # repeated query parameters
  headers:
    Content-Type: application/json
  body:                     # see "Request bodies"
    username: "{{username}}"
    password: "{{password}}"
  auth:                     # see "Authentication"
    type: bearer
    token: "{{access_token}}"
  timeout:                  # number or {connect, read, write, pool}
    connect: 5
    read: 30
  retry:                    # replaces project-level retry policy
    attempts: 3
    delay: 1
    retry_statuses: [502, 503]
  follow_redirects: true    # optional override of project setting
  verify_tls: true          # optional bool or CA bundle path
  proxy: null               # optional override
  cookies:
    preset: value           # sent with this request only (not persisted to the chain jar)

scripts:                    # optional; paths relative to project root; missing files/hooks skip
  pre_request: scripts/login.py
  post_response: scripts/login.py
  test: scripts/login.py

assertions:                 # evaluated after test(ctx)
  - status: 200
  - json:
      path: code
      equals: 0
  - json:
      path: data.id
      exists: true
  - header:
      name: Content-Type
      contains: application/json
  - response_time:
      less_than: 1000

extract:                    # after post_response, before test(ctx)
  access_token: "$.data.access_token"
```

### Request bodies

Exactly one payload kind is allowed. A bare mapping/list/scalar is shorthand for a JSON body. To
avoid ambiguity for a JSON object whose top-level keys collide with the tagged field names, write it
explicitly under `json:`.

```yaml
# Shorthand JSON
body:
  username: "{{username}}"
  tags: [a, b]

# Explicit JSON (also works for lists/scalars and avoids key collisions)
body:
  json: {form: "this is JSON, not a form body"}
  content_type: application/vnd.api+json   # optional override of default application/json

# application/x-www-form-urlencoded
body:
  form:
    field: value
    repeated: [a, b]

# multipart/form-data (boundary generated automatically)
body:
  multipart:
    title: hello
    tags: [x, y]
    attachment:
      file: fixtures/sample.txt     # path relative to project root
      filename: renamed.txt         # optional
      content_type: text/plain      # optional (guessed from filename otherwise)
    attachments:                    # list values produce repeated parts
      - {file: fixtures/a.txt}
      - {file: fixtures/b.txt, filename: b.txt}

# Raw text
body:
  raw: "plain text {{variable}}"
  content_type: text/plain          # default text/plain

# Raw binary upload from a project file
body:
  file: fixtures/blob.bin
  content_type: application/octet-stream
```

- Default `Content-Type` headers are added when absent: JSON `application/json`, form
  `application/x-www-form-urlencoded`, raw `content_type` or `text/plain`, file `content_type` or
  guessed from filename or `application/octet-stream`. Multipart removes any user `Content-Type` so
  HTTPX can generate the boundary.
- Raw `body` must be a string. Shortcut scalar bodies are JSON-encoded (strings become JSON strings).
- JSON bodies are serialized with UTF-8 and `ensure_ascii=False`.
- Multipart and file paths are read at send time from inside the project root only.

### Authentication

```yaml
auth: {type: basic, username: "{{username}}", password: "{{password}}"}
auth: {type: bearer, token: "{{access_token}}"}
auth: {type: api_key, key: X-API-Key, value: "{{api_key}}", in: header}  # or in: query
auth:
  type: custom
  headers: {X-Signature: "{{signature}}"}
  params: {auth_param: value}
```

Auth is applied while rendering the runtime request (before `pre_request`), so scripts see and may
override the resulting headers/parameters. Configured auth values override same-named headers/params.
Passwords, tokens, API key values, custom auth values and generated `Authorization` headers are
registered as sensitive for redaction. If both a custom `Authorization` header and an `auth` block
are configured, the `auth` block wins; use `custom` auth or modify the header in `pre_request` when
you need full control.

### Assertions

Each list item is exactly one of `status`, `json`, `header` or `response_time`. A `json`/`header`
assertion specifies exactly one operator.

| Assertion | Semantics |
|---|---|
| `status: 200` | Response status equals the integer (100–599) |
| `json: {path: ..., equals: value}` | Path exists and JSON value equals `value` (strict bool vs number; numbers compare numerically; dict/list recursively) |
| `json: {path: ..., not_equals: value}` | Path exists and is not equal |
| `json: {path: ..., exists: true\|false}` | Key/element presence; `exists: true` passes even when the value is `null` |
| `json: {path: ..., contains: value}` | String contains a string; list contains an equal element; object contains a key |
| `json: {path: ..., matches: regex}` | String value matches the Python regex via `re.search` |
| `json: {path: ..., in: [..]}` | Value equals one of the listed values |
| `json: {path: ..., gt/gte/lt/lte: n}` | Actual and expected are numbers (not booleans) and compare accordingly |
| `json: {path: ..., type: string\|number\|boolean\|array\|object\|null}` | JSON type check; booleans are not numbers |
| `header: {name: X, equals/not_equals: v}` | Case-insensitive header lookup; exact string comparison |
| `header: {name: X, exists: true\|false}` | Header presence |
| `header: {name: X, contains: v}` | Header value contains string `v` |
| `header: {name: X, matches: regex}` | Regex search over the header value |
| `header: {name: X, in: [..]}` | Header value is in the list |
| `response_time: {less_than: ms}` / `{greater_than: ms}` / both | Compare last-attempt elapsed time in milliseconds (`less_than` is strict, `greater_than` is strict) |

- `path` supports dot/bracket JSON paths: `$`, `$.data.id`, `data.items[0].name`,
  `data.items[-1]`, `$['odd.key']`, `data["key"]`. Empty path or `$` means the whole body.
- Missing paths fail every operator except `exists: false`; `not_equals` also requires the path to
  exist. Operators on the wrong JSON type fail.
- A non-JSON response fails `json` assertions with `Response body is not valid JSON`.
- Expected values are **static** YAML values and are not variable-interpolated. Use `test(ctx)` for
  dynamic expectations.
- Declarative assertions always run after `test(ctx)` and never raise on mismatch; every result is
  recorded. A request passes only when it has no errors and every assertion passed.

### Extraction

`extract` maps a runtime variable name to an expression evaluated against the response after
`post_response` and before `test(ctx)`:

| Expression | Result |
|---|---|
| `status` | HTTP status code |
| `text` | Response body decoded as text |
| `json` | Entire parsed JSON body |
| `header:<name>` | Header value (case-insensitive); missing header fails extraction |
| `cookie:<name>` | Cookie value from the request's cookie jar; missing cookie fails extraction |
| `json:<path>` | JSON path value, e.g. `json:$.data.id` |
| anything else | JSON path value (e.g. `$.data.access_token`, `data.id`, `items[0].id`) |

Extracted values are written to the task's Runtime scope and to its `outputs` for explicit DAG
mappings. Names that look sensitive (`token`, `password`, `secret`, `api_key`, etc.) are marked
sensitive, registered for redaction and propagate sensitivity to dependents. A missing path/header/
cookie or invalid JSON records an extraction error (the task fails) while remaining extract entries
still run.

## Validation and errors

- Duplicate YAML keys in any file are errors with line/column information.
- Unknown fields and wrong types are reported with the file path and full field location.
- Regexes in `matches` are compiled during schema validation.
- `apitest validate PATH` checks schemas, all environment files, script path containment and the DAG.
- Frozen models mean original YAML is never modified; runtime state exists only in per-task managers.
