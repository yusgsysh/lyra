# CI/CD

`apitest` runs non-interactively when configuration is complete: exit codes instead of prompts,
JUnit XML output, run timeouts, environment-based secrets and redacted logs.

Ready-to-copy pipelines are in [`examples/ci/`](../examples/ci/):

- [`github-actions-api-tests.yml`](../examples/ci/github-actions-api-tests.yml)
- [`gitlab-ci.yml`](../examples/ci/gitlab-ci.yml)
- [`Jenkinsfile`](../examples/ci/Jenkinsfile)

This repository's own offline CI is [`.github/workflows/ci.yml`](../.github/workflows/ci.yml):
`uv sync --frozen`, `uv run pytest`, and `validate`/`list` on `./example`.

## Pipeline steps

1. Install with `uv sync --frozen` so `uv.lock` is used.
2. Validate early: `uv run apitest validate ./api-project --env staging`.
3. Run with a report:
   `uv run apitest run ./api-project --env staging --workers 10 --report junit --output reports/junit.xml`.
4. Upload reports even on failure (`if: always()`, `when: always`, or `post { always }`).
5. Pass secrets through CI environment variables; never commit passphrases or plaintext credentials.

Exit codes:

| Code | Meaning |
|---:|---|
| `0` | All selected requests passed |
| `1` | Assertion, script, HTTP, extraction or dependency failure; timeout; skipped/cancelled work; config error; bad passphrase; report write error |
| `2` | Invalid CLI usage |

A failed or cancelled run exits non-zero even when the report file was written.

## Environment variables and secrets

```yaml
# environments/staging.yaml
name: staging
variables:
  base_url: "{{STAGING_BASE_URL}}"
  build_number: "{{BUILD_NUMBER}}"
inject_env:
  - BUILD_NUMBER
  - GIT_COMMIT
secrets:
  api_secret:
    source: environment   # read from process env API_SECRET
    key: API_SECRET
  signing_key:
    source: encrypted     # read from secrets.enc
    key: SIGNING_KEY
```

- `source: environment` secrets read the process environment first, then the dotenv map. Map them
  from your CI secret store, e.g. GitHub `${{ secrets.API_SECRET }}`.
- `source: encrypted` needs `secrets.enc` in the workspace and
  `APITEST_SECRETS_PASSPHRASE` (or `APITEST_SECRETS_PASSPHRASE_FILE` pointing to a mounted secret
  file). Keep the passphrase out of the repo and YAML.
- `--secret NAME=VALUE` and `--var NAME=VALUE` work for one-off overrides, but appear in process
  listings and build logs. Prefer environment-backed declarations in CI.

Resolved secrets, auth credentials, cookie values, `Authorization` headers and sensitive keys are
masked in logs and reports. URLs and tracebacks are sanitized too. The framework doesn't print
request or response bodies. Your own hooks are responsible for not logging response data the
redactor doesn't know about.

## Timeouts

```bash
uv run apitest run ./api-project --env staging --workers 10 --timeout 600 \
  --report junit --output reports/junit.xml
```

At the deadline, pending tasks become `CANCELLED`, in-flight HTTP timeouts are capped to the
remaining budget, and the exit code is `1`. `--fail-fast` cancels pending tasks after the first
failure instead.

## GitHub Actions

The sample workflow uses `actions/checkout@v4`, `astral-sh/setup-uv@v5` and
`actions/upload-artifact@v4`. Core steps:

```yaml
- run: uv sync --frozen
- name: Validate
  run: uv run apitest validate ./api-project --env staging
- name: Run API tests
  env:
    API_SECRET: ${{ secrets.API_SECRET }}
  run: |
    uv run apitest run ./api-project --env staging --workers 10 --timeout 600 \
      --report junit --output reports/junit.xml
- name: Upload report
  if: always()
  uses: actions/upload-artifact@v4
  with:
    name: api-test-reports
    path: reports/
```

Add `APITEST_SECRETS_PASSPHRASE: ${{ secrets.APITEST_SECRETS_PASSPHRASE }}` to the run step
when using encrypted secrets. The job fails on a non-zero exit even though the upload runs with
`if: always()`.

## GitLab CI and Jenkins

The GitLab sample uses `ghcr.io/astral-sh/uv:python3.12-bookworm-slim`, caches `.uv-cache` keyed on
`uv.lock`, runs validate and run, and publishes `reports/junit.xml` through
`artifacts:reports:junit` with `when: always`. Define `API_SECRET` and any passphrase as masked CI/CD
variables.

The Jenkins sample requires `uv` on the agent, binds credentials with `withCredentials`, runs the
same commands, and archives JUnit in `post { always { junit ... } }`. For encrypted secrets, bind a
second credential to `APITEST_SECRETS_PASSPHRASE` and provide `secrets.enc` to the workspace.

## JUnit details

- `tests` is the number of selected tasks: passed + failed + skipped + cancelled.
- `<failure>` is a failed assertion (or failure with no exception); `<error>` is a script, HTTP,
  extraction or dependency error. A task with both counts under errors, and failed assertion details
  stay in the error text.
- `SKIPPED` and `CANCELLED` become `<skipped>`.
- Properties include `apitest.version`, `environment`, `mode`, `workers`, `timed_out` and
  `fail_fast`.
- All text is redacted before XML escaping.

## Troubleshooting

| Symptom | Fix |
|---|---|
| `No secrets passphrase provided` | Set `APITEST_SECRETS_PASSPHRASE` or `APITEST_SECRETS_PASSPHRASE_FILE` |
| `Failed to decrypt secrets file ...` | Wrong passphrase or corrupted file; restore `secrets.enc` |
| `Secret 'x' requires environment variable 'Y'` | Add `Y` to the job environment |
| `No requests matched the filter` | Check tags with `apitest list ... --mode/--tags` |
| `Run timeout exceeded` | Raise `--timeout` or per-request timeouts, or inspect slow requests |
| JUnit file missing from artifacts | Make sure the report step writes it and upload runs unconditionally |
