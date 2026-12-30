# Variables and secrets

## Scopes

Requests render against five scopes, highest priority first:

```text
request > runtime > collection > environment > global
```

| Scope | Sources |
|---|---|
| Request | `variables:` in the request YAML; writes with `scope="request"` |
| Runtime | CLI `--var`, script writes, DAG inheritance, mapped and qualified `tasks.<id>.<output>` outputs, `extract` results |
| Collection | `variables:` in the collection YAML; writes with `scope="collection"` |
| Environment | `.env`, environment `env_file`, `inject_env`, environment YAML `variables`, resolved secrets, CLI `--secret` names |
| Global | `variables:` in `project.yaml`; writes with `scope="global"` |

`ctx.vars.origin(name)` returns the winning origin label (`cli`, `script`, `environment:yaml`,
`dep:login`, and so on), `ctx.vars.scope_of(name)` its scope, and `ctx.vars.describe()` metadata
rows with no values.

Reading and writing are separate. `ctx.vars.get` and interpolation search all scopes. Writes go to
Runtime by default: `ctx.vars.set("x", value)`. Pass
`scope="request"|"runtime"|"collection"|"environment"|"global"` to target one scope; it never falls
back. `ctx.vars.delete(name)` removes from Runtime unless `scope=` is given. Writing to a shadowed
lower scope changes nothing until the higher value is gone.

```python
value = ctx.vars.get("token")
ctx.vars.set("token", "new")
ctx.vars.set("token", "override", scope="request")
ctx.vars.delete("token")
```

`ctx.env` is the narrower environment accessor:

```python
ctx.env.get("base_url")            # environment scope only
ctx.env.get_secret("api_secret")   # resolved secret, never logged
ctx.env.has("base_url")
ctx.env.names()
```

## Interpolation

Syntax is `{{ name }}`, with names matching `[A-Za-z_][A-Za-z0-9_.-]*`. Whitespace inside braces is
allowed. Names starting with `tasks.` are reserved for qualified task-output references
(`{{tasks.<task_id>.<output>}}`); they resolve from the `tasks.<id>.<output>` runtime entries
supplied by DAG dependencies, not from static scopes. Configuring a variable with the `tasks.`
prefix is rejected at load time.

Interpolation applies to the URL, params, headers, cookies, body (recursively), auth fields and
variable values. Declarative assertion values and values assigned by scripts are not interpolated.

If a string is exactly one placeholder, the native value is returned: numbers stay numbers,
booleans stay booleans, lists/dicts stay containers, `null` becomes `None`. Inside a larger string,
values become text: `None` -> `""`, booleans -> `true`/`false`, containers -> JSON, bytes -> UTF-8
text.

```yaml
variables:
  host: https://api.example.test
  base_url: "{{host}}/v1"
  port: 8443
  login_url: "{{base_url}}/login"   # https://api.example.test/v1/login

request:
  url: "{{login_url}}"
  params:
    port: "{{port}}"                  # native 8443, serialized as query text
    note: "port={{port}}&host={{host}}"
```

Scripts see already-rendered request objects. `ctx.request.set_json({"n": "{{count}}"})` sends the
literal string `"{{count}}"`; use `ctx.vars.get("count")` for the value.

Resolution is recursive across scopes. Cycles raise `VariableCycleError` with the chain (e.g.
`a -> b -> a`), nesting deeper than 30 raises `VariableError`, and missing names raise
`UndefinedVariableError`. These happen before `pre_request` and fail the task with category
`variable` without sending HTTP.

## Environment sources

The environment scope is built lowest to highest:

1. Base `.env` from `settings.env_file` (default `.env`), if it exists.
2. Environment-specific `env_file` from the selected environment YAML (must exist). It overrides
   base `.env` keys, including for secret lookups.
3. `inject_env` copied from the process environment:
   ```yaml
   inject_env: [BUILD_NUMBER, GIT_COMMIT]
   inject_env: {ci_commit: GIT_COMMIT}
   ```
   Names missing from the process environment are skipped.
4. Environment YAML `variables`.
5. Resolved secret aliases and CLI `--secret` names, marked sensitive.

The process environment is never imported wholesale. `.env` supports `KEY=VALUE`, optional
`export`, single and double quotes (`\n`, `\r`, `\t`, `\"`, `\\` escapes in double quotes), empty
values and `#` comments. Multi-line unquoted values and shell substitution are not supported.

## Sensitive values and redaction

A variable is sensitive when it is:

- a secret alias, a CLI `--secret`, or a value used in auth config;
- named like a credential (`authorization`, `cookie`, `password`, `passwd`, `pwd`, `secret`,
  `token`, `api_key`, `access_key`, `private_key`, `client_secret`, `credential`, `x-api-key`,
  `session_id`; names like `token_count`, `max_tokens` and `token_type` are excluded);
- declared in `sensitive_fields` in `project.yaml`, an environment, a collection or a request
  (case-insensitive field/header/parameter/variable/output names);
- written with `ctx.vars.set` under such a name;
- extracted under such a name;
- resolved from a value that references a sensitive variable.

Sensitive values are registered with the run redactor when resolved. Redaction applies to logs
(including formatted arguments and exception text) and to terminal, JSON, JUnit and HTML reports,
matching registered text and masking credential-like or declared keys, headers, query params and
assertion targets. Even values embedded in a larger string, such as `Bearer <token>`, are registered.
For unknown values loaded by a custom hook, call `ctx.mark_sensitive(value)`; otherwise values the
framework never sees as a resolved field cannot be recognized automatically.

Secret CLI commands never print values, `secrets.enc` contains no plaintext, and extracted values
don't appear in reports.

## DAG propagation

Only three things cross DAG edges:

1. Runtime variables from the finished dependency.
2. Cookie jar snapshots.
3. Extracted outputs, through qualified `tasks.<id>.<output>` references or explicit `outputs`
   mappings.

Request, collection, environment and global scopes are not passed along; each task copies them from
the project config. Secrets are shared read-only and exposed as environment variables. A secret
copied by a script into a runtime variable stays in that task unless a dependent inherits it.

`depends_on: [login]` deep-copies all runtime entries from `login` with origin `dep:<id>`, including
extracted values and anything `login` inherited. Cookies seed the child's jar. Every dependency
edge also exposes extracted outputs under the qualified runtime namespace `tasks.<id>.<output>`,
where `{{tasks.login.access_token}}` and explicit mappings can read them.

```yaml
depends_on:
  - id: login
    outputs:
      token: access_token
```

With `outputs`, only the listed mappings are copied: child variable `token` gets `login`'s extracted
output `access_token`. The source must be an extracted output, not an arbitrary runtime variable
set by a hook. Missing outputs raise `DependencyOutputError` and fail the task before HTTP. Cookies
still flow. Sensitivity is preserved for sensitive output names and sensitive child names.

Multiple dependencies merge in the order written in `depends_on`, regardless of completion order.
Later dependencies overwrite earlier values and overwrite same-domain/path/name cookies. CLI `--var`
names are protected and skipped during inheritance and mapping; request `variables` still outrank
Runtime, and extraction or scripts can overwrite runtime values during the task.

Sibling tasks depending on the same parent never share runtime writes or cookies. Full merge rules
and examples are in [scheduler.md](scheduler.md).

## Precedence for rendering a request

1. Request `variables`
2. Runtime: scripts, inherited values, mapped and qualified outputs, extracted values and CLI `--var`
3. Collection `variables`
4. Environment: YAML variables, `inject_env`, environment `env_file`, base `.env`, with secret
   aliases and CLI secrets overriding same-named plain values
5. Global `variables`
