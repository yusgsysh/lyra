# CI/CD integration

`apitest` is designed for non-interactive pipelines: deterministic exit codes, no prompts when
configuration is complete, JUnit XML output, explicit run timeouts, environment-based secrets and
redacted logs.

Ready-to-copy pipeline files live in [`examples/ci/`](../examples/ci/):

- [`github-actions-api-tests.yml`](../examples/ci/github-actions-api-tests.yml)
- [`gitlab-ci.yml`](../examples/ci/gitlab-ci.yml)
- [`Jenkinsfile`](../examples/ci/Jenkinsfile)

The repository's own offline CI is [`.github/workflows/ci.yml`](../.github/workflows/ci.yml)
(`uv sync --frozen`, `uv run pytest`, `validate`/`list` on `./example`).

## What CI needs

1. **Install** — check out your project (or include `apitest` as a dev dependency) and run
   `uv sync --frozen` so `uv.lock` is respected.
2. **Validate early** — `uv run apitest validate ./api-project --env staging` fails fast on schema,
   file, environment and DAG errors before any HTTP traffic.
3. **Run tests** — `uv run apitest run ./api-project --env staging --workers 10 --report junit
   --output reports/junit.xml`.
4. **Publish reports** — upload `reports/junit.xml` (and optionally `reports/result.json`) with
   `always()`/`when: always`/`post { always { junit ... } }` so failures are still inspected.
5. **Inject secrets** — as environment variables from your CI secret store. Never commit
   `secrets.enc` passphrases or plaintext credentials.

## Exit codes

| Code | Meaning in CI |
|---:|---|
| `0` | All selected requests passed |
| `1` | Any assertion/script/HTTP/extraction/dependency failure, run timeout, skipped/cancelled work, configuration error, bad secret passphrase, report write failure |
| `2` | Invalid CLI usage (bad option/argument) |

A failed or partially cancelled run always exits non-zero even if JUnit reports were written.

## Environment injection

Your environment YAML declares what it needs; CI provides values:

```yaml
# environments/staging.yaml
name: staging
variables:
  base_url: "{{STAGING_BASE_URL}}"   # or a literal URL
  build_number: "{{BUILD_NUMBER}}"
inject_env:
  - BUILD_NUMBER
  - GIT_COMMIT
secrets:
  api_secret:
    source: environment
    key: API_SECRET
  signing_key:
    source: encrypted
    key: SIGNING_KEY
```

```yaml
# project.yaml snippet: .env is optional in CI; process env/inject_env are used instead
settings:
  env_file: .env
  secrets_file: secrets.enc
```

- `API_SECRET` is read from the process environment (e.g. GitHub `${{ secrets.API_SECRET }}`).
- For `source: encrypted`, provide `APITEST_SECRETS_PASSPHRASE` (or
  `APITEST_SECRETS_PASSPHRASE_FILE` pointing to a mounted secret file) and commit/restore
  `secrets.enc`. The passphrase must never be stored in the repository or YAML. If a pipeline job
  needs to create the store, run `uv run apitest secrets set NAME` with the passphrase and value
  supplied via environment variables (`APITEST_SECRETS_PASSPHRASE` and the value argument or an
  interactive-free wrapper of your choice).
- `--secret NAME=VALUE` and `--var NAME=VALUE` exist for one-off overrides, but command-line
  arguments may be visible in process listings/build logs. Prefer environment-backed declarations in
  CI.

## Secrets and log redaction in pipelines

- Resolved secrets (environment, encrypted, CLI), passwords/tokens/API keys used by auth, cookie and
  `Authorization` header values are registered with the run redactor.
- Retry/run logs, terminal output, JSON and JUnit reports mask:
  - exact registered secret values anywhere in text/URLs/assertion values;
  - credential-like keys (`authorization`, `cookie`, `set-cookie`, `password`, `token`, `secret`,
    `api_key`, etc.);
  - URL userinfo and credential-like query parameters.
- Hidden test bodies/response bodies are never printed by the framework.
- Note that CI platforms mask only the secrets they know. The framework masks resolved secrets; if
  your own hooks print arbitrary sensitive response data, that output is your responsibility.

## Run timeout and cancellation

Use `--timeout SECONDS` for a deterministic wall-clock budget in addition to each request's timeout:

```bash
uv run apitest run ./api-project --env staging --workers 10 --timeout 600 \
  --report junit --output reports/junit.xml
```

At the deadline, pending tasks are recorded as `CANCELLED`, in-flight HTTP waits are capped to the
remaining budget, and the process exits `1`. `--fail-fast` is available when you prefer cancelling
pending work after the first failure.

## GitHub Actions

Copy [`examples/ci/github-actions-api-tests.yml`](../examples/ci/github-actions-api-tests.yml):

```yaml
name: API Tests

on:
  push:
  pull_request:
  workflow_dispatch:

permissions:
  contents: read

jobs:
  api-test:
    runs-on: ubuntu-latest
    timeout-minutes: 15
    steps:
      - uses: actions/checkout@v4

      - uses: astral-sh/setup-uv@v5
        with:
          enable-cache: true

      - name: Install dependencies
        run: uv sync --frozen

      - name: Validate configuration
        run: uv run apitest validate ./api-project --env staging

      - name: Run API tests
        env:
          API_SECRET: ${{ secrets.API_SECRET }}
        run: |
          uv run apitest run ./api-project \
            --env staging \
            --workers 10 \
            --timeout 600 \
            --report junit \
            --output reports/junit.xml

      - name: Upload JUnit report
        if: always()
        uses: actions/upload-artifact@v4
        with:
          name: api-test-reports
          path: reports/
          if-no-files-found: warn
```

- `actions/checkout@v4`, `astral-sh/setup-uv@v5` and `actions/upload-artifact@v4` are current,
  maintained major versions.
- All CLI flags match `apitest run --help` (`--env`, `--workers`, `--timeout`, `--report`,
  `--output`).
- If your project requires a passphrase, add `APITEST_SECRETS_PASSPHRASE: ${{ secrets.APITEST_SECRETS_PASSPHRASE }}`
  to the job/step `env`.
- The workflow step fails on any non-zero exit code, so the job fails when tests fail even though
  the artifact upload runs with `if: always()`.

## GitLab CI

Copy [`examples/ci/gitlab-ci.yml`](../examples/ci/gitlab-ci.yml):

```yaml
stages:
  - test

api-tests:
  stage: test
  image: ghcr.io/astral-sh/uv:python3.12-bookworm-slim
  timeout: 15m
  variables:
    UV_CACHE_DIR: .uv-cache
  cache:
    key:
      files:
        - uv.lock
    paths:
      - .uv-cache
  script:
    - uv sync --frozen
    - uv run apitest validate ./api-project --env staging
    - uv run apitest run ./api-project --env staging --workers 10 --timeout 600 --report junit --output reports/junit.xml
  artifacts:
    when: always
    paths:
      - reports/
    reports:
      junit: reports/junit.xml
    expire_in: 1 week
```

Define `API_SECRET` and (if used) `APITEST_SECRETS_PASSPHRASE` as masked, protected CI/CD variables
in GitLab project settings. GitLab reads `artifacts:reports:junit` to show test results in merge
requests; `when: always` preserves reports for failed jobs.

## Jenkins

Copy [`examples/ci/Jenkinsfile`](../examples/ci/Jenkinsfile). It requires `uv` on the agent (install
it in a setup step if needed), binds credentials with `withCredentials`, and archives JUnit results
in `post { always { junit ... } }`:

```groovy
pipeline {
    agent any
    options {
        timeout(time: 15, unit: 'MINUTES')
        disableConcurrentBuilds()
    }
    stages {
        stage('Install') { steps { sh 'uv sync --frozen' } }
        stage('Validate') { steps { sh 'uv run apitest validate ./api-project --env staging' } }
        stage('API Tests') {
            steps {
                withCredentials([string(credentialsId: 'api-secret', variable: 'API_SECRET')]) {
                    sh '''
                        uv run apitest run ./api-project \
                          --env staging --workers 10 --timeout 600 \
                          --report junit --output reports/junit.xml
                    '''
                }
            }
        }
    }
    post {
        always { junit testResults: 'reports/junit.xml', allowEmptyResults: true }
    }
}
```

For encrypted secrets, bind a second credential to `APITEST_SECRETS_PASSPHRASE` (and provide
`secrets.enc` to the workspace via your SCM or credential file).

## JUnit report notes

- The `<testsuite>` `tests` count equals the number of executed/selected tasks (passed + failed +
  skipped + cancelled).
- `<failure>` is used for failed assertions (or a failure without an exception); `<error>` is used
  when the task has script/HTTP/extraction/dependency errors. A task with both counts once under
  `errors`; failed assertion details are still included in the `<error>` text.
- `SKIPPED` and `CANCELLED` tasks are emitted as `<skipped message="...">`.
- Properties include `apitest.version`, `environment`, `mode`, `workers`, `timed_out` and
  `fail_fast`.
- All report text is redacted before XML escaping.

## Troubleshooting

| Symptom | Cause / fix |
|---|---|
| `No secrets passphrase provided` | Set `APITEST_SECRETS_PASSPHRASE` or `APITEST_SECRETS_PASSPHRASE_FILE` for `run` and secrets commands |
| `Failed to decrypt secrets file ...` | Wrong passphrase or corrupted `secrets.enc`; verify the CI secret and restore the exact file |
| `Secret 'x' requires environment variable 'Y'` | Add `Y` to the job environment (GitHub `env:`, GitLab CI/CD variables, Jenkins credentials) |
| `No requests matched the filter` | Mode/tag filter matched nothing; use `apitest list ... --mode/--tags` to inspect tags |
| `Run timeout exceeded` / cancelled tasks | Increase `--timeout` or per-request timeouts, or inspect the slow request's logs |
| JUnit XML missing from artifacts | Use `if: always()` (GitHub) / `when: always` (GitLab) / `post { always }` (Jenkins), and ensure the step reached report writing |
