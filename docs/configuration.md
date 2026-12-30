# Configuration

All configuration is YAML (`version: "1"`), parsed with duplicate-key rejection and validated into
frozen Pydantic models with `extra="forbid"`. Files are never rewritten. Errors name the file and
field, e.g. `project.yaml: settings.unknown: Extra inputs are not permitted`.

Project, collection and request files require `version: "1"`. Environment files may omit it.
Every configured path resolves relative to the project root (the directory with `project.yaml`)
and must stay inside it; absolute paths are fine only when they point inside the root. Missing
collection/request files are errors. Missing script files or hook functions are errors by default
(checked by `lyra validate` and at runtime); mark a script reference `optional: true` to allow it to
be skipped. Missing upload files fail the request.

## `project.yaml`

```yaml
version: "1"
name: Example API Tests
description: Optional text
infer_dependencies: true       # infer depends_on from {{tasks.<id>.<output>}} references

settings:
  timeout: 30                    # number or {connect, read, write, pool}
  retry:
    attempts: 3                  # 1..100, includes the first try
    delay: 1                     # seconds before the first retry
    backoff: 1.0                 # multiplier per failed attempt (>= 1.0)
    max_delay: null              # optional cap
    retry_statuses: [502, 503]   # HTTP statuses that also trigger a retry
    retry_non_idempotent: false  # POST/PATCH not retried by default
  follow_redirects: true
  verify_tls: true               # bool or CA bundle path
  ignore_ssl_errors: false       # true skips TLS verification (default off)
  proxy: null                    # e.g. "http://proxy.example.test:8080"
  trust_env: false               # false ignores HTTP(S)_PROXY/NO_PROXY/CA env vars
  max_upload_bytes: 104857600    # file upload cap (null disables); per-request override
  workers: 4                     # default --workers (>= 1)
  env_file: .env
  secrets_file: secrets.enc

variables:                       # Global scope
  base_url: https://api.example.com
sensitive_fields: []             # extra field/header/param names to redact and mark sensitive

environments:
  default: development
  directory: environments        # finds <name>.yaml / <name>.yml
  files:                         # explicit mapping wins over directory
    production: config/prod.yaml

collections:
  - name: Authentication
    file: collections/authentication.yaml
```

- `infer_dependencies` (default `true`) adds `depends_on` edges when a request references another
  enabled task's output as `{{tasks.<id>.<output>}}`. References inside request, collection,
  environment and global variable values are traced recursively. Unknown tasks and undeclared
  outputs fail validation; an explicit `depends_on` entry on the same producer is not duplicated.
  Inferred edges expose only the qualified output namespace (`outputs: {}`); cookies, script-read
  variables and runtime-only state are not inferred. Set it to `false` to require explicit
  `depends_on` declarations.
- `timeout` as a number applies to all phases. As a mapping, omitted phases default to
  `connect: 5`, `read: 30`, `write: 30`, `pool: 5`; every value must be `> 0`. A request timeout
  replaces the project timeout.
- A request `retry` replaces the whole retry block. Delay is
  `delay * backoff ** (failed_attempt - 1)`, capped by `max_delay`.
- `verify_tls: false` skips verification; a string points to a CA bundle that must exist.
  `ignore_ssl_errors: true` is an explicit switch for the same behavior (default `false`); it
  cannot be combined with a contradictory `verify_tls` at the same level. Request-level
  `ignore_ssl_errors: false` re-enables verification even when project settings disable it.
- `proxy` goes to HTTPX for HTTP and HTTPS. `trust_env` defaults to `false`, so ambient
  `HTTP_PROXY`/`HTTPS_PROXY`/`NO_PROXY`/CA environment variables are ignored unless explicitly
  enabled; set `trust_env: true` at project (`settings.trust_env`) or request level when proxy/CA
  discovery from the environment is desired.
- `max_upload_bytes` caps the total size of file and multipart file uploads before they are opened;
  uploads are streamed from disk rather than read into memory in one piece. Default 100 MiB.
- `sensitive_fields` declares field/header/parameter/variable/output names to treat as sensitive in
  addition to built-in credential patterns. Declarations may appear in `project.yaml`,
  `environments/*.yaml`, collections and requests; declared values are registered with the shared
  redactor and masked in logs, exceptions and reports.

### Dotenv and environment layers

`settings.env_file` (default `.env`) is loaded if present. Supported syntax: `KEY=VALUE`, optional
`export`, single or double quotes, empty values, `#` comments and trailing comments, plus `\n`,
`\r`, `\t`, `\"`, `\\` escapes in double quotes.

If the selected environment has an `env_file`, that file must exist and overrides base `.env`
keys.

The environment scope is assembled lowest to highest:

1. base `.env`
2. environment-specific `env_file`
3. `inject_env` from the process environment
4. environment YAML `variables`
5. resolved secret aliases and CLI `--secret` names (always sensitive)

Process variables aren't copied wholesale: list the ones you want in `inject_env`, or declare a
secret so the value is marked sensitive.

## Environment file

```yaml
version: "1"            # optional
name: development       # required, matches the requested name / file stem
description: optional

variables:
  base_url: https://dev.example.com

inject_env:             # copy same-named OS variables
  - BUILD_NUMBER
  # mapping form: local name -> OS variable
  # ci_commit: GIT_COMMIT

secrets:
  api_secret:
    source: environment   # or "encrypted"
    key: API_SECRET       # OS/.env variable, or secret name in secrets.enc
  db_password:
    source: encrypted
    key: DB_PASSWORD
sensitive_fields: [session_blob]
```

- Selection uses `--env`, else `environments.default`. With neither, no environment loads.
- Names match `[A-Za-z0-9_.-]+`. `environments.files[name]` beats `<directory>/<name>.yaml`, then
  `.yml`.
- `source: environment` reads the process environment first, then the dotenv map. A missing
  variable fails the run before any request runs.
- `source: encrypted` reads `settings.secrets_file` with `LYRA_SECRETS_PASSPHRASE` or
  `LYRA_SECRETS_PASSPHRASE_FILE`; `run` never prompts. Missing passphrase, file or secret fails
  the run.
- Resolved aliases are sensitive and available through `{{alias}}`, `ctx.vars.get`,
  `ctx.env.get` and `ctx.env.get_secret`. They override same-named environment variables; CLI
  `--var` and request variables still outrank them.

## Collection file

```yaml
version: "1"
name: Authentication
tags: [api]                 # added to every request
variables:                  # Collection scope
  tenant: demo
requests:
  - id: login               # globally unique task ID
    file: requests/login.yaml
    tags: [smoke]
    enabled: true
    depends_on:
      - setup               # automatic runtime/cookie inheritance
      - id: seed            # explicit mapping: child <- source
        outputs:
          token: access_token
```

Paths resolve from the project root, not the collection directory. Entry `id` is the DAG and report
ID. Effective tags are request tags + collection tags + entry tags, lowercased and de-duplicated.
Environment selection (`-e/--env`) is independent from tags: it chooses configuration, variables
and secrets, while tags filter which requests run. Duplicate task IDs, duplicate dependencies,
unknown dependencies and cycles are errors.
`enabled: false` removes an entry from the graph, so depending on it is an unknown-dependency error.

## Request file

```yaml
version: "1"
id: login
name: Login
tags: [smoke, authentication]
variables: {device: web}    # Request scope, highest priority

request:
  method: POST              # GET POST PUT PATCH DELETE HEAD OPTIONS
  url: "{{base_url}}/api/login"
  params:
    debug: true             # scalar or list; null omitted
    tag: [a, b]             # repeated query parameter
  headers: {Content-Type: application/json}
  body: {username: "{{username}}", password: "{{password}}"}
  auth: {type: bearer, token: "{{auth_token}}"}
  timeout: {connect: 5, read: 30}
  retry: {attempts: 3, delay: 1, retry_statuses: [502, 503]}
  follow_redirects: true
  verify_tls: true
  ignore_ssl_errors: false  # true skips TLS verification for this request
  proxy: null
  trust_env: false          # inherits settings.trust_env unless set
  max_upload_bytes: 10485760
  cookies: {preset: value}  # this request only, not added to the chain jar

scripts:                    # missing files/hooks are errors unless optional: true
  pre_request: scripts/login.py
  post_response: scripts/login.py
  test: scripts/login.py
  # optional reference form:
  # post_response: {path: scripts/optional.py, optional: true}
allow_no_assertions: false  # require at least one assertion or test hook by default
sensitive_fields: [custom_field]

assertions:
  - status: 200
  - json: {path: code, equals: 0}
  - json: {path: data.id, exists: true}
  - header: {name: Content-Type, contains: application/json}
  - response_time: {less_than: 1000}

extract:
  access_token: "$.data.access_token"
```

### Bodies

Exactly one payload kind is allowed. A bare mapping, list or scalar is JSON. Use explicit `json:`
when a JSON object has keys like `form` or `file`, or when sending a JSON list/scalar.

```yaml
body: {json: {form: "json, not form"}, content_type: application/vnd.api+json}
body: {form: {field: value, repeated: [a, b]}}
body:
  multipart:
    title: hello
    tags: [x, y]
    attachment: {file: fixtures/sample.txt, filename: renamed.txt, content_type: text/plain}
    attachments:                    # list values create repeated parts
      - {file: fixtures/a.txt}
      - {file: fixtures/b.txt, filename: b.txt}
body: {raw: "plain text {{variable}}", content_type: text/plain}
body: {file: fixtures/blob.bin, content_type: application/octet-stream}
```

- Default `Content-Type` is added when absent: JSON `application/json`, form
  `application/x-www-form-urlencoded`, raw `content_type` or `text/plain`, file `content_type` or
  the guessed type or `application/octet-stream`. Multipart drops any user `Content-Type` so HTTPX
  can set the boundary.
- `raw` must be a string. Bare scalar bodies are JSON-encoded (`"x"` stays a JSON string).
- JSON is UTF-8 with `ensure_ascii=False`. Multipart and file paths are opened at send time and
  must stay inside the project root. Files are streamed from disk in chunks and total upload size
  is checked against `max_upload_bytes`; files are re-opened for each retry attempt.

### Auth

```yaml
auth: {type: basic, username: "{{username}}", password: "{{password}}"}
auth: {type: bearer, token: "{{tasks.login.access_token}}"}
auth: {type: api_key, key: X-API-Key, value: "{{api_key}}", in: header}  # or in: query
auth: {type: custom, headers: {X-Signature: "{{signature}}"}, params: {auth_param: value}}
```

Auth is applied while building the request, before `pre_request`, and overrides same-named headers
or params. Credentials and generated `Authorization` headers are sensitive. An `auth` block wins
over a manually configured `Authorization` header; use `custom` auth or change the header in
`pre_request` if you need full control.

### Assertions

Each item is exactly one of `status`, `json`, `header` or `response_time`; `json` and `header` take
exactly one operator.

| Assertion | Behavior |
|---|---|
| `status: 200` | Exact status (100-599) |
| `json: {path, equals: v}` | Path exists and equals `v` (bool and number differ; numbers compare numerically; containers recursively) |
| `json: {path, not_equals: v}` | Path exists and differs |
| `json: {path, exists: true\|false}` | Presence; `exists: true` passes for `null` |
| `json: {path, contains: v}` | String contains substring, list contains element, object contains key |
| `json: {path, matches: regex}` | String matches via `re.search` |
| `json: {path, in: [...]}` | Value is in list |
| `json: {path, gt/gte/lt/lte: n}` | Numbers only (not booleans) |
| `json: {path, type: string\|number\|boolean\|array\|object\|null}` | JSON type check |
| `header: {name, equals/not_equals: v}` | Case-insensitive lookup, exact compare |
| `header: {name, exists: true\|false}` | Presence |
| `header: {name, contains: v}` | Contains substring |
| `header: {name, matches: regex}` | Regex search |
| `header: {name, in: [...]}` | Value in list |
| `response_time: {less_than: ms}` / `{greater_than: ms}` / both | Last attempt in milliseconds, both strict |

- `response_time` measures the final HTTP attempt only. Task reports separately record end-to-end
  `duration_ms`, retry-inclusive `request_duration_ms`, and final-attempt `response_time_ms`.
- Paths: `$`, `$.data.id`, `data.items[0].name`, `data.items[-1]`, `$['odd.key']`,
  `data["key"]`. Empty or `$` is the whole body.
- Missing paths fail everything except `exists: false`; `not_equals` needs the path to exist. Wrong
  JSON types fail. Non-JSON bodies fail `json` assertions with `Response body is not valid JSON`.
- Expected values are static and not interpolated. Use `test(ctx)` for computed checks.
- Declarative assertions run after `test(ctx)` and don't raise on mismatch. A task passes only with
  no errors and all assertions passing. A request with no declarative assertions and no `test` hook
  fails with a `NoAssertionsError` (`assertion`, phase `assertions`) rather than passing by default;
  set `allow_no_assertions: true` on the request to opt out explicitly.

### Extraction

`extract` maps a runtime variable name to an expression evaluated after `post_response` and before
`test(ctx)`:

| Expression | Result |
|---|---|
| `status` | HTTP status code |
| `text` | Body as text |
| `json` | Whole parsed JSON body |
| `header:<name>` | Header value (case-insensitive); missing fails |
| `cookie:<name>` | Cookie from the task's jar; missing fails |
| `json:<path>` | JSON path, e.g. `json:$.data.id` |
| anything else | JSON path, e.g. `$.data.access_token`, `data.id`, `items[0].id` |

Values go to the task's runtime scope and its outputs for `{{tasks.<id>.<output>}}` references
and explicit DAG mappings. Sensitive-looking names
(`token`, `password`, `secret`, `api_key`, ...) are marked sensitive and redacted, and pass that
marking to dependents. A missing path/header/cookie or bad JSON records an extraction error (task
fails) while remaining entries still run.

## Validation

Duplicate YAML keys report line and column; unknown fields and wrong types report file and field
path; `matches` regexes compile during validation. `lyra validate PATH` also checks every
environment file, that every referenced script path stays inside the project and loads, that the
named hook exists/callable (unless the reference is `optional: true`), and the dependency graph.
