# CLI reference

All commands are provided by `apitest` (Typer + Rich). Every example below is executable with
`uv run apitest ...`.

```bash
uv run apitest --help
uv run apitest --version
```

## Exit codes

| Code | Meaning |
|---:|---|
| `0` | Success: validation passed, import completed, all selected requests passed |
| `1` | Request failures (assertion, script, HTTP transport, extraction, dependency, run timeout, cancelled/skipped work) or domain/configuration errors (missing file, bad YAML, invalid secrets passphrase, output directory not empty, etc.) |
| `2` | Invalid CLI usage: unknown option, bad option value, missing required argument |

`run` prints the Rich terminal summary in all cases (including when another report format is
requested). CI should rely on the exit code and the JSON/JUnit file.

## `apitest init`

```text
apitest init [DIRECTORY] [--name NAME]
```

Creates a starter native project in `DIRECTORY` (default: current directory). Files created:

- `project.yaml`
- `environments/development.yaml`
- `collections/example.yaml`
- `requests/health.yaml`

It never overwrites `project.yaml`. Existing unrelated files are left alone; missing starter files
are created. Non-interactive and deterministic.

```bash
uv run apitest init ./my-api-tests --name "My API Tests"
```

## `apitest validate`

```text
apitest validate PATH [--env, -e ENV]
```

Loads the target (project directory, `project.yaml`, or a single request YAML) and validates:

- all schema fields and versions (unknown fields rejected);
- YAML syntax and duplicate keys;
- referenced collection/request files and path containment;
- every environment file declared in `environments.files` or found in `environments.directory`
  (not only the selected one), including environment-specific `.env` files;
- environment selection and schema for the selected environment;
- script path containment (missing script files are allowed and skipped at runtime);
- the complete dependency graph (unknown dependencies, duplicates, cycles).

On success it prints a summary and exits `0`; otherwise it prints the first error and exits `1`.

```bash
uv run apitest validate ./example
uv run apitest validate ./example --env development
uv run apitest validate ./requests/login.yaml
```

## `apitest list`

```text
apitest list PATH [--env, -e ENV] [--mode MODE] [--tags A,B]
```

Prints a table of requests: ID, name, method, URL template, effective tags, dependencies and file.
`--mode` and `--tags` use the same matching rules as `run` (including dependency closure). Invalid
mode names are usage errors (exit `2`); a valid filter matching nothing exits `1`.

```bash
uv run apitest list ./api-project
uv run apitest list ./api-project --mode smoke
uv run apitest list ./api-project --tags smoke,authentication
```

## `apitest run`

```text
apitest run PATH [OPTIONS]
```

`PATH` may be:

- a project directory containing `project.yaml`;
- a `project.yaml` file;
- a single request YAML file.

A single request file inside a project runs just that request using the project's settings,
environment and global variables, with DAG edges removed (use `--env` as needed). A request file
outside any project is loaded as a standalone project rooted at the file's directory (its `.env`
is read; variables come from the file/request scope, `.env`, `--var`/`--secret`).

### Options

| Option | Default | Description |
|---|---|---|
| `-e, --env ENV` | project `environments.default` | Environment name to load |
| `--mode MODE` | none (`full`) | Built-in tag mode: `smoke`, `regression`, `integration`, `full` |
| `--tags A,B` | none | Comma-separated tags; **all** must be present (AND) |
| `--workers N` | project `settings.workers` (4) | Maximum concurrent requests (`N >= 1`) |
| `--var NAME=VALUE` | none | Override/add a Runtime variable (repeatable) |
| `--secret NAME=VALUE` | none | Inject a secret, overriding declarations and encrypted values (repeatable; value must be non-empty). Undeclared names become available via `ctx.env.get_secret(name)` and `{{name}}` |
| `--report terminal\|json\|junit` | `terminal` | Report format; terminal summary is always printed |
| `-o, --output PATH` | format default | Output file for `json`/`junit`; rejected with `terminal` |
| `--timeout SECONDS` | none | Run-wide wall-clock limit (`> 0`). Pending tasks become `CANCELLED`; in-flight HTTP timeouts are capped to the remaining budget |
| `--fail-fast` | off | After the first task failure, cancel all pending tasks (running tasks finish) |
| `-v, --verbose` | off | Enable debug logs (HTTP attempts, etc.) |

Default report paths when `--output` is omitted: `apitest-report.json` (`--report json`) and
`apitest-junit.xml` (`--report junit`), relative to the current working directory. Parent directories
are created automatically.

### Modes and tag matching

| Mode | Required tags |
|---|---|
| `smoke` | `smoke` |
| `regression` | `regression` |
| `integration` | `integration` |
| `full` | none |

- Tags are normalized to lowercase. A request's effective tags are the union of request `tags`,
  collection `tags`, and collection-entry `tags`.
- `--mode smoke --tags authentication` requires both `smoke` and `authentication`.
- Mode names are only expanded to tag filters before the engine runs; the execution engine has no
  mode-specific logic.
- Dependencies of selected tasks are added automatically (even if they do not carry the required
  tags), so selected tasks remain executable.
- If no request matches, `run` exits `1` with `No requests matched the filter: ...`. Running a project with no enabled requests also exits `1` (`No requests to run in ...`).

### Variable and secret precedence

Highest to lowest while rendering a request:

1. Request `variables` (YAML)
2. Runtime layer:
   - values written by scripts via `ctx.vars.set(...)` (default target)
   - inherited DAG runtime variables / explicit output mappings
   - CLI `--var`
3. Collection `variables`
4. Environment layer:
   - environment YAML `variables` (highest within environment)
   - `inject_env` from OS process environment
   - environment-specific `env_file`
   - project `.env` (lowest)
   - secret aliases and CLI `--secret` names override same-named plain environment variables and are
     marked sensitive
5. Global `variables` in `project.yaml`

CLI `--var` is placed in the Runtime layer and is protected during DAG inheritance: dependencies
cannot overwrite it. A request's own `variables` layer still has higher priority. Secrets are
resolved before tasks start: declared alias precedence is `--secret` > declaration source
(`environment` or `encrypted`). See [variables.md](variables.md) for details.

### Examples

```bash
uv run apitest run requests/login.yaml

uv run apitest run ./api-project
uv run apitest run ./api-project -e production
uv run apitest run ./api-project --tags smoke
uv run apitest run ./api-project --tags smoke,authentication
uv run apitest run ./api-project --mode regression
uv run apitest run ./api-project --workers 10

uv run apitest run ./api-project \
  -e production \
  --workers 10 \
  --var base_url=https://api.example.com

uv run apitest run ./api-project \
  --report junit \
  --output reports/junit.xml

uv run apitest run ./api-project --report json --output reports/result.json
uv run apitest run ./api-project --timeout 120 --fail-fast
```

### Run output

- Per-task progress logs (`RUN`, `PASS`, `FAIL`, `SKIP`, `CANCEL`) go to stderr through the Rich
  logging handler; retries log `Retrying ... next attempt n/N`. All messages pass through the
  run-time redactor.
- The final terminal report goes to stdout and includes totals, pass/fail/skip/cancel counts, total
  duration, a request table, non-passed notes, failure detail panels, and timeout notice.
- JSON report fields: `schema_version`, `framework`, `project`, `environment`, `mode`, `tags_filter`,
  `workers`, `started_at`, `duration_ms`, `status`, `timed_out`, `fail_fast_triggered`, `summary`,
  `tasks[]` (id, name, status, method, redacted URL, tags, file, timestamps, durations, response
  status, attempts, assertion results, errors, skip reason).
- JUnit report: `<testsuites>`/`<testsuite>` with `tests`, `failures`, `errors`, `skipped`, `time`,
  `timestamp`, properties, and `<testcase>` entries. Failures (`<failure>`) represent failed
  assertions (or a failure without an exception); errors (`<error>`) represent script/HTTP/
  extraction/dependency errors. Skipped and cancelled tasks become `<skipped>`.
- Redaction covers resolved secrets, `Authorization`/`Proxy-Authorization`/`Cookie`/`Set-Cookie` and
  credential-like keys/query parameters, URL userinfo, and sensitive JSON/header assertion targets.

## `apitest secrets`

All subcommands accept `--project, -p PATH` (default `.`) pointing to a project directory,
`project.yaml`, or any directory in which to keep `secrets.enc`. If a `project.yaml` exists, its
`settings.secrets_file` path is respected.

The passphrase is read from `APITEST_SECRETS_PASSPHRASE`, then
`APITEST_SECRETS_PASSPHRASE_FILE` (a file containing the passphrase), or an interactive hidden
prompt when stdin is a TTY (`init` asks twice to confirm). In non-interactive use without either
environment variable, the command fails with exit `1` and guidance. No passphrase is accepted as a
command-line option (that would leak into shell history and process listings).

```text
apitest secrets init   [--project PATH]
apitest secrets set    NAME [VALUE] [--project PATH]
apitest secrets list   [--project PATH]
apitest secrets delete NAME [--project PATH]
```

- `init`: create a new encrypted `secrets.enc` (mode `0600`). Fails if it already exists.
- `set`: add/update a secret. Omit `VALUE` to be prompted with hidden input (requires a TTY and no
  value is echoed). Names must match `[A-Za-z_][A-Za-z0-9_.-]*`; empty values are rejected.
- `list`: print secret names only, one per line (or `No secrets stored.`). Values are never shown.
- `delete`: remove a named secret; exits `1` if it does not exist.

```bash
export APITEST_SECRETS_PASSPHRASE='correct horse battery staple'
uv run apitest secrets init
uv run apitest secrets set API_SECRET          # hidden prompt for the value
uv run apitest secrets set API_SECRET --project ./api-project
uv run apitest secrets list
uv run apitest secrets delete API_SECRET
```

### Encrypted file format

`secrets.enc` is JSON: a version, KDF metadata (PBKDF2-HMAC-SHA256, salt, iterations), cipher name
(`fernet`) and a Fernet token encrypting a JSON object of name → string value. The passphrase is
never written to the file or to project configuration. Wrong passphrase or a modified token produces
`Failed to decrypt secrets file ...: invalid passphrase or corrupted file` (exit `1`, no traceback).

## `apitest import bruno`

```text
apitest import bruno SOURCE --output, -o OUT [--name NAME]
```

`SOURCE` must be a Bruno collection directory containing `bruno.json`; `OUT` must not exist or be
empty (existing content is never overwritten). Prints a migration summary and exits `0`; review
`OUT/migration/MIGRATION.md` for manual follow-up. See [importer.md](importer.md).

```bash
uv run apitest import bruno ./bruno-project -o ./api-project
uv run apitest validate ./api-project
```

## `apitest import postman`

```text
apitest import postman COLLECTION --output, -o OUT [--environment, -e ENV_JSON ...] [--name NAME]
```

`COLLECTION` must be a Postman Collection **v2.1** JSON file. `--environment` is repeatable and
accepts Postman environment JSON exports. `OUT` must not exist or be empty. JavaScript scripts are
extracted, not executed or translated. See [importer.md](importer.md).

```bash
uv run apitest import postman collection.json -o ./api-project
uv run apitest import postman collection.json -o ./api-project \
  -e staging.postman_environment.json -e prod.postman_environment.json
uv run apitest validate ./api-project
```

## Non-interactive / CI operation

- `init`, `validate`, `list`, `import`, and `run` never prompt. `run` requires secrets to be
  resolvable from declarations, `.env`, environment variables, or `secrets.enc` with
  `APITEST_SECRETS_PASSPHRASE`/`APITEST_SECRETS_PASSPHRASE_FILE` set.
- `secrets init`/`set` prompt only for the passphrase/value when a TTY is attached and the
  corresponding environment variable/value argument is absent; otherwise they fail clearly.
- Set `NO_COLOR=1` or `TERM=dumb` to disable color in your terminal; Rich also disables ANSI when
  output is not a TTY.
- See [ci-cd.md](ci-cd.md) for ready-to-copy GitHub Actions, GitLab CI and Jenkins pipelines.
