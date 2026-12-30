# Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and this project
adheres to [Semantic Versioning](https://semver.org/).

## [0.1.0] - 2026-12-30

### Added

- Native YAML project format (`version: "1"`) with strict Pydantic schemas, duplicate-key
  detection, frozen configuration, clear validation errors and `apitest validate`.
- CLI (`apitest`): `init`, `validate`, `list`, `run`, `import bruno`, `import postman`, and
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
