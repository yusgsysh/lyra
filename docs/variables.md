# Variables, interpolation and secrets

## Five scopes and lookup priority

Every request is rendered against five ordered variable scopes. Higher scopes shadow lower ones:

```text
request  >  runtime  >  collection  >  environment  >  global
```

| Scope | Source | Typical origin label |
|---|---|---|
| Request | `variables:` in the request YAML; writes with `scope="request"` | `request`, `script` |
| Runtime | CLI `--var`; script writes (`ctx.vars.set` default); DAG inheritance; explicit output mappings; `extract` results | `cli`, `script`, `dep:<id>` / `dep:<id>:<output>`, `extract:<task>` |
| Collection | `variables:` in the collection YAML; writes with `scope="collection"` | `collection:<name>` or `collection`, `script` |
| Environment | `.env`, env-specific `env_file`, `inject_env` OS variables, environment YAML `variables`, resolved secret aliases, CLI `--secret` names; writes with `scope="environment"` | `environment:.env`, `environment:env_file`, `environment:os:<VAR>`, `environment:yaml`, `secret`, `script` |
| Global | `variables:` in `project.yaml`; writes with `scope="global"` | `global`, `script` |

`ctx.vars.origin(name)` returns the origin label of the winning variable and
`ctx.vars.scope_of(name)` its scope. `ctx.vars.describe()` lists metadata for all defined variables
(name, scope, origin, sensitive flag) without exposing values.

### Reading and writing are separate

- Reads (`ctx.vars.get`, interpolation) search all scopes in the priority order above.
- Writes default to **Runtime**: `ctx.vars.set("x", value)`.
  `ctx.vars.set("x", value, scope="request"|"runtime"|"collection"|"environment"|"global")` targets
  one specific scope and never falls back.
- `ctx.vars.delete(name)` deletes from Runtime by default; pass `scope=` to delete elsewhere.
- Writing to a lower scope that is shadowed by a higher one does not change reads until the higher
  entry is removed.
- `ctx.vars.get(name, default)` returns `default` when undefined; interpolation of an undefined
  variable is an error (`UndefinedVariableError`).

```python
value = ctx.vars.get("token")                  # all scopes
ctx.vars.set("token", "new")                    # Runtime
ctx.vars.set("token", "override", scope="request")
ctx.vars.delete("token")                        # removes Runtime entry
ctx.vars.delete("token", scope="request")
ctx.vars.has("token")
ctx.vars.origin("token")
ctx.vars.scope_of("token")
```

`ctx.env` is a narrower accessor for the environment scope:

```python
ctx.env.get("base_url")            # environment scope only, default None
ctx.env.get_secret("api_secret")   # resolved secret (never printed/logged)
ctx.env.has("base_url")
ctx.env.names()
```

## Interpolation

Syntax: `{{ name }}` where a name matches `[A-Za-z_][A-Za-z0-9_.-]*`. Whitespace inside the braces
is allowed (`{{ base_url }}`).

Interpolation is applied to the request URL, params, headers, cookies, body (recursively), auth
fields, and to variable values themselves. It is **not** applied to declarative assertion values or
to values assigned by scripts.

### Whole-token vs mixed strings

- If a string consists of exactly one placeholder (ignoring surrounding whitespace), the variable's
  **native value** is returned: numbers stay numbers, booleans stay booleans, objects/lists stay
  dicts/lists, `null` stays `None`.
- If a placeholder appears inside a larger string, the value is stringified: `None` → empty string,
  `True`/`False` → `true`/`false`, numbers → decimal text, dicts/lists/tuples → JSON text, bytes →
  UTF-8 replacement-decoded text.
- Scripts operate on already-rendered native request objects, so `ctx.request.set_json({"n":
  "{{count}}"})` sends a **string** `"{{count}}"`; the script values are literal. Use
  `ctx.vars.get("count")` when you want the native value.

```yaml
variables:
  host: https://api.example.test
  base_url: "{{host}}/v1"              # nested reference
  port: 8443
  login_url: "{{base_url}}/login"      # resolves recursively -> https://api.example.test/v1/login
```

```yaml
request:
  method: POST
  url: "{{login_url}}"
  params:
    port: "{{port}}"                   # native 8443 (builder converts to query text "8443")
    note: "port={{port}}&host={{host}}" # mixed string -> "port=8443&host=https://api.example.test"
  body:
    enabled: true
    count: "{{port}}"
    nested: ["{{host}}", "prefix-{{port}}"]
```

### Recursion, cycles, missing variables

- Variable values are resolved recursively (a variable may reference others). Resolution order
  follows the five scopes at each step.
- A cycle raises `VariableCycleError` with the chain, e.g. `a -> b -> a`; self-reference `{{self}}`
  is a cycle too.
- Resolution depth is limited to 30; deeper chains raise `VariableError`.
- An undefined variable raises `UndefinedVariableError` naming the variable and referencing parent.
- For request rendering these errors occur before `pre_request` and produce a failed task with
  category `variable` (no HTTP request is made).

## Environment sources

The environment scope combines (lowest to highest):

1. Base `.env` from `project.yaml` `settings.env_file` (default `.env`), if present.
2. Environment-specific `env_file` declared in the environment YAML (must exist). It also overrides
   keys from the base `.env` for secret lookups.
3. `inject_env` entries copied from the **OS process environment**. Two forms:
   ```yaml
   inject_env: [BUILD_NUMBER, GIT_COMMIT]            # same local names
   inject_env: {ci_commit: GIT_COMMIT}                # local name: OS variable name
   ```
   Names missing from the process environment are skipped.
4. Environment YAML `variables`.
5. Resolved secret aliases and CLI `--secret` names, marked sensitive.

The OS environment is never dumped wholesale into variables. `.env` supports `KEY=VALUE`, optional
`export`, quoted values (single/double, with `\n`, `\r`, `\t`, `\"`, `\\` escapes in double quotes),
inline `#` comments after unquoted values or quoted values, empty values, and blank/comment lines.
Multi-line unquoted values and shell command substitution are not supported.

## Sensitive variables and redaction

A variable is marked sensitive when:

- it is declared as a secret alias (environment `secrets:`), a CLI `--secret`, or a resolved value
  used in auth configuration;
- its name matches credential-like patterns (`authorization`, `cookie`, `password`, `passwd`, `pwd`,
  `secret`, `token`, `api_key`, `access_key`, `private_key`, `client_secret`, `credential`,
  `x-api-key`, `session_id`; non-secret names like `token_count`, `max_tokens`, `token_type` are
  excluded);
- it is written through `ctx.vars.set` with such a name;
- it is an extracted output with such a name;
- a resolved variable's value is used by another variable (sensitivity propagates through
  references).

Sensitive values are registered with the per-run `Redactor` as soon as they are resolved. Masking is
applied to logs (including formatted args) and to terminal, JSON and JUnit reports, both by exact
value replacement in text and by key-based masking of credential-like fields, headers, query
parameters and assertion targets. Even if a secret is embedded in a larger resolved string or header
(e.g. `Bearer <token>`), the resulting value is registered and masked.

Secret CLI commands never print values, `secrets.enc` never contains plaintext, and outputs are
never included in reports.

## DAG propagation rules

Only three things cross DAG edges:

1. **Runtime variables** (the runtime layer of the dependency after it finished),
2. **Cookies** (the dependency's cookie jar snapshot),
3. **Extracted outputs**, used by explicit mappings.

Request, collection, environment and global scopes are not propagated; each task gets its own copies
of those layers from the project configuration. Secrets are shared read-only via `SecretManager`
and exposed as environment variables; a script that copies a secret into a Runtime variable does so
only in its own task context unless a dependent inherits that runtime variable.

### Automatic inheritance (`depends_on: [login]`)

The dependent receives deep copies of all Runtime entries from the dependency (except names
protected by CLI `--var`), with origin rewritten to `dep:<id>`. Extracted values are already runtime
variables, so they are inherited too. The dependent's effective cookie jar is built from the
dependency's cookies.

### Explicit mapping

```yaml
depends_on:
  - id: login
    outputs:
      token: access_token
```

For that dependency, **only** the listed outputs are copied: `token` (child runtime variable) gets
the value of the dependency's extracted output `access_token`. Nothing else from the dependency's
runtime layer is inherited, though its cookies still flow. Mapping keys are the child variable names;
values name the dependency's extracted outputs (not arbitrary runtime variables). If a mapped output
was not extracted, the task fails before any HTTP call with `DependencyOutputError` (category
`dependency`, phase `dependencies`), and its dependents are skipped.

Sensitivity is preserved: an output extracted under a sensitive name stays sensitive, and a sensitive
child name marks the mapped value sensitive.

### Conflict strategy and ordering

Multiple dependencies are merged strictly in the order written in `depends_on`, regardless of which
dependency actually finished first:

- Later dependencies override earlier ones for both automatic inheritance and explicit mappings.
- Cookies are merged in declared order; a later dependency's cookie with the same domain/path/name
  replaces an earlier one.
- CLI `--var` values are authoritative: inheritance and explicit mappings skip any child name
  supplied by `--var`. A task's own request `variables` still outrank Runtime, and scripts in the
  task can explicitly overwrite runtime values during execution.
- Automatic inheritance copies each dependency's full Runtime layer, including whatever that
  dependency itself inherited; since merges happen in declared order, results are deterministic even
  when dependencies are transitive or share ancestors.

Example: if `join_ab` declares `depends_on: [task_a, task_b]` then `task_b`'s value wins; if
`join_ba` declares `[task_b, task_a]` then `task_a`'s value wins. This is independent of task
duration or completion order.

### Isolation

Each task constructs a new `VariableManager`, `Request`, cookie jar and HTTP client. Dependency
result snapshots are deep-copied when merging. Sibling tasks depending on the same parent never see
each other's runtime writes or cookies; an independent task sees neither. Memory/object isolation is
verified by the test suite (branch variables and cookie jars).

## Precedence summary for a rendered request

1. Request `variables` (highest)
2. Runtime: script writes / inherited variables / mapped outputs / extracted values > CLI `--var`
   (all same layer; last write wins in the task)
3. Collection `variables`
4. Environment: environment YAML variables, then `inject_env`, env-specific env file, base `.env`,
   with secret aliases/CLI secrets overriding same-named plain environment variables
5. Global `variables` in `project.yaml` (lowest)
