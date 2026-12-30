# Architecture

The code is split into a few layers: configuration and loaders, the execution engine, HTTP and
scripting adapters, reporters and importers. Importers only produce native YAML; nothing in the
runtime depends on Bruno or Postman formats.

```text
cli
 ├── importers (Bruno / Postman -> YAML)
 ├── core/project (load, select, validate)
 ├── engine (dependency graph, scheduler, worker, executor, lifecycle)
 │    ├── http (HTTPX client, retry, cookies)
 │    └── scripting (module loader, ctx, CryptoKit)
 ├── core / variables / crypto
 └── reporting (terminal, JSON, JUnit, HTML)
```

`core` never imports `http`, `importers` or the engine runner modules (`scheduler`, `worker`,
`executor`, `lifecycle`). The one exception is `core.project` calling the graph validator in
`engine/dependency.py`, which only depends on `core.collection` and `core.exceptions`. Reporters read
result models and `utils.redaction`, so logs and every report share the same sanitizing code.

## Modules

| Path | Responsibility |
|---|---|
| `config.py` | Frozen Pydantic v2 schemas for all YAML, `extra="forbid"`, error formatting |
| `core/exceptions.py` | Exception types with stable `code` values |
| `core/project.py` | Load a project or single request file, environments, `.env`, validation, tag selection |
| `core/collection.py` | `TaskSpec` and `DependencySpec` |
| `core/request.py`, `core/response.py` | Mutable runtime `Request`; immutable `Response` and `ResponseHeaders` |
| `core/variables.py`, `core/secrets.py` | `ctx.vars` / `ctx.env` accessors, encrypted store and per-run secret resolution |
| `core/assertions.py` | JSON path lookup, declarative assertions, extraction |
| `core/context.py`, `core/result.py` | `ctx`, task statuses and result models |
| `variables/` | `{{name}}` interpolation, recursive resolution, five scopes, `.env` parsing |
| `http/` | Request building, per-task HTTPX client, retries, timeouts, streaming file uploads, cookie snapshots |
| `scripting/` | Python hook loading (per-task module scopes) with project-root imports, `ctx` construction, `CryptoKit` |
| `crypto/` | Hash, HMAC, RSA, AES and encoding helpers |
| `engine/dependency.py` | Graph validation (missing, duplicate, self, cycles) and topological order |
| `engine/scheduler.py` | Main-thread state machine, thread pool, skip/cancel propagation, `RunResult` |
| `engine/worker.py` | Copy inherited runtime/cookies into a task, declared-order merges |
| `engine/executor.py`, `engine/lifecycle.py` | Per-request lifecycle, hook invocation, error mapping |
| `reporting/` | Shared sanitizing, terminal/JSON/JUnit/HTML writers, atomic file output |
| `importers/` | Bruno and Postman parsers, migration report and artifact extraction |
| `utils/` | YAML loading with duplicate-key checks, path containment, atomic writes, logging, redaction |

## Running a project

1. `cli` receives a path. A directory or `project.yaml` is loaded as a project. A request file is
   loaded inside its enclosing project, or as a standalone one-request project rooted at its own
   directory.
2. YAML is parsed with duplicate-key rejection and validated into frozen models.
3. `core.project` picks the environment (`-e`, else `environments.default`), loads `.env` and the
   environment file, loads collections and enabled requests, resolves `{{tasks.<id>.<output>}}`
   references into missing dependency edges when `infer_dependencies` is enabled, and validates the
   dependency graph before anything executes.
4. Mode and include/exclude tag filters select tasks. Dependencies of selected tasks are added
   automatically, unless a required dependency is excluded, in which case the dependent is dropped.

`build_run_setup` creates the shared objects for a run: a `Redactor`, a logger with the redacting
filter, a `ScriptLoader` rooted at the project directory, and a read-only `SecretManager`.

The scheduler keeps all mutable graph state on the main thread. Ready tasks go to a
`ThreadPoolExecutor`; each worker builds fresh runtime state for its task:

- a `VariableManager`, `Request`, `ExecutionContext`, cookie jar and `httpx.Client`;
- inherited runtime variables and cookies, deep-copied from finished dependencies in the order
  written in `depends_on`;
- CLI `--var` entries protected from being overwritten during inheritance.

Workers return a `TaskResult` with internal runtime, cookie and extracted-output snapshots for
downstream tasks. Reporters never serialize those internal fields.

## HTTP and hooks

`pre_request` runs before the request is converted to an HTTPX request, so scripts can change the
method, URL, headers, query, cookies and body. Body encoding (JSON, form, multipart, raw, file),
auth application and default content types happen while building the HTTP request. File paths are
checked against the project root; file uploads are streamed in chunks and capped by
`max_upload_bytes`.

Retries wrap HTTPX sends only. Each retry attempt rebuilds a fresh HTTPX request (and re-opens any
file upload handles), so consumable bodies are replayable. Variable rendering, hooks, extraction,
`test` and declarative assertions sit outside the retry loop, so a script error or failed assertion
never causes another HTTP call. Every attempt gets its own timeout, capped by the run soft deadline
when `--timeout` is set. Transport errors are classified (`timeout`, `connect`, `tls`, `protocol`,
`redirect`, `proxy`, `invalid_url`, and so on) and wrapped as `HTTPTransportError`. A final
retryable status is returned as a normal response for assertions to judge. Ambient proxies/CA env
vars are ignored unless `trust_env` is enabled.

Hook modules are loaded and cached per task scope; `ctx.data` is per request. `ScriptLoader` keeps
the project root on `sys.path` for the run and removes scoped modules and project modules on close.

## Reporting

`RunResult` keeps tasks in configuration order. Reporters call the shared helpers in
`reporting/base.py`, which redact registered values, built-in and declared sensitive keys, URLs
and tracebacks first. Reports include task end-to-end duration, retry-inclusive request duration and
final-attempt response time. JSON, JUnit and HTML files are written atomically; terminal output
uses the same sanitized view.
The HTML reporter uses table layouts, inline styles and XHTML 1.0 markup so reports also render in
Outlook's Word-based rendering engine.

## Design choices

Threads, not asyncio. User hooks are ordinary synchronous Python, and a bounded thread pool gives
concurrent blocking HTTP without making script authors write async code. One HTTPX client per task
keeps cookie jars isolated.

Declared order, not completion order. Dependency merges, joins and result lists all follow the
configuration order, so output doesn't depend on thread timing.

Config is read-only at runtime. Pydantic models are frozen and execution never writes back to YAML.
Runtime changes live in per-task managers.

Responses are immutable. Hooks can change the request model; the response is frozen and `json()`
returns a fresh parsed object each time.

## Adding to the code

New importers subclass `importers.base.BaseImporter` and return an `ImportResult` containing native
YAML plus a `MigrationReport`. New reporters subclass `reporting.base.Reporter` and use
`sanitize_task` / `build_report_dict`. New crypto modules live under `crypto/` and are exposed as
methods on `CryptoKit`. None of these require engine changes.
