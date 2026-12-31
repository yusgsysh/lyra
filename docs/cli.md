# CLI

Every command is available through `uv run lyra ...`.

```bash
uv run lyra --help
uv run lyra --version
```

## Exit codes

| Code | Meaning |
|---:|---|
| `0` | Success: validation or import finished, all selected requests passed |
| `1` | Test failure (assertion, script, HTTP, extraction, dependency, timeout, cancelled/skipped work) or project/config error |
| `2` | Bad CLI usage: unknown option, invalid value, missing argument |

`run` always prints the Rich terminal summary, even when JSON, JUnit or HTML output is requested.

## `lyra init`

```text
lyra init [DIRECTORY] [--name NAME]
```

Creates `project.yaml`, `environments/development.yaml`, `collections/example.yaml` and
`requests/health.yaml` in `DIRECTORY` (default: current directory). It never overwrites
`project.yaml`; other existing files are left alone and missing starter files are created. Never
prompts.

```bash
uv run lyra init ./my-api-tests --name "My API Tests"
```

## `lyra validate`

```text
lyra validate PATH [--env, -e ENV]
```

`PATH` can be a project directory, `project.yaml` or a single request YAML. Validation checks:

- schemas, versions, unknown fields, duplicate YAML keys;
- collection and request files and path containment;
- every environment file declared in `environments.files` or found in `environments.directory`,
  including environment-specific `.env` files;
- the selected environment and the configured default environment exist and are valid;
- any `verify_tls` CA bundle path resolves to an existing file inside the project root;
- script references stay inside the project root, resolve to existing files and define the named
  hook as callable; only references marked `optional: true` may be skipped;
- the full dependency graph: unknown, duplicate and circular references.

It prints a summary and exits `0` on success, or prints the first error and exits `1`.

```bash
uv run lyra validate ./example
uv run lyra validate ./example --env development
uv run lyra validate ./requests/login.yaml
```

## `lyra list`

```text
lyra list PATH [--env, -e ENV] [--mode MODE] [--include-tags A,B] [--exclude-tags C,D]
```

Prints a table with ID, name, method, URL template, effective tags, dependencies and file. Filters
work like `run`, including dependency closure. An unknown mode exits `2`; a valid filter with no
matches exits `1`.

## `lyra run`

```text
lyra run PATH [OPTIONS]
```

`PATH` can be a project directory, a `project.yaml` file or a single request YAML. A request inside
a project uses that project's settings, environment and global variables, with dependencies
removed. A request file outside a project becomes a standalone one-request project rooted at its
directory (it reads `.env` there and uses request variables plus `--var`/`--secret`).

| Option | Default | Description |
|---|---|---|
| `-e, --env ENV` | `environments.default` | Environment to load |
| `--mode MODE` | `full` | Tag mode: `smoke`, `regression`, `integration`, `full` |
| `--include-tags A,B` / `--tags A,B` | none | Comma-separated or repeated tags; all must be present |
| `--exclude-tags C,D` | none | Comma-separated or repeated tags; any match excludes the request |
| `--workers N` | `settings.workers` (4) | Max concurrent requests (`N >= 1`) |
| `--var NAME=VALUE` | none | Add or override a runtime variable; repeatable |
| `--secret NAME=VALUE` | none | Override declared secrets or inject an undeclared one (non-empty); repeatable |
| `--report terminal\|json\|junit\|html` | `terminal` | Report format; terminal summary always prints |
| `-o, --output PATH` | format default | Report file for `json`/`junit`/`html`; not allowed with `terminal` |
| `--timeout SECONDS` | none | Soft whole-run deadline (`> 0`); pending tasks are cancelled and running HTTP calls are capped, but synchronous Python hooks are not interrupted |
| `--fail-fast` | off | Cancel pending tasks after the first failure; running tasks finish |
| `-v, --verbose` | off | Enable debug logs |

Without `--output`, reports go to `lyra-report.json`, `lyra-junit.xml` or
`lyra-report.html` in the current directory. Parent directories are created as needed.

### Modes and tags

| Mode | Tags required |
|---|---|
| `smoke` | `smoke` |
| `regression` | `regression` |
| `integration` | `integration` |
| `full` | none |

Tags are lowercased. A request's effective tags are the union of request `tags`, collection `tags`
and collection-entry `tags`. Include filters combine with AND: `--mode smoke --tags
authentication` (or `--include-tags authentication`) needs both. Exclude filters combine with OR:
any `--exclude-tags` match removes the request. Repeated flags and comma-separated values are
accepted, e.g. `--include-tags smoke --include-tags auth` or `--exclude-tags slow,flaky`.
Dependencies of selected requests are added even if they don't carry the selected tags, except
that an excluded task is never run: any root requiring an excluded dependency is dropped too. Thus
`--mode smoke --exclude-tags setup` skips smoke requests that depend on a `setup` task. Exclude-only
filters (without mode/include tags) select everything not excluded. Environment selection
(`-e/--env`) is independent from tag filtering: the environment chooses configuration, variables
and secrets, while tags choose requests. If nothing matches, the command exits `1`; running a
project with no enabled requests also exits `1`.

### Variable and secret precedence

Highest to lowest when rendering a request:

1. Request `variables`
2. Runtime: script writes (`ctx.vars.set`), inherited DAG runtime values, mapped and qualified
   `tasks.<id>.<output>` outputs, extraction results, and CLI `--var`
3. Collection `variables`
4. Environment: environment YAML `variables`, `inject_env`, environment `env_file`, project `.env`,
   plus resolved secret aliases and `--secret` values (secrets win over plain variables of the same
   name)
5. Global `variables` in `project.yaml`

CLI `--var` values are protected during DAG inheritance and can't be overwritten by dependencies.
Request variables still outrank them. Declared secret aliases resolve with `--secret` first, then
their declared source (`environment` or `encrypted`). More detail is in
[variables.md](variables.md).

### Examples

```bash
uv run lyra run requests/login.yaml
uv run lyra run ./api-project -e production
uv run lyra run ./api-project --mode regression --workers 10
uv run lyra run ./api-project --tags smoke,authentication
uv run lyra run ./api-project --mode smoke --exclude-tags slow,flaky
uv run lyra run ./api-project \
  -e production --var base_url=https://api.example.com \
  --report junit --output reports/junit.xml
uv run lyra run ./api-project --report html --output reports/report.html
uv run lyra run ./api-project --timeout 120 --fail-fast
```

### Output

- Progress logs (`RUN`, `PASS`, `FAIL`, `SKIP`, `CANCEL`) and retry notices go to stderr through
  the Rich logging handler and are redacted.
- The final summary goes to stdout: totals and duration, a per-request table, notes for non-passing
  requests, failure details and any timeout notice.
- JSON fields: `schema_version`, `framework`, `project`, `environment`, `mode`, `tags_filter`,
  `exclude_tags_filter`, `workers`, `started_at`, `duration_ms`, `status`, `timed_out`,
  `fail_fast_triggered`, `summary`
  and `tasks` (status, end-to-end `duration_ms`, retry-inclusive `request_duration_ms`,
  final-attempt `response_time_ms`, redacted URL, attempts, response status, assertions, errors,
  skip reason). A request with no assertions and no `test` hook fails with `NoAssertionsError`
  unless it sets `allow_no_assertions: true`.
- JUnit uses `<testsuites>` / `<testsuite>` with tests, failures, errors, skipped, time and
  properties. Failed assertions become `<failure>`; script, HTTP, extraction and dependency errors
  become `<error>`; skipped and cancelled tasks become `<skipped>`.
- HTML is a self-contained XHTML 1.0 report built for browsers and Outlook: table-based layout,
  inline CSS, no scripts or external assets, plus explicit `width`/`bgcolor` attributes. It includes
  the summary, task table, timeout/fail-fast notices, failure details and skipped/cancelled reasons.
  All values use the same sanitized data as the other reports.

## `lyra secrets`

All subcommands accept `--project, -p PATH` (default `.`), pointing to a project directory,
`project.yaml` or any directory to hold `secrets.enc`. If `project.yaml` sets
`settings.secrets_file`, that path is used.

The passphrase comes from `LYRA_SECRETS_PASSPHRASE`, then `LYRA_SECRETS_PASSPHRASE_FILE`, or
a hidden prompt when stdin is a TTY (`init` asks twice). Without a TTY or environment variable the
command exits `1`. There is deliberately no passphrase option.

```text
lyra secrets init   [--project PATH]
lyra secrets set    NAME [VALUE] [--project PATH]
lyra secrets list   [--project PATH]
lyra secrets delete NAME [--project PATH]
```

- `init` creates `secrets.enc` with mode `0600`; fails if it already exists.
- `set` adds or updates a secret. Omit `VALUE` to be prompted without echo (needs a TTY). Names must
  match `[A-Za-z_][A-Za-z0-9_.-]*`; empty values are rejected.
- `list` prints names only, one per line, or `No secrets stored.`
- `delete` removes a secret; exits `1` if it doesn't exist.

```bash
export LYRA_SECRETS_PASSPHRASE='correct horse battery staple'
uv run lyra secrets init
uv run lyra secrets set API_SECRET
uv run lyra secrets list
uv run lyra secrets delete API_SECRET
```

The file is JSON with a version, PBKDF2-HMAC-SHA256 salt and iteration count, cipher name `fernet`,
and a Fernet token containing a JSON `name -> value` object. A wrong passphrase or corrupted token
prints `Failed to decrypt secrets file ...: invalid passphrase or corrupted file` and exits `1`.

## Imports

```text
lyra import bruno SOURCE --output, -o OUT [--name NAME]
lyra import opencollection SOURCE --output, -o OUT [--name NAME]
lyra import postman COLLECTION --output, -o OUT [-e ENV_JSON ...] [--name NAME]
```

Bruno `SOURCE` is a directory containing `bruno.json` or `opencollection.yml`/`.yaml` (a Bruno
OpenCollection); `lyra import opencollection SOURCE` imports an OpenCollection directly.
Postman `COLLECTION` is a v2.1 JSON file;
`-e/--environment` is repeatable. `OUT` must be new or empty. The command exits `0` after writing
the project and migration report; check `OUT/migration/MIGRATION.md` and run `lyra validate`.
See [importer.md](importer.md).

## Non-interactive use

`init`, `validate`, `list`, `import` and `run` never prompt. `run` needs secrets to be resolvable
before it starts. `secrets init` and `set` prompt only when the needed environment variable or
argument is absent and a TTY is attached.

Rich disables color when output isn't a TTY; `NO_COLOR=1` or `TERM=dumb` also turns it off. See
[ci-cd.md](ci-cd.md) for pipeline examples.
