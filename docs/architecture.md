# Architecture

`apitest` separates configuration, orchestration, HTTP execution, scripting and reporting so each
part can be tested and replaced independently. Importer code never enters the execution path and
the engine never knows about Bruno or Postman structures.

## Layers

```text
                 ┌──────────────────────────────────────────────┐
                 │                    cli.py                    │
                 │  Typer commands, exit codes, Rich terminal   │
                 └───────────────┬──────────────────────────────┘
                                 │
        ┌────────────────────────┼───────────────────────────┐
        │                        │                           │
┌───────▼────────┐      ┌────────▼────────┐         ┌────────▼────────┐
│   importers/   │      │  core/project   │         │   reporting/    │
│ bruno, postman │      │  loader/select  │         │ terminal/json/  │
│ migration base │      │  validation     │         │ junit           │
└───────┬────────┘      └────────┬────────┘         └────────▲────────┘
        │ native YAML            │ LoadedProject              │ RunResult
        └────────────────────────┤                            │
                                 │                            │
                        ┌────────▼────────┐                   │
                        │     engine/     │                   │
                        │ dependency DAG  │                   │
                        │ scheduler       │                   │
                        │ worker          │                   │
                        │ executor        │                   │
                        │ lifecycle       │                   │
                        └───┬─────────┬───┘                   │
                            │         │                       │
               ┌────────────▼──┐  ┌───▼──────────┐            │
               │    http/      │  │  scripting/  │            │
               │ HTTPX client  │  │ loader, ctx, │            │
               │ retry, cookies│  │ crypto facade│            │
               └───────┬───────┘  └───┬──────────┘            │
                       │              │                       │
                 ┌─────▼───────┐  ┌───▼──────────┐            │
                 │    core/    │  │   crypto/    │            │
                 │ models,ctx, │  │ hash/hmac/   │            │
                 │ assertions, │  │ rsa/aes/keys │            │
                 │ variables,  │  └──────────────┘            │
                 │ secrets     │                              │
                 └─────┬───────┘                              │
                       │                                      │
                 ┌─────▼───────┐      ┌──────────────┐        │
                 │ variables/  │      │   utils/     │◄───────┘
                 │ interpolation│     │ paths, log,  │
                 │ manager     │      │ redaction    │
                 └─────────────┘      └──────────────┘
```

Dependency direction is downward/acyclic: `core` never imports `http`, `importers`, or the
engine execution modules (`scheduler`, `worker`, `executor`, `lifecycle`); the only core → engine
reference is `core.project` calling the pure graph validator in `engine/dependency.py`, which
itself depends only on `core.collection`/`core.exceptions`. `importers` depend only on
`config`/`utils` and the migration helpers; `reporting` reads result models and
`utils.redaction`; `engine` composes everything below it.

## Module map

| Path | Responsibility |
|---|---|
| `config.py` | Frozen Pydantic v2 schema for all YAML (`version: "1"`), strict extra-field rejection, validation error formatting |
| `core/exceptions.py` | Exception hierarchy with stable `code` values for config, variables, secrets, scripting, HTTP, extraction, DAG and crypto errors |
| `core/project.py` | Discover/load a project directory or standalone request YAML, load `.env`/environment layer, validate all environments, tag/mode filtering, dependency closure |
| `core/collection.py` | Loaded `TaskSpec` / `DependencySpec` domain objects shared by project loader and engine |
| `core/variables.py` | Script-facing `VariablesAccessor` (`ctx.vars`); re-exports `VariableManager`, `Scope` |
| `core/secrets.py` | `SecretsStore` (encrypted file), `SecretManager` (per-run resolution), `EnvironmentAccessor` (`ctx.env`) |
| `core/request.py` | Mutable runtime `Request` + body types for `ctx.request`; renders frozen request config into runtime request with auth applied |
| `core/response.py` | Immutable `Response` and case-insensitive immutable `ResponseHeaders` |
| `core/assertions.py` | JSON-path lookup, declarative assertion evaluation (never raises on mismatch), response extraction |
| `core/context.py` | `ExecutionContext` (`ctx`) with read-only `request`/`response` properties and accessors |
| `core/result.py` | `TaskStatus`, `ErrorCategory`, `ErrorInfo`, `TaskResult`, `RunResult` |
| `variables/interpolation.py` | `{{variable}}` scanning, whole-token native values, mixed-string stringification, recursive rendering |
| `variables/resolver.py` | Cycle/depth-safe recursive resolution, sensitivity propagation and redaction registration |
| `variables/manager.py` | Five ordered layers, read precedence vs explicit write targets, origin/sensitivity metadata, runtime export |
| `variables/environment.py` | `.env` parser and environment layer precedence (`.env` < env-specific file < `inject_env` < YAML `variables`) |
| `http/models.py` | `Timeout`, `RetryPolicy`, `HTTPClientConfig`, `HTTPResult`, idempotent method set |
| `http/transport.py` | HTTPX client construction (per task) and transport-error classification |
| `http/retry.py` | `RetryPolicy`: idempotent-method gating and backoff delay calculation |
| `http/cookies.py` | Cookie jar snapshots, deterministic merge, rebuilding and name/value mapping |
| `http/client.py` | Request building (JSON/form/multipart/raw/file), retry loop, timeout handling, redirects, response mapping, retry logging |
| `scripting/loader.py` | Normal Python import of hook modules with project root on `sys.path`, safe cleanup, error wrapping |
| `scripting/context.py` | Builds `ctx` with accessors |
| `scripting/api.py` | Public scripting types and lifecycle documentation |
| `scripting/crypto.py` | Stateless `CryptoKit` facade exposed as `ctx.crypto` |
| `scripting/helpers.py` | Optional helpers: canonical JSON, JSON path access, JSON file loading |
| `crypto/hash.py`, `hmac.py` | Digests and HMAC with text/bytes input and hex/base64/bytes output |
| `crypto/keys.py` | PEM/DER RSA private/public key and certificate loading (optional password) |
| `crypto/rsa.py` | Sign/verify (PKCS#1 v1.5, PSS) and encrypt/decrypt (OAEP, PKCS#1 v1.5) |
| `crypto/aes.py` | AES-GCM, AES-CBC, AES-ECB with random nonce/IV, explicit padding, ECB security warning |
| `crypto/encoding.py` | Base64/Base64URL/Hex/URL encode/decode, shared key/data conversion helpers |
| `engine/dependency.py` | `DependencyGraph`: unknown dependency, duplicate edge, cycle detection, deterministic topological order |
| `engine/scheduler.py` | Main-thread DAG state machine; thread pool dispatch; skip/cancel propagation; deadline/fail-fast; RunResult assembly |
| `engine/worker.py` | Builds a task's isolated runtime layer and cookie jar from dependency results; deterministic merge order |
| `engine/executor.py` | `RunSetup` construction and single-request lifecycle orchestration; error classification |
| `engine/lifecycle.py` | Hook lookup/invocation, AssertionError vs script error handling, concise tracebacks without source lines |
| `reporting/base.py` | Sanitization of assertions/tasks/errors, report dictionary, atomic file writing |
| `reporting/terminal.py`, `json.py`, `junit.py` | Output formats |
| `importers/migration.py` | `MigrationStatus`, `MigrationItem`, `MigrationReport`, `ImportResult`: classification, JSON/Markdown rendering, extracted artifact registry |
| `importers/base.py` | `BaseImporter`, slug/ID helpers, YAML file helpers, safe output project writer |
| `importers/bruno.py`, `postman.py` | Parsers/converters producing native YAML + migration report; no engine imports |
| `utils/redaction.py` | Thread-safe literal secret registry, key-based masking, URL masking |
| `utils/logging.py` | Redacting logging filter, logger configuration, `ContextLogger` |
| `utils/paths.py` | YAML load (duplicate-key detection), dump, atomic writes, project-root containment checks |

## Execution flow

### Project loading

1. `cli` resolves the target path. A directory (or `project.yaml`) loads a project; a request YAML
   loads either as a single task inside its enclosing project or as a standalone project rooted at
   the file's directory.
2. `config.py` parses YAML with a duplicate-key-rejecting loader into frozen models.
3. `core/project.py` resolves environment selection (`-e` > `environments.default`), parses `.env`
   and the environment file, builds environment-layer entries, loads every collection and enabled
   request, computes effective tags, converts dependencies, and validates the DAG via
   `DependencyGraph`. Any error stops before execution.
4. `cli` selects tasks by mode/tags and dependency closure.

### Per-run setup

`build_run_setup` creates:

- one `Redactor` shared by logs and reports for the run;
- one configured logger with a `RedactingFilter`;
- one `ScriptLoader` for the project root (context-managed by the CLI);
- one `SecretManager` that resolves declarations and CLI secrets, registering values as sensitive
  without ever logging them.

### Scheduling and isolation

- The scheduler owns all mutable DAG state on the main thread. Workers never mutate scheduler state.
- Each ready task is submitted to a `ThreadPoolExecutor`. The worker receives immutable references
  to already-finished dependency `TaskResult`s.
- `TaskWorker._build_input` merges dependency runtime variables and cookie snapshots in the task's
  declared `depends_on` order (deep copies only) and enforces CLI override protection.
- `RequestExecutor` builds a brand-new `VariableManager`, `ExecutionContext`, `HTTPClient` and
  cookie jar for the task. Contexts are never shared between tasks/chains.
- A request runs the fixed lifecycle in `executor.py` using hook helpers from `lifecycle.py`.
- The returned `TaskResult` includes internal runtime/cookie/output snapshots for downstream tasks;
  reporters never serialize those internal fields.

### HTTP exchange

- `build_httpx_request` converts the mutable `ctx.request` (after `pre_request`) into an HTTPX
  request. JSON/form/multipart/raw/file encoding, content-type defaults and project-relative file
  reads happen here; files outside the project root are rejected.
- `HTTPClient.send` applies idempotency-aware retries around HTTPX only. `pre_request`, extraction,
  `test` and declarative assertions are outside the retry loop, so script or assertion failures can
  never trigger retries.
- Each attempt receives an HTTPX timeout (capped by the run deadline) through request extensions.
- Errors are classified (`timeout`, `connect`, `tls`, `protocol`, `redirect`, `proxy`, `invalid_url`,
  etc.) and wrapped as `HTTPTransportError` with attempt count. A final retryable HTTP status is
  returned as a normal response so assertions decide the outcome.

### Reporting

`RunResult` contains ordered results in configuration order. Each reporter calls shared
sanitization helpers in `reporting/base.py`, which redact literal registered secrets, sensitive
keys, URLs and tracebacks. JSON and JUnit are written atomically; terminal output is rendered from
the same sanitized view.

## Key design decisions

- **Threads, not asyncio.** User hooks are synchronous Python; a bounded thread pool gives real
  concurrency for blocking HTTP calls without forcing async script authoring. One HTTPX client is
  created per task, avoiding shared mutable cookie jars.
- **Determinism over completion order.** Dependency merges and join results use declared order, so
  run outputs do not depend on thread timing.
- **Read-only response, mutable request.** Hooks modify the request model, but responses are frozen
  dataclasses with immutable headers and parsed JSON returned fresh on each call.
- **Frozen config.** Pydantic models forbid extra fields and are frozen; execution never rewrites
  YAML. Runtime state lives in per-task managers.
- **Security by default.** Path containment, passphrase-derived encryption, automatic secret
  registration, key-based redaction even for unregistered values, concise tracebacks without source
  lines, and no plaintext secret output from CLI commands.
- **No JS bridge.** Importers copy scripts verbatim to `migration/scripts/` and report them as
  manual work; the engine only loads Python files configured in `scripts:`.

## Extension points

- **New importers:** subclass `importers.base.BaseImporter`, produce an `ImportResult` with native
  YAML files and a `MigrationReport`; no engine changes required.
- **New reporters:** subclass `reporting.base.Reporter` and use `sanitize_task` / `build_report_dict`
  so redaction stays consistent.
- **New crypto modules (e.g., SM2/SM3/SM4):** add a module under `crypto/`, wrap it in a facade
  method on `CryptoKit`, and document it; no engine coupling.
- **Schema evolution:** format changes bump `version` and add explicit model loading/validation;
  v0.1 accepts `version: "1"` only.

## Known limitations (v0.1)

- Declarative assertion expected values are static (not interpolated).
- Only runtime variables, extracted outputs and cookies cross DAG edges.
- YAML anchors/aliases are resolved by PyYAML, but custom tags are not supported.
- A single process may run one project at a time reliably for Python `scripts.*` imports; the loader
  isolates sequential runs by removing its own `sys.path` entry and imported project modules.
- HTTP/3, SSE, WebSocket, GraphQL-specific semantics (GraphQL bodies are plain JSON) and a JS
  runtime are out of scope. GraphQL importers produce ordinary JSON bodies.
