# Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and this project
adheres to [Semantic Versioning](https://semver.org/).

## [Unreleased]

### Added

- Bruno OpenCollection (YAML: `opencollection.yml`, `folder.yml`, `.yml` requests/environments)
  import support through `lyra import opencollection` and auto-detection in `lyra import bruno`.
- `ignore_ssl_errors` project/request setting (default `false`) as an explicit switch to skip
  TLS certificate verification, mapped onto `verify_tls`.
- Ruff lint tooling (`ruff check src tests`) in development dependencies and CI.
- `SecurityWarning` when `secrets.enc` is readable by group/other.

### Changed

- Requests now fail with `NoAssertionsError` when no declarative assertion or `test` hook ran;
  `allow_no_assertions: true` opts out explicitly.
- Missing script files or hook functions are errors by default and checked by `validate`;
  `{path: ..., optional: true}` opts out for optional references.
- `--timeout` is documented and surfaced as a soft deadline; synchronous Python hooks are not
  interrupted.
- Hook modules are loaded in per-task scopes so module-level globals are not shared across
  concurrent tasks; `ctx.data` remains the recommended per-request store.
- HTTP retries rebuild each request (and reopen file uploads) per attempt.
- File uploads are streamed and capped by `max_upload_bytes` (default 100 MiB).
- `trust_env` is an explicit switch (default `false`) for ambient proxy/CA environment variables.
- `sensitive_fields` declarations and `ctx.mark_sensitive(value)` extend redaction to unknown
  secrets in script logs and exceptions.
- Reports include end-to-end `duration_ms`, retry-inclusive `request_duration_ms` and final-attempt
  `response_time_ms`; `response_time` assertions remain final-attempt.
- Topological ordering uses a min-heap keyed by configuration position.
- `lyra validate` now always checks the default environment and TLS CA bundle paths, even when a
  different environment is selected.
- Timeout values must be finite and positive; boolean values are rejected for numeric settings.
- Importer walkers skip symbolic links (recorded as `unsupported`) to avoid cycles or escaping the
  source; Bruno/OpenCollection importers flag credential-like plaintext environment values like
  Postman does.
- CI runs `uv run ruff check src tests` before the test suite.

### Fixed

- Redact secrets in terminal failure-panel task IDs/names and all report task IDs.
- Redact exception tracebacks in log records before handlers format them, and mask URL fragment
  credentials and bare `key`/`auth` fields in redaction.
- Report unhashable YAML mapping keys as a configuration error instead of an uncaught `TypeError`.
- Reject extract targets using the reserved `tasks.` prefix.
- Decode `.env` double-quoted escapes in a single pass (`\\n` stays literal).
- Skip retryable HTTP status retries once the run deadline has passed.
- Validate TLS CA bundle paths are regular files at runtime as well as validation time.

## [0.1.0] - 2026-12-30

### Added

- Native YAML project format (`version: "1"`) with strict Pydantic schemas, duplicate-key
  detection, frozen configuration, clear validation errors and `lyra validate`.
- CLI (`lyra`): `init`, `validate`, `list`, `run`, `import bruno`, `import opencollection`, `import postman`, and
  `secrets init|set|list|delete`.
- Five-scope variable system (`request > runtime > collection > environment > global`) with
  `{{variable}}` interpolation, nested resolution, cycle/undefined detection, origin tracking,
  `.env` support, `inject_env`, CLI `--var` overrides and sensitivity propagation.
- Encrypted secrets store (`secrets.enc`: PBKDF2-HMAC-SHA256 + Fernet), environment and CLI secret
  injection, automatic redaction across logs, terminal, JSON, JUnit and HTML reports.
- HTTP engine on HTTPX: GET/POST/PUT/PATCH/DELETE/HEAD/OPTIONS, query params, headers, JSON, form,
  multipart file upload, raw and binary file bodies, cookies, Basic/Bearer/API-key/custom auth,
  redirects, TLS verification/CA bundle, proxy, phase timeouts, idempotency-aware retries and
  explicit retry logs.
- Python scripting lifecycle (`pre_request`, `post_response`, `test`) with normal Python imports,
  full `ctx` API (`request`, read-only `response`, `vars`, `env`, `crypto`, `logger`, `config`,
  `data`) and explicit hook/script/assertion failure semantics.
- Cryptography toolkit: MD5/SHA-1/SHA-256/SHA-384/SHA-512, HMAC, RSA signing/verification
  (PKCS#1 v1.5, PSS) and encryption/decryption (OAEP, PKCS#1 v1.5) with PEM/DER keys, AES-GCM,
  AES-CBC, AES-ECB (with security warning), Base64/Base64URL/Hex/URL encoding helpers.
- DAG scheduler: dependency validation (unknown, duplicate, self/cycle), bounded thread-pool
  concurrency, automatic runtime/cookie inheritance, explicit output mappings, deterministic
  declaration-order conflict resolution, per-chain context/cookie isolation, skip propagation,
  independent-task continuation, `--timeout` cancellation and `--fail-fast`.
- Qualified task-output references (`{{tasks.<id>.<output>}}`) with Terraform-style implicit DAG
  edges (`project.yaml` `infer_dependencies`, default `true`), recursive reference tracing through
  static variable scopes and load-time validation of unknown tasks/outputs.
- Declarative assertions (status, JSON path operators, headers, response time) and response
  extraction; Python `test(ctx)` assertions.
- Tag/mode selection: built-in `smoke`, `regression`, `integration`, `full` as pure tag filters,
  per-request/collection/collection-entry tags, runtime `--include-tags`/`--tags` (AND) and
  `--exclude-tags` (OR, hard exclusion including dependency closure), dependency closure.
  Environment selection remains independent from tag filtering.
- Reports: Rich terminal summary, structured JSON, JUnit XML (failures/errors/skipped, properties,
  durations, redaction) and self-contained HTML using table layouts and inline styles compatible
  with browsers and Microsoft Outlook.
- Importers: Bruno collections (`.bru` parser, folders, environments, auth, query/headers, all body
  modes, assertion conversion, dependency convention, JS extraction) and Postman Collection v2.1
  plus Postman environments. Migration reports (`MIGRATION.md`, `migration.json`) with
  `converted`/`partial`/`unsupported`/`manual` classifications; JavaScript is never executed or
  translated.
- Example API project (`example/`), CI/CD samples (GitHub Actions, Azure DevOps, GitLab CI, Jenkins), offline unit
  and integration test suite (local HTTP server based).
